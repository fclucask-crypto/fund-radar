"""Prospect profile: who counts as a lead, and what makes one better."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Profile:
    name: str
    pitch: str = ""
    # Filters
    states: list[str] = field(default_factory=list)          # issuer state codes; empty = any
    kinds: list[str] = field(default_factory=list)           # fund types / industry groups; empty = any
    min_offering: float = 0
    max_offering: float | None = None
    include_indefinite: bool = True                          # "Indefinite" offering size
    amendments: bool = False                                 # include D/A filings
    max_first_sale_age_days: int | None = None
    exclude_name_keywords: list[str] = field(default_factory=list)
    exclude_spvs: bool = False
    # Scoring weights (points; total is capped at 100)
    weights: dict[str, float] = field(default_factory=dict)
    kind_bonus: dict[str, float] = field(default_factory=dict)
    large_managers: list[str] = field(default_factory=list)  # names that mean an established firm


DEFAULT_WEIGHTS = {
    "size": 25,             # bigger raise, scaled between min_offering and $1B
    "first_fund": 20,       # "Fund I", or a newly formed vehicle with no fund number
    "still_raising": 15,    # money left to raise
    "early": 15,            # first sale recently: the raise is just starting
    "institutional": 10,    # 3(c)(7) or a $1M+ minimum: institutional investors
    "placement_agent": 5,   # paying a placement agent: a serious, marketed raise
    "new_vehicle": 10,      # vehicle formed this year or last
    "established": 15,      # penalty: Fund IV+ or a known large manager (has its vendors)
}


def load(path: str | Path) -> Profile:
    data = tomllib.loads(Path(path).read_text())
    meta, flt = data.get("profile", {}), data.get("filters", {})
    weights = dict(DEFAULT_WEIGHTS)
    weights.update({k: float(v) for k, v in data.get("weights", {}).items()})
    return Profile(
        name=meta.get("name", Path(path).stem),
        pitch=meta.get("pitch", ""),
        states=[s.upper() for s in flt.get("states", [])],
        kinds=[k.lower() for k in flt.get("kinds", [])],
        min_offering=float(flt.get("min_offering", 0)),
        max_offering=float(flt["max_offering"]) if "max_offering" in flt else None,
        include_indefinite=bool(flt.get("include_indefinite", True)),
        amendments=bool(flt.get("amendments", False)),
        max_first_sale_age_days=flt.get("max_first_sale_age_days"),
        exclude_name_keywords=[k.lower() for k in flt.get("exclude_name_keywords", [])],
        exclude_spvs=bool(flt.get("exclude_spvs", False)),
        weights=weights,
        kind_bonus={k.lower(): float(v) for k, v in data.get("kind_bonus", {}).items()},
        large_managers=[m.lower() for m in data.get("large_managers", {}).get("names", [])],
    )
