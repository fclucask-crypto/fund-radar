"""Command line: python -m fundradar profiles/new-funds-ny.toml --days 7"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

from . import formd
from .edgar import Edgar, UserAgentMissing
from .profile import load
from .report import write_csv, write_html, write_markdown
from .enrich import enrich
from .score import apply_enrichment, money, rank


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fundradar",
                                 description="Turn new SEC Form D filings into a ranked prospect list.")
    ap.add_argument("profile", help="prospect profile (.toml)")
    ap.add_argument("--days", type=int, default=7, help="look back this many days (default 7)")
    ap.add_argument("--end", help="last filing date to include, YYYY-MM-DD (default yesterday)")
    ap.add_argument("-o", "--out", default="output", help="output folder (default output)")
    ap.add_argument("--top", type=int, default=15, help="leads to print")
    ap.add_argument("--cache", default=".cache", help="download cache folder")
    ap.add_argument("--no-enrich", action="store_true",
                    help="skip manager background (adviser data and fund history)")
    args = ap.parse_args(argv)

    profile = load(args.profile)
    # Default to yesterday: today's SEC index isn't published until evening, and
    # a Monday run then covers Monday to Sunday with no gaps between weeks.
    end = date.fromisoformat(args.end) if args.end else date.today() - timedelta(days=1)
    start = end - timedelta(days=args.days - 1)
    try:
        sec = Edgar(args.cache)
    except UserAgentMissing as e:
        print(e, file=sys.stderr)
        return 2

    print(f"Reading Form D filings {start} to {end} ...", file=sys.stderr)
    entries = sec.form_d_entries(start, end, amendments=profile.amendments)
    print(f"  {len(entries)} filings in the SEC index; downloading ...", file=sys.stderr)
    done = [0]

    def tick():
        done[0] += 1
        if done[0] % 100 == 0:
            print(f"  {done[0]}/{len(entries)}", file=sys.stderr)

    filings, bad = [], 0
    for entry, body in sec.primary_docs(entries, progress=tick):
        try:
            filings.append(formd.parse(body, entry.accession, entry.filed))
        except Exception:
            bad += 1
    leads, dropped = rank(filings, profile, end)
    if not args.no_enrich and any(f.is_fund for f in leads):
        print(f"  Looking up the managers behind {sum(f.is_fund for f in leads)} funds ...", file=sys.stderr)
        enrich(leads, sec)
        for f in leads:
            apply_enrichment(f, end)
        leads.sort(key=lambda f: -f.score)
        found = sum(1 for f in leads if f.adviser is not None)
        hist = sum(1 for f in leads if f.prior_funds)
        print(f"  Matched {found} to an SEC adviser record; found earlier funds for {hist}.", file=sys.stderr)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    slug = Path(args.profile).stem
    total_raise = sum(f.offering for f in leads if f.offering)
    summary = (f"{len(leads)} leads from {len(filings)} Form D filings, {start} to {end}. "
               f"Combined target raise {money(total_raise)}.")
    write_html(leads, out / f"{slug}.html", profile.name, summary, profile.pitch)
    write_csv(leads, out / f"{slug}.csv")
    write_markdown(leads, out / f"{slug}.md", profile.name, summary, args.top)

    print(f"\n{summary}", file=sys.stderr)
    if bad:
        print(f"  ({bad} filings could not be read)", file=sys.stderr)
    print("  dropped: " + ", ".join(f"{v} {k}" for k, v in sorted(dropped.items(), key=lambda x: -x[1])),
          file=sys.stderr)
    for f in leads[:args.top]:
        print(f"{f.score:5.0f}  {f.name[:52]:52}  {f.kind[:22]:22}  {money(f.offering):>10}  {f.city}")
    print(f"\nReport: {out / (slug + '.html')}\nCSV:    {out / (slug + '.csv')}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
