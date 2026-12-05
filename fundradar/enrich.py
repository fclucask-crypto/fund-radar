"""Who is the manager behind a fund? Two free SEC sources answer it.

1. Investment adviser data (Form ADV). The SEC publishes a monthly roster of
   every registered investment adviser and every "exempt reporting adviser"
   (most venture and small private equity managers). It gives the firm's
   website, staff, assets under management, how many private funds it runs,
   and when it registered.

2. Fund history (EDGAR company search). Finds the manager's earlier fund
   entities ("Acme Fund I", "Acme Fund II") and what each set out to raise,
   so a lead can say "Fund I was $80M; Fund II targets $200M".
"""
from __future__ import annotations

import csv
import io
import re
import sys
import time
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import formd
from .edgar import Edgar
from .formd import Filing, fund_number, manager_key

ADV_PAGE = ("https://www.sec.gov/data-research/sec-markets-data/"
            "information-about-registered-investment-advisers-exempt-reporting-advisers")

# Words that end an adviser's name without telling firms apart
_GENERIC = {"management", "manager", "managers", "advisors", "advisers", "advisor", "adviser",
            "capital", "partners", "ventures", "venture", "group", "investments", "investment",
            "asset", "assets", "holdings", "company", "co", "gp", "fund", "funds", "global",
            "equity", "private", "associates", "the", "and", "&", "us", "usa", "america",
            "americas", "international"}
_LEGAL = re.compile(r"[,\s]+(?:l\.?\s?l\.?\s?c\.?|l\.?\s?p\.?|llp|inc\.?|ltd\.?|limited|corp\.?|"
                    r"corporation|co\.?|plc|s\.?a\.?|n\.?a\.?)\.?$", re.I)


def name_keys(name: str) -> set[str]:
    """'CP Capital Management LLC' -> {'cp capital management', 'cp capital', 'cp'}."""
    n = name.lower().replace("&", " & ")
    n = re.sub(r"\(.*?\)", " ", n)
    for _ in range(2):
        n = _LEGAL.sub("", n.strip())
    words = re.sub(r"[^a-z0-9& ]+", " ", n).split()
    keys = set()
    while words:
        keys.add(" ".join(words))
        if words[-1] not in _GENERIC:
            break
        words = words[:-1]
    return keys


def _num(value: str) -> float | None:
    value = (value or "").replace(",", "").strip()
    try:
        return float(value)
    except ValueError:
        return None


def _since(value: str) -> int | None:
    try:
        return datetime.strptime(value.strip(), "%m/%d/%Y").year
    except ValueError:
        return None


@dataclass
class Adviser:
    name: str
    crd: str
    kind: str                       # "Registered" or "Exempt reporting"
    city: str = ""
    state: str = ""
    website: str = ""
    since: int | None = None        # year the SEC status took effect
    employees: int | None = None    # registered advisers only
    aum: float | None = None        # regulatory AUM, registered advisers only
    private_funds: int | None = None
    fund_types: dict[str, int] = field(default_factory=dict)
    fund_assets: float | None = None   # gross assets of its private funds

    @property
    def url(self) -> str:
        return f"https://adviserinfo.sec.gov/firm/summary/{self.crd}"

    @property
    def href(self) -> str:
        w = self.website.strip()
        if not w:
            return ""
        return w.lower() if re.match(r"^https?://", w, re.I) else "https://" + w.lower()

    @property
    def site(self) -> str:
        """'staplestreetcapital.com', or 'LinkedIn' when the firm only lists a social page."""
        w = re.sub(r"^https?://", "", self.href).removeprefix("www.").rstrip("/")
        for domain, label in _SOCIAL.items():
            if w.startswith(domain):
                return label
        return w


_SOCIAL = {"linkedin.com": "LinkedIn", "youtube.com": "YouTube", "facebook.com": "Facebook",
           "twitter.com": "X", "x.com": "X", "instagram.com": "Instagram"}


class AdviserIndex:
    """The SEC's latest monthly adviser rosters, indexed by name."""

    def __init__(self, sec: Edgar):
        self.sec = sec
        self.by_key: dict[str, list[Adviser]] = {}
        self.months: list[str] = []

    def load(self) -> "AdviserIndex":
        page = self.sec.get(ADV_PAGE, f"adv/page-{date.today():%Y-%m}.html")
        links = re.findall(r'href="(/files/investment/data/other/[^"]+?\.zip)"',
                           (page or b"").decode("utf-8", "ignore"))
        # Judge by file name: the SEC's folder name itself contains "exempt"
        files = [(l, l.rsplit("/", 1)[-1].lower()) for l in links]
        exempt = next((l for l, n in files if "exempt" in n), None)
        registered = next((l for l, n in files if "exempt" not in n), None)
        for link, kind in ((registered, "Registered"), (exempt, "Exempt reporting")):
            if not link:
                continue
            name = link.rsplit("/", 1)[-1]
            try:
                raw = self.sec.get("https://www.sec.gov" + link, f"adv/{name}", timeout=180)
            except Exception as e:   # one roster failing shouldn't sink the run
                print(f"  (could not read adviser roster {name}: {e})", file=sys.stderr)
                continue
            if raw:
                self.months.append(name)
                for adv in _parse_roster(raw, kind):
                    full = name_keys(adv.name)
                    longest = max(full, key=len, default="")
                    for k in full:   # a trimmed one-word name ("humble") is too vague to index
                        if k == longest or " " in k:
                            self.by_key.setdefault(k, []).append(adv)
        return self

    def match(self, f: Filing) -> Adviser | None:
        """Find the adviser behind a fund, or None if it can't be told apart.

        Tries, in order: entities named on the filing (often the management
        company or general partner), then the fund's manager name and shorter
        forms of it ("american industrial partners capital" -> "american
        industrial partners"). Only exact name-key matches count; when several
        firms match, one in the fund's state wins, otherwise nothing is guessed.
        """
        for key in candidate_keys(f):
            found = {a.crd: a for a in self.by_key.get(key, [])}
            cands = [a for a in found.values() if plausible(a, f)]
            if len(cands) == 1:
                return cands[0]
            local = [a for a in cands if a.state == f.state]
            if len(local) == 1:
                return local[0]
            if len(local) > 1:   # one firm, several entities: take the one that runs the funds
                local.sort(key=lambda a: -(a.private_funds or 0))
                if (local[0].private_funds or 0) > (local[1].private_funds or 0):
                    return local[0]
        return None


# Which of an adviser's fund types fit a Form D fund type
_FITS = {"Private Equity Fund": {"PE", "Other"}, "Venture Capital Fund": {"VC", "PE", "Other"},
         "Hedge Fund": {"Hedge", "Other"}, "Real Estate Fund": {"Real estate", "Other"}}


def plausible(a: Adviser, f: Filing) -> bool:
    """A firm that already runs this kind of fund, or a local one with no funds on record yet.

    Rejects a same-name firm that only runs other kinds of fund (a real estate
    shop for a venture fund), wherever it is.
    """
    if not a.fund_types:
        return a.state == f.state
    fits = _FITS.get(f.fund_type)
    return True if fits is None else bool(fits & a.fund_types.keys())


_ENTITY = re.compile(r"\b(llc|l\.?p\.?|ltd|inc|management|advisors|advisers|capital|partners|gp)\b", re.I)
_SHORT_OK = 5   # a one-word key must be at least this long ("nomi" is too risky)


_ROLE_PREFIX = re.compile(
    r"^(?:n\s?/?\s?a\s+|(?:the\s+)?(?:general\s+partner|investment\s+(?:manager|adviser|advisor)|"
    r"managing\s+member|manager)(?:\s+of\s+the\s+general\s+partner)?\s*[:,-]?\s+)+", re.I)


def entity_name(name: str) -> str:
    """'N/A Blue Owl Real Estate Debt Advisors' -> 'Blue Owl Real Estate Debt Advisors'.

    Form D puts entities in the person-name fields, often with 'N/A' as the
    first name or the role written in front.
    """
    return _ROLE_PREFIX.sub("", name.strip()).strip()


def candidate_keys(f: Filing) -> list[str]:
    keys: list[str] = []

    def add(k: str) -> None:
        words = k.split()
        if not words or k in keys or k in _GENERIC:
            return
        if len(words) == 1 and len(k) < _SHORT_OK:
            return
        keys.append(k)

    entities = [n for n in (entity_name(p.name) for p in f.people) if _ENTITY.search(n)]
    for name in entities:   # entity names on the filing, e.g. "Acme Capital Management LLC"
        for k in sorted(name_keys(name), key=len, reverse=True):
            add(k)
    words = (f.manager or manager_key(f.name)).split()
    while words:
        add(" ".join(words))
        words = words[:-1]
    for name in entities:   # last resort: 'blue owl real estate debt advisors' -> 'blue owl real estate'
        words = max(name_keys(name), key=len, default="").split()[:-1]
        while len(words) >= 2:
            add(" ".join(words))
            words = words[:-1]
    return keys


def _parse_roster(raw: bytes, kind: str) -> list[Adviser]:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        text = zf.read(zf.namelist()[0]).decode("latin-1")
    rows = csv.reader(io.StringIO(text))
    header = next(rows)
    col = {h.strip(): i for i, h in enumerate(header)}

    def get(row, name):
        i = col.get(name)
        return row[i].strip() if i is not None and i < len(row) else ""

    types = {"Hedge": "Total number of Hedge funds", "PE": "Total number of PE funds",
             "VC": "Total number of VC funds", "Real estate": "Total number of Real Estate funds",
             "Other": "Total number of Other funds"}
    out = []
    for row in rows:
        name = get(row, "Primary Business Name") or get(row, "Legal Name")
        if not name:
            continue
        emp = _num(get(row, "5A"))
        count = _num(get(row, "Count of Private Funds - 7B(1)"))
        out.append(Adviser(
            name=formd._title(name), crd=get(row, "Organization CRD#"), kind=kind,
            city=formd._title(get(row, "Main Office City")), state=get(row, "Main Office State"),
            website=get(row, "Website Address"), since=_since(get(row, "SEC Status Effective Date")),
            employees=int(emp) if emp is not None else None,
            aum=_num(get(row, "5F(2)(c)")) or None,
            private_funds=int(count) if count is not None else None,
            fund_types={k: int(v) for k, c in types.items() if (v := _num(get(row, c)))},
            fund_assets=_num(get(row, "Total Gross Assets of Private Funds")) or None,
        ))
    return out


# --- Fund history -------------------------------------------------------------

@dataclass
class PriorFund:
    name: str
    cik: str
    number: int | None
    filed: str = ""            # first Form D date
    offering: float | None = None


def _entries(atom: str) -> list[tuple[str, str]]:
    """Company list from an EDGAR company-search Atom feed: [(name, cik)]."""
    out = []
    for block in re.findall(r"<company-info>(.*?)</company-info>", atom, re.S):
        name = re.search(r"<conformed-name>([^<]+)", block) or re.search(r"<name>([^<]+)", block)
        cik = re.search(r"<cik>(\d+)", block)
        if name and cik:
            out.append((_unescape(name.group(1)), cik.group(1).lstrip("0")))
    return out


def _unescape(s: str) -> str:
    return s.replace("&amp;", "&").replace("&apos;", "'").replace("&quot;", '"').strip()


def fund_history(sec: Edgar, f: Filing, limit: int = 6) -> list[PriorFund]:
    """Earlier fund entities from the same manager, oldest first."""
    key = f.manager or manager_key(f.name)
    if len(key) < 4:
        return []
    week = date.today().isocalendar()
    tag = f"{week[0]}-{week[1]}"
    q = urllib.parse.quote_plus(key)
    url = (f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&company={q}"
           f"&type=D&owner=include&count=100&output=atom")
    raw = sec.get(url, f"history/search-{tag}-{re.sub(r'[^a-z0-9]+', '_', key)}.xml")
    if not raw:
        return []
    this_num = fund_number(f.name)
    prior: dict[int | None, PriorFund] = {}
    for name, cik in _entries(raw.decode("latin-1")):
        if cik == f.cik.lstrip("0") or manager_key(name) != key:
            continue
        num = fund_number(name)
        if num is None or (this_num is not None and num >= this_num) or num in prior:
            continue   # unnumbered vehicles, this fund's siblings, or a duplicate number
        prior[num] = PriorFund(formd._title(name), cik, num)
        if len(prior) >= limit:
            break
    for pf in prior.values():
        _first_form_d(sec, pf)
    return sorted(prior.values(), key=lambda p: (p.number or 0))


def _first_form_d(sec: Edgar, pf: PriorFund) -> None:
    url = (f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={pf.cik}"
           f"&type=D&dateb=&owner=include&count=40&output=atom")
    raw = sec.get(url, f"history/cik-{pf.cik}.xml")
    if not raw:
        return
    text = raw.decode("latin-1")
    filings = re.findall(r"<accession-number>([\d-]+)</accession-number>.*?"
                         r"<filing-date>([\d-]+)</filing-date>.*?<filing-type>([^<]+)</filing-type>",
                         text, re.S)
    originals = sorted((d, a) for a, d, t in filings if t.strip() == "D") or \
        sorted((d, a) for a, d, t in filings)
    if not originals:
        return
    filed, acc = originals[0]
    pf.filed = filed
    doc = sec.get(f"https://www.sec.gov/Archives/edgar/data/{pf.cik}/{acc.replace('-', '')}/primary_doc.xml",
                  f"formd/{acc}.xml")
    if doc:
        try:
            pf.offering = formd.parse(doc).offering
        except Exception:
            pass


# --- Put it together ----------------------------------------------------------

def enrich(leads: list[Filing], sec: Edgar, history: bool = True, progress=None) -> None:
    funds = [f for f in leads if f.is_fund]
    if not funds:
        return
    advisers = AdviserIndex(sec).load()
    for f in funds:
        f.adviser = advisers.match(f)
        if history:
            try:
                f.prior_funds = fund_history(sec, f)
            except Exception:
                f.prior_funds = []
        if progress:
            progress()
