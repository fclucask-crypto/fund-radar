"""Email the latest Fund Radar reports through Gmail (or any SMTP server).

Reads settings from environment variables, so no secret lives in the repo:
  SMTP_USER       the Gmail address that sends the email
  SMTP_PASSWORD   a Gmail app password (not the normal password)
  DIGEST_TO       where to send it (defaults to SMTP_USER); commas for several
  SMTP_HOST       defaults to smtp.gmail.com
  SMTP_PORT       defaults to 465

Usage: python3 -m fundradar.emailer profiles/a.toml profiles/b.toml [-o output] [--dry-run]
Sends one email with the top leads from each profile, and attaches the full
HTML reports and CSVs.
"""
from __future__ import annotations

import argparse
import csv
import html
import os
import re
import smtplib
import ssl
import sys
from datetime import date
from email.message import EmailMessage
from pathlib import Path

from .profile import load

TOP = 10


def _manager(r: dict) -> str:
    """One line on the firm behind the fund, if enrichment found it."""
    name = r.get("manager", "")
    if not name:
        return ""
    site = re.sub(r"^https?://(www\.)?", "", r.get("manager_website", "")).rstrip("/")
    site = "" if site.startswith(("linkedin.", "youtube.", "facebook.", "twitter.", "x.com", "instagram.")) else site
    bits = [x for x in (site,
                        f"since {r['manager_since']}" if r.get("manager_since") else "",
                        f"{r['manager_staff']} staff" if r.get("manager_staff") else "",
                        f"{r['manager_aum']} AUM" if r.get("manager_aum") else "") if x]
    e = html.escape
    return (f"<br><span style='font-size:12px'>Manager: <a href='{e(r.get('manager_sec_profile', ''))}' "
            f"style='color:#0f766e;text-decoration:none'>{e(name)}</a>"
            f"{' · ' + e(' · '.join(bits)) if bits else ''}</span>")


def _section(profile_path: Path, out: Path) -> tuple[str, str, int, list[Path]]:
    p = load(profile_path)
    slug = profile_path.stem
    csv_path, html_path, md_path = (out / f"{slug}{ext}" for ext in (".csv", ".html", ".md"))
    if not csv_path.exists():
        return "", "", 0, []
    rows = list(csv.DictReader(csv_path.open()))
    summary = md_path.read_text().splitlines()[2] if md_path.exists() else ""
    e = html.escape
    trs = "".join(
        f"<tr><td style='padding:6px 8px;text-align:right;font-weight:700'>{e(r['score'])}</td>"
        f"<td style='padding:6px 8px'><a href='{e(r['sec_link'])}' style='color:#0f766e;font-weight:600;"
        f"text-decoration:none'>{e(r['name'])}</a><br><span style='color:#78716c;font-size:12px'>"
        f"{e(r['type'])} · {e(r['city'])}</span>{_manager(r)}</td>"
        f"<td style='padding:6px 8px;text-align:right;white-space:nowrap'>{e(r['offering'])}</td>"
        f"<td style='padding:6px 8px'>{e(r['why'].split(';')[0])}</td></tr>"
        for r in rows[:TOP])
    body_html = (f"<h2 style='font-size:17px;margin:24px 0 4px'>{e(p.name)}</h2>"
                 f"<p style='color:#78716c;margin:0 0 8px'>{e(summary)}</p>"
                 + (f"<table style='border-collapse:collapse;width:100%;font-size:14px'>"
                    f"<tr style='color:#78716c;font-size:12px;text-align:left'><th style='padding:6px 8px;text-align:right'>Score</th>"
                    f"<th style='padding:6px 8px'>Fund / company</th><th style='padding:6px 8px;text-align:right'>Raise</th>"
                    f"<th style='padding:6px 8px'>Why it's a lead</th></tr>{trs}</table>" if rows
                    else "<p>No leads this week.</p>"))
    body_text = f"{p.name}\n{summary}\n" + "".join(
        f"  {r['score']:>3}  {r['name']}  ({r['type']}, {r['offering']})  {r['why'].split(';')[0]}\n"
        for r in rows[:TOP])
    return body_html, body_text, len(rows), [x for x in (html_path, csv_path) if x.exists()]


def build(profiles: list[Path], out: Path, sender: str, to: str) -> EmailMessage:
    parts_html, parts_text, total, files = [], [], 0, []
    for path in profiles:
        h, t, n, f = _section(path, out)
        parts_html.append(h)
        parts_text.append(t)
        total += n
        files += f
    d = date.today()
    msg = EmailMessage()
    msg["Subject"] = f"Fund Radar: {total} new leads, week of {d:%b} {d.day}"
    msg["From"] = sender
    msg["To"] = to
    msg.set_content("Fund Radar weekly leads from SEC Form D filings.\n\n" + "\n".join(parts_text)
                    + "\nFull reports are attached.")
    msg.add_alternative(
        "<div style='font-family:system-ui,-apple-system,Segoe UI,sans-serif;color:#1c1917;max-width:760px'>"
        "<p style='margin:0'>This week's new private funds and startups raising in New York, from "
        "public SEC Form D filings. Open the attached reports for every lead, the full reasons, "
        "and the people on each filing.</p>" + "".join(parts_html) +
        "<p style='color:#78716c;font-size:12px;margin-top:24px'>Sent by Fund Radar "
        "(github.com/fclucask-crypto/fund-radar).</p></div>", subtype="html")
    for f in files:
        maintype, subtype = ("text", "html") if f.suffix == ".html" else ("text", "csv")
        msg.add_attachment(f.read_bytes(), maintype=maintype, subtype=subtype,
                           filename=f"{f.stem}-{d.isoformat()}{f.suffix}")
    return msg


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fundradar.emailer", description=__doc__.splitlines()[0])
    ap.add_argument("profiles", nargs="+")
    ap.add_argument("-o", "--out", default="output")
    ap.add_argument("--dry-run", action="store_true", help="build the email but don't send it")
    args = ap.parse_args(argv)

    user = os.environ.get("SMTP_USER", "").strip()
    # App passwords are shown as four groups of four letters; spaces break login.
    password = "".join(os.environ.get("SMTP_PASSWORD", "").split())
    to = (os.environ.get("DIGEST_TO") or "").strip() or user
    if not args.dry_run and not (user and password):
        print("SMTP_USER and SMTP_PASSWORD are not set; skipping email. "
              "The reports are still saved as a download on the workflow run.")
        return 0
    msg = build([Path(p) for p in args.profiles], Path(args.out),
                user or "radar@example.com", to or "you@example.com")
    if args.dry_run:
        print(f"Would send: {msg['Subject']} -> {msg['To']} ({len(msg.as_bytes()) // 1024} KB)")
        return 0
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    recipients = [a.strip() for a in to.split(",") if a.strip()]
    errors = []
    for mode, p in (("ssl", port), ("starttls", 587)):
        try:
            if mode == "ssl":
                smtp = smtplib.SMTP_SSL(host, p, context=ssl.create_default_context(), timeout=30)
            else:
                smtp = smtplib.SMTP(host, p, timeout=30)
                smtp.starttls(context=ssl.create_default_context())
            with smtp:
                smtp.login(user, password)
                smtp.send_message(msg, to_addrs=recipients)
            break
        except (smtplib.SMTPException, OSError) as err:
            errors.append(f"port {p}: {type(err).__name__}: {err}")
    else:
        print("Gmail refused the login:\n  " + "\n  ".join(errors) + "\n"
              "Check SMTP_USER is the full Gmail address and SMTP_PASSWORD is a current "
              "app password (16 letters, from myaccount.google.com/apppasswords).", file=sys.stderr)
        return 1
    print(f"Sent: {msg['Subject']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
