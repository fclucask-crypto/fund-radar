"""Write leads as an HTML report, a CRM-ready CSV, and a short Markdown brief."""
from __future__ import annotations

import csv
import html
from pathlib import Path

from .formd import Filing
from .score import money

CSV_FIELDS = ["score", "name", "type", "city", "state", "offering", "sold", "remaining",
              "first_sale", "investors", "min_investment", "vehicles", "key_people",
              "placement_agents", "why", "filed", "form", "sec_link"]


def _key_people(f: Filing, limit: int = 3) -> list[str]:
    # Executive officers first: they make the buying decision
    ordered = sorted(f.people, key=lambda p: "Executive Officer" not in p.roles)
    return [p.label() for p in ordered[:limit]]


def row(f: Filing) -> dict[str, str]:
    return {
        "score": f"{f.score:.0f}", "name": f.name, "type": f.kind, "city": f.city,
        "state": f.state, "offering": money(f.offering),
        "sold": money(f.sold) if f.sold is not None else "",
        "remaining": money(f.remaining) if f.remaining is not None else "",
        "first_sale": f.first_sale or "not yet", "investors": "" if f.investors is None else str(f.investors),
        "min_investment": money(f.min_investment) if f.min_investment else "",
        "vehicles": str(f.vehicles), "key_people": "; ".join(_key_people(f)),
        "placement_agents": "; ".join(f.placement_agents), "why": "; ".join(f.reasons),
        "filed": f.filed, "form": f.form, "sec_link": f.url,
    }


def write_csv(leads: list[Filing], path: Path) -> None:
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        w.writeheader()
        for f in leads:
            w.writerow(row(f))


def write_markdown(leads: list[Filing], path: Path, title: str, summary: str, top: int = 15) -> None:
    lines = [f"# {title}", "", summary, "", "| Score | Fund / company | Type | Raise | First close | Why |",
             "|---:|---|---|---|---|---|"]
    for f in leads[:top]:
        r = row(f)
        name = r["name"].replace("|", "/")
        lines.append(f"| {r['score']} | [{name}]({r['sec_link']}) | {r['type']} | {r['offering']} | "
                     f"{r['first_sale']} | {r['why'].replace('|', '/')} |")
    path.write_text("\n".join(lines) + "\n")


def write_html(leads: list[Filing], path: Path, title: str, summary: str, pitch: str = "") -> None:
    e = html.escape
    kinds = sorted({f.kind for f in leads})
    buttons = "".join(f'<button data-k="{e(k)}">{e(k)}</button>' for k in kinds)
    rows = []
    for f in leads:
        r = row(f)
        people = "".join(f"<li>{e(p)}</li>" for p in _key_people(f, 6)) or "<li>None listed</li>"
        reasons = "".join(f"<li>{e(x)}</li>" for x in f.reasons)
        extra = f' <span class="pill">{f.vehicles} vehicles</span>' if f.vehicles > 1 else ""
        rows.append(f"""
<tr class="lead" data-k="{e(f.kind)}" data-t="{e((f.name + ' ' + f.city + ' ' + r['key_people']).lower())}">
  <td class="num"><span class="score s{int(f.score // 20)}">{r['score']}</span></td>
  <td><a href="{e(f.url)}" target="_blank" rel="noopener">{e(f.name)}</a>{extra}
      <div class="sub">{e(f.city)}{', ' + e(f.state) if f.state else ''} · filed {e(f.filed)}</div></td>
  <td>{e(f.kind)}</td>
  <td class="num">{e(r['offering'])}<div class="sub">{e(r['remaining'] + ' left') if r['remaining'] else ''}</div></td>
  <td class="nw">{e(r["first_sale"])}</td>
  <td><details><summary>{e(f.reasons[0]) if f.reasons else 'Details'}</summary>
      <b>Why it's a lead</b><ul>{reasons}</ul><b>People on the filing</b><ul>{people}</ul>
      {('<b>Placement agent</b><ul>' + ''.join(f'<li>{e(a)}</li>' for a in f.placement_agents) + '</ul>') if f.placement_agents else ''}
  </details></td>
</tr>""")
    path.write_text(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title>
<style>
:root{{--bg:#fafaf9;--fg:#1c1917;--mut:#78716c;--line:#e7e5e4;--card:#fff;--acc:#0f766e}}
@media (prefers-color-scheme:dark){{:root{{--bg:#1c1917;--fg:#f5f5f4;--mut:#a8a29e;--line:#44403c;--card:#292524;--acc:#5eead4}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}}
main{{max-width:1150px;margin:0 auto;padding:24px 16px}}
h1{{margin:0 0 4px;font-size:22px}} .lede{{color:var(--mut);margin:0 0 16px}}
.bar{{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 12px}}
button{{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:999px;padding:4px 12px;cursor:pointer}}
button.on{{background:var(--acc);color:var(--bg);border-color:var(--acc)}}
input{{flex:1;min-width:180px;border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:8px;padding:6px 10px}}
.wrap{{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:10px}}
table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top}}
th{{font-size:12px;color:var(--mut);font-weight:600;text-transform:uppercase;letter-spacing:.03em}}
.num{{text-align:right;white-space:nowrap}} .nw{{white-space:nowrap}} .sub{{color:var(--mut);font-size:12px}}
a{{color:var(--acc);text-decoration:none;font-weight:600}} a:hover{{text-decoration:underline}}
.score{{display:inline-block;min-width:30px;text-align:center;border-radius:6px;padding:2px 6px;font-weight:700;background:var(--line)}}
.s4,.s5{{background:var(--acc);color:var(--bg)}} .s3{{outline:2px solid var(--acc)}}
.pill{{font-size:11px;color:var(--mut);border:1px solid var(--line);border-radius:999px;padding:0 6px;margin-left:4px}}
details summary{{cursor:pointer}} ul{{margin:4px 0 8px;padding-left:18px}}
</style></head><body><main>
<h1>{e(title)}</h1><p class="lede">{e(summary)}{(' ' + e(pitch)) if pitch else ''}</p>
<div class="bar"><button class="on" data-k="">All</button>{buttons}<input id="q" placeholder="Search name, city or person"></div>
<div class="wrap"><table><thead><tr><th class="num">Score</th><th>Fund / company</th><th>Type</th><th class="num">Raise</th><th>First close</th><th>Why it's a lead</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
<p class="sub">Source: SEC EDGAR Form D filings (public). Scores are a starting point for research, not investment advice.</p>
</main><script>
let k='';const q=document.getElementById('q');
function f(){{const t=q.value.toLowerCase();document.querySelectorAll('tr.lead').forEach(r=>{{r.style.display=(!k||r.dataset.k===k)&&(!t||r.dataset.t.includes(t))?'':'none'}})}}
document.querySelectorAll('button[data-k]').forEach(b=>b.onclick=()=>{{k=b.dataset.k;document.querySelectorAll('button[data-k]').forEach(x=>x.classList.toggle('on',x===b));f()}});
q.oninput=f;
</script></body></html>""")
