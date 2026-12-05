"""Parse an SEC Form D filing (primary_doc.xml) into a Filing record.

Form D is the notice a company or private fund files within 15 days of first
selling securities under Regulation D. It is public, and says who is raising,
how much, from how many investors, and who the executives are.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field


@dataclass
class Person:
    name: str
    roles: list[str]
    note: str = ""          # e.g. "Managing Member of the General Partner"
    city: str = ""
    state: str = ""

    def label(self) -> str:
        role = ", ".join(self.roles)
        return f"{self.name} ({role}{'; ' + self.note if self.note else ''})"


@dataclass
class Filing:
    accession: str
    cik: str
    name: str
    form: str                       # "D" or "D/A"
    filed: str = ""                 # YYYY-MM-DD
    city: str = ""
    state: str = ""                 # two-letter code, or country code
    entity_type: str = ""
    year_of_inc: int | None = None
    recently_formed: bool = False   # incorporated within the last five years
    industry: str = ""              # e.g. "Pooled Investment Fund", "Other Technology"
    fund_type: str = ""             # e.g. "Private Equity Fund" (pooled funds only)
    exemptions: list[str] = field(default_factory=list)   # e.g. ["06b", "3C.7"]
    is_amendment: bool = False
    first_sale: str = ""            # YYYY-MM-DD, "" if not yet occurred
    offering: float | None = None   # None = "Indefinite"
    sold: float | None = None
    remaining: float | None = None
    min_investment: float | None = None
    investors: int | None = None
    people: list[Person] = field(default_factory=list)
    placement_agents: list[str] = field(default_factory=list)
    # Filled in by scoring
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    manager: str = ""
    vehicles: int = 1
    # Filled in by enrichment (fundradar/enrich.py)
    adviser: object = None             # enrich.Adviser
    prior_funds: list = field(default_factory=list)   # [enrich.PriorFund]

    @property
    def is_fund(self) -> bool:
        return self.industry.lower() == "pooled investment fund"

    @property
    def url(self) -> str:
        acc = self.accession.replace("-", "")
        return f"https://www.sec.gov/Archives/edgar/data/{int(self.cik)}/{acc}/{self.accession}-index.htm"

    @property
    def kind(self) -> str:
        return self.fund_type or self.industry or "Unknown"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(node: ET.Element | None, path: str) -> ET.Element | None:
    """Find by a slash path of local tag names, ignoring XML namespaces."""
    if node is None:
        return None
    for part in path.split("/"):
        node = next((c for c in node if _local(c.tag) == part), None)
        if node is None:
            return None
    return node


def _findall(node: ET.Element | None, path: str) -> list[ET.Element]:
    if node is None:
        return []
    *head, last = path.split("/")
    parent = _find(node, "/".join(head)) if head else node
    return [c for c in parent if _local(c.tag) == last] if parent is not None else []


def _text(node: ET.Element | None, path: str) -> str:
    found = _find(node, path)
    return " ".join((found.text or "").split()) if found is not None else ""


def _money(value: str) -> float | None:
    value = value.replace(",", "").replace("$", "").strip()
    try:
        return float(value)
    except ValueError:
        return None   # "Indefinite" or blank


def _true(value: str) -> bool:
    return value.strip().lower() in {"true", "y", "yes", "1"}


def _title(value: str) -> str:
    """SEC data is often upper case: 'NEW YORK' -> 'New York'."""
    if value and value.isupper():
        keep = {"LLC", "LP", "L.P.", "LLP", "GP", "USA", "US", "NY", "II", "III", "IV", "VI", "VII",
                "VIII", "IX", "XI", "XII", "AI", "SPV", "PLC", "LTD.", "CO.", "N.A."}
        roman = re.compile(r"^(?:[IVX]{1,4})(?:-[A-Z])?[,.]?$")
        initials = re.compile(r"^(?:[A-Z]\.){2,}[,]?$")   # "J.P."
        return " ".join(w if (w in keep or roman.match(w) or initials.match(w)) else
                        (w.capitalize() if len(w) > 2 else w.lower()) for w in value.split())
    return value


def parse(xml: str | bytes, accession: str = "", filed: str = "") -> Filing:
    root = ET.fromstring(xml)
    issuer = _find(root, "primaryIssuer")
    data = _find(root, "offeringData")

    year = _text(issuer, "yearOfInc/value")
    filing = Filing(
        accession=accession,
        cik=_text(issuer, "cik").lstrip("0") or "0",
        name=_text(issuer, "entityName"),
        form=_text(root, "submissionType") or "D",
        filed=filed,
        city=_title(_text(issuer, "issuerAddress/city")),
        state=_text(issuer, "issuerAddress/stateOrCountry").upper(),
        entity_type=_text(issuer, "entityType"),
        year_of_inc=int(year) if year.isdigit() else None,
        recently_formed=_true(_text(issuer, "yearOfInc/withinFiveYears")),
        industry=_text(data, "industryGroup/industryGroupType"),
        fund_type=_text(data, "industryGroup/investmentFundInfo/investmentFundType"),
        exemptions=[(i.text or "").strip() for i in _findall(data, "federalExemptionsExclusions/item")],
        is_amendment=_true(_text(data, "typeOfFiling/newOrAmendment/isAmendment")),
        first_sale=_text(data, "typeOfFiling/dateOfFirstSale/value"),
        offering=_money(_text(data, "offeringSalesAmounts/totalOfferingAmount")),
        sold=_money(_text(data, "offeringSalesAmounts/totalAmountSold")),
        remaining=_money(_text(data, "offeringSalesAmounts/totalRemaining")),
        min_investment=_money(_text(data, "minimumInvestmentAccepted")),
    )
    if filing.form.upper() == "D/A":
        filing.is_amendment = True
    count = _text(data, "investors/totalNumberAlreadyInvested")
    filing.investors = int(count) if count.isdigit() else None
    if filing.fund_type.lower().startswith("other"):
        filing.fund_type = "Other Investment Fund"

    for info in _findall(root, "relatedPersonsList/relatedPersonInfo"):
        name = " ".join(p for p in (_text(info, "relatedPersonName/firstName"),
                                    _text(info, "relatedPersonName/middleName"),
                                    _text(info, "relatedPersonName/lastName"))
                        if p and p.strip().lower() not in {"n/a", "na", "-", "none"})
        roles = [(r.text or "").strip() for r in
                 _findall(info, "relatedPersonRelationshipList/relationship")]
        filing.people.append(Person(
            name=_title(name), roles=[r for r in roles if r],
            note=_text(info, "relationshipClarification"),
            city=_title(_text(info, "relatedPersonAddress/city")),
            state=_text(info, "relatedPersonAddress/stateOrCountry")))

    for rec in _findall(data, "salesCompensationList/recipient"):
        agent = _text(rec, "recipientName")
        if agent and agent.lower() not in {"none", "n/a"}:
            filing.placement_agents.append(_title(agent))
    return filing


# --- Grouping parallel vehicles of one fund --------------------------------
_ROMAN = r"(?:i{1,3}|iv|v|vi{0,3}|ix|x{1,3}|xi{0,3}|\d{1,2})"
_SUFFIX = re.compile(
    r"[,\s]+(?:l\.?\s?p\.?|llc|l\.?l\.?c\.?|ltd\.?|limited|inc\.?|corp\.?|lp|scsp|sca|s\.?c\.?s\.?p\.?)$", re.I)
_VARIANT = re.compile(
    r"\b(?:offshore|onshore|feeder|master|parallel|cayman|delaware|aiv|co-?invest(?:ment)?|"
    r"intermediate|blocker|holdings|ii?-?[a-z]\b|tax[- ]exempt|erisa|us|u\.s\.|international)\b.*$", re.I)


def manager_key(name: str) -> str:
    """'Acme Growth Partners Fund II-A (Offshore), L.P.' -> 'acme growth partners'.

    Used to fold a fund's feeder, parallel and offshore vehicles into one lead.
    """
    n = name.lower()
    n = re.sub(r"\(.*?\)", " ", n)
    for _ in range(2):
        n = _SUFFIX.sub("", n.strip())
    n = re.split(rf"\b(?:fund|funds|partners\s+{_ROMAN}\b|capital\s+{_ROMAN}\b)\b", n)[0]
    n = _VARIANT.sub("", n)
    n = re.sub(rf"\s+{_ROMAN}(?:-[a-z])?\s*$", "", n.strip())
    n = re.sub(r"[^a-z0-9& ]+", " ", n)
    return " ".join(n.split()) or name.lower()


def fund_number(name: str) -> int | None:
    """'Acme Ventures Fund III, L.P.' or 'Acme Capital IV, L.P.' -> number. None if none."""
    m = re.search(rf"\b(?:fund|capital|partners|ventures|opportunities|growth|equity|investors)"
                  rf"\s+({_ROMAN})\b(?![.'])", name, re.I)
    if not m:
        return None
    tok = m.group(1).lower()
    if tok.isdigit():
        return int(tok)
    vals = {"i": 1, "v": 5, "x": 10}
    total, prev = 0, 0
    for ch in reversed(tok):
        v = vals[ch]
        total = total - v if v < prev else total + v
        prev = max(prev, v)
    return total
