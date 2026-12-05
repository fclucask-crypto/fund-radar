"""Filter Form D filings to a profile, score them, and fold sibling vehicles."""
from __future__ import annotations

import math
import re
from datetime import date

from .formd import Filing, fund_number, manager_key
from .profile import DEFAULT_WEIGHTS, Profile


def money(v: float | None) -> str:
    if v is None:
        return "Indefinite"
    if v >= 1e12:
        return f"${v / 1e12:.1f}T"
    if v >= 1e9:
        return f"${v / 1e9:.0f}B" if v >= 1e10 else f"${v / 1e9:.1f}B"
    if v >= 1e6:
        return f"${v / 1e6:.0f}M" if v >= 1e7 else f"${v / 1e6:.1f}M"
    if v >= 1e3:
        return f"${v / 1e3:.0f}K"
    return f"${v:.0f}"


def _days_since(iso: str, today: date) -> int | None:
    try:
        return (today - date.fromisoformat(iso)).days
    except ValueError:
        return None


def looks_like_spv(name: str) -> bool:
    """Single-deal vehicles: 'Acme Robotics 2026 LLC', 'XYZ Ventures - Stripe SPV'."""
    n = name.lower()
    return bool(re.search(r"\b20[2-3]\d\b", n)) and not re.search(r"\bfund\b", n)


def reject_reason(f: Filing, p: Profile, today: date) -> str | None:
    if f.is_amendment and not p.amendments:
        return "amendment"
    if p.states and f.state not in p.states:
        return "outside target states"
    if p.kinds and f.kind.lower() not in p.kinds:
        return "not a target type"
    name = f.name.lower()
    if any(k in name for k in p.exclude_name_keywords):
        return "excluded name"
    if p.exclude_spvs and looks_like_spv(f.name):
        return "single-deal SPV"
    if f.offering is None:
        if not p.include_indefinite:
            return "indefinite size"
    else:
        if f.offering < p.min_offering:
            return "too small"
        if p.max_offering and f.offering > p.max_offering:
            return "too large"
    if p.max_first_sale_age_days is not None and f.first_sale:
        age = _days_since(f.first_sale, today)
        if age is not None and age > p.max_first_sale_age_days:
            return "raise started too long ago"
    return None


def score(f: Filing, p: Profile, today: date) -> None:
    w, pts, why = p.weights, 0.0, []

    # Size: log scale from the profile minimum (or $1M) up to $1B
    size = f.offering if f.offering is not None else f.sold
    if size:
        lo = max(p.min_offering, 1e6)
        frac = min(1.0, max(0.0, math.log(size / lo) / math.log(1e9 / lo))) if size > lo else 0.0
        pts += w["size"] * (0.3 + 0.7 * frac)
        why.append(f"{money(f.offering)} raise" + (f", {money(f.sold)} in so far" if f.sold else ""))
    elif f.offering is None:
        pts += w["size"] * 0.4   # open-ended (common for hedge funds)
        why.append("open-ended raise")

    num = fund_number(f.name)
    if num == 1 and "continuation" not in f.name.lower():
        pts += w["first_fund"]
        why.append("first fund (Fund I): a new manager building its back office")
    elif num is None and f.is_fund and f.recently_formed:
        pts += w["first_fund"] * 0.5
        why.append("new fund vehicle")
    elif num and num <= 3:
        pts += w["first_fund"] * 0.25
        why.append(f"emerging manager raising Fund {num}")
    lname = f.name.lower()
    big = next((m for m in p.large_managers if re.search(rf"\b{re.escape(m)}\b", lname)), None)
    if big:
        pts -= w.get("established", 0)
        why.append(f"large established manager ({big.title()}): likely has its vendors")
    elif num and num >= 4:
        pts -= w.get("established", 0) * 0.6
        why.append(f"established manager on Fund {num}")

    if f.year_of_inc and f.year_of_inc >= today.year - 1:
        pts += w["new_vehicle"]
        why.append(f"entity formed {f.year_of_inc}")

    if f.offering is None or (f.remaining or 0) > 0:
        left = f.remaining if f.offering is not None else None
        frac = (left / f.offering) if (f.offering and left is not None) else 0.6
        pts += w["still_raising"] * min(1.0, frac)
        if left:
            why.append(f"{money(left)} still to raise")

    if f.first_sale:
        age = _days_since(f.first_sale, today)
        if age is not None and age <= 120:
            pts += w["early"] * (1 - age / 120)
            why.append(f"first close {f.first_sale}" if f.is_fund else f"first sale {f.first_sale}")
    elif f.is_fund:
        pts += w["early"] * 0.8
        why.append("pre-launch: no sales yet")

    if "3C.7" in f.exemptions or (f.min_investment or 0) >= 1e6:
        pts += w["institutional"]
        why.append("institutional investors (3(c)(7))" if "3C.7" in f.exemptions
                   else f"{money(f.min_investment)} minimum")

    if f.placement_agents:
        pts += w["placement_agent"]
        why.append("placement agent: " + ", ".join(f.placement_agents[:2]))

    bonus = p.kind_bonus.get(f.kind.lower(), 0)
    pts += bonus
    f.score = round(max(0.0, min(100.0, pts)), 1)
    # Lead with the strongest selling point, not the order the checks ran in
    order = ("first fund", "new fund vehicle", "emerging manager", "first close", "first sale",
             "pre-launch", "still to raise", "institutional", "minimum", "placement agent",
             "raise", "open-ended", "entity formed", "established", "large established")
    def rank_reason(r: str) -> int:
        return next((i for i, k in enumerate(order) if r.startswith(k) or k in r.split(":")[0]), len(order))
    f.reasons = sorted(why, key=rank_reason)


def apply_enrichment(f: Filing, today: date | None = None) -> None:
    """Adjust a lead's score with what enrichment learned about its manager."""
    today = today or date.today()
    adv, prior, extra = f.adviser, f.prior_funds, []
    pts = 0.0
    sized = [p for p in prior if p.offering]
    if sized and f.offering:
        last = sized[-1]
        step = f.offering / last.offering
        label = f"Fund {last.number}" if last.number else last.name
        if step >= 1.5:
            pts += 8
            extra.append(f"growing manager: {label} was {money(last.offering)}, this one "
                         f"{money(f.offering)} ({step:.1f}x)")
        else:
            extra.append(f"{label} was {money(last.offering)} ({last.filed[:4]})")
    elif prior:
        extra.append("earlier funds: " + ", ".join(
            f"Fund {p.number} ({p.filed[:4]})" if p.filed else f"Fund {p.number}" for p in prior))
    big = adv is not None and ((adv.aum or 0) >= 20e9 or (adv.employees or 0) >= 500)
    if big and not any("established" in r for r in f.reasons):
        pts -= DEFAULT_WEIGHTS["established"]
        size = ", ".join(x for x in (f"{adv.employees} staff" if adv.employees else "",
                                     f"{money(adv.aum)} AUM" if adv.aum else "") if x)
        extra.append(f"large established manager ({size}): likely has its vendors")
    if adv is not None and not big:
        if adv.since and adv.since >= today.year - 2:
            pts += 6
            extra.append(f"new firm: SEC {adv.kind.lower()} adviser since {adv.since}")
        if adv.employees is not None and adv.employees <= 15:
            pts += 4
            extra.append(f"lean team ({adv.employees} staff): likely to outsource its back office")
        if adv.private_funds is not None and adv.private_funds <= 2 and not prior:
            pts += 3
            extra.append(f"runs {adv.private_funds} private fund{'s' if adv.private_funds != 1 else ''}")
    if pts or extra:
        f.score = round(max(0.0, min(100.0, f.score + pts)), 1)
        strong = [r for r in extra if r.startswith(("growing manager", "new firm", "large established"))]
        f.reasons = strong + f.reasons + [r for r in extra if r not in strong]


def rank(filings: list[Filing], p: Profile, today: date | None = None
         ) -> tuple[list[Filing], dict[str, int]]:
    today = today or date.today()
    dropped: dict[str, int] = {}
    kept: list[Filing] = []
    seen: set[str] = set()
    for f in filings:
        if f.accession and f.accession in seen:
            continue
        seen.add(f.accession)
        why = reject_reason(f, p, today)
        if why:
            dropped[why] = dropped.get(why, 0) + 1
            continue
        score(f, p, today)
        f.manager = manager_key(f.name)
        kept.append(f)

    # Fold feeder / parallel / offshore vehicles of the same fund into one lead
    kept.sort(key=lambda f: (-f.score, f.filed))
    leads: dict[tuple[str, str], Filing] = {}
    for f in kept:
        k = (f.manager, f.state)
        if k in leads:
            leads[k].vehicles += 1
            dropped["sibling vehicle"] = dropped.get("sibling vehicle", 0) + 1
        else:
            leads[k] = f
    return list(leads.values()), dropped
