"""Fetch Form D filings from SEC EDGAR.

Uses EDGAR's public daily form index (one file per business day listing every
filing), then downloads each Form D's primary_doc.xml. The SEC asks automated
tools to identify themselves with a User-Agent that includes a contact email,
and to stay under 10 requests a second; this client does both and caches every
download so repeat runs are fast and polite.
"""
from __future__ import annotations

import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

ARCHIVES = "https://www.sec.gov/Archives/"
MAX_PER_SECOND = 8          # SEC limit is 10; stay under it


class UserAgentMissing(RuntimeError):
    pass


def user_agent() -> str:
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if "@" not in ua:
        raise UserAgentMissing(
            "The SEC requires a contact email in the User-Agent of automated requests.\n"
            "Set it once, for example:\n"
            '  export SEC_USER_AGENT="Fund Radar you@example.com"\n'
            "See https://www.sec.gov/os/accessing-edgar-data")
    return ua


@dataclass
class IndexEntry:
    form: str
    company: str
    cik: str
    filed: str        # YYYY-MM-DD
    path: str         # edgar/data/<cik>/<accession>.txt

    @property
    def accession(self) -> str:
        return self.path.rsplit("/", 1)[-1].removesuffix(".txt")

    @property
    def primary_doc(self) -> str:
        return f"{ARCHIVES}edgar/data/{int(self.cik)}/{self.accession.replace('-', '')}/primary_doc.xml"


class Edgar:
    def __init__(self, cache_dir: str | Path = ".cache", ua: str | None = None):
        self.ua = ua or user_agent()
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._last = 0.0

    def _throttle(self) -> None:
        with self._lock:
            wait = self._last + 1 / MAX_PER_SECOND - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def get(self, url: str, cache_name: str | None = None, retries: int = 3,
            timeout: int = 30, missing_403: bool = False) -> bytes | None:
        """GET with caching. Returns None for 404 (e.g. no index on a holiday)."""
        target = self.cache / cache_name if cache_name else None
        if target and target.exists():
            return target.read_bytes()
        for attempt in range(retries):
            self._throttle()
            req = urllib.request.Request(url, headers={"User-Agent": self.ua,
                                                       "Accept-Encoding": "identity"})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = resp.read()
                break
            except urllib.error.HTTPError as e:
                if e.code == 404 or (e.code == 403 and missing_403):
                    return None
                if e.code == 403:
                    raise RuntimeError(
                        "SEC refused the request (403). Check SEC_USER_AGENT has a real "
                        "contact email, and that you are under 10 requests a second.") from e
                if attempt == retries - 1:
                    raise
                time.sleep(2 ** attempt * 2)   # 429 or 5xx: back off
            except urllib.error.URLError:
                if attempt == retries - 1:
                    raise
                time.sleep(2 ** attempt)
        if target:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        return body

    # -- daily index ---------------------------------------------------------
    def day_index(self, day: date) -> list[IndexEntry]:
        qtr = (day.month - 1) // 3 + 1
        name = f"form.{day:%Y%m%d}.idx"
        url = f"{ARCHIVES}edgar/daily-index/{day.year}/QTR{qtr}/{name}"
        # Today's index can still grow, so don't cache it.
        recent = day >= date.today() - timedelta(days=1)
        cache = None if recent else f"index/{name}"
        # The SEC answers 403, not 404, for an index it hasn't published yet
        # (today's appears in the evening), so a recent day can be missing.
        raw = self.get(url, cache, missing_403=recent)
        return parse_index(raw.decode("latin-1")) if raw else []

    def form_d_entries(self, start: date, end: date, amendments: bool = True) -> list[IndexEntry]:
        out, day = [], start
        while day <= end:
            if day.weekday() < 5:
                wanted = {"D", "D/A"} if amendments else {"D"}
                out += [e for e in self.day_index(day) if e.form in wanted]
            day += timedelta(days=1)
        return out

    def primary_docs(self, entries: list[IndexEntry], workers: int = 4,
                     progress=None) -> list[tuple[IndexEntry, bytes]]:
        def one(e: IndexEntry):
            body = self.get(e.primary_doc, f"formd/{e.accession}.xml")
            if progress:
                progress()
            return e, body
        with ThreadPoolExecutor(workers) as pool:
            return [(e, b) for e, b in pool.map(one, entries) if b]


_ROW = re.compile(r"^(\S+)\s+(.+?)\s{2,}(\d{1,10})\s+(\d{8}|\d{4}-\d\d-\d\d)\s+(edgar/\S+)$")


def parse_index(text: str) -> list[IndexEntry]:
    """Parse an EDGAR form.YYYYMMDD.idx file (fixed-width columns)."""
    out = []
    for line in text.splitlines():
        m = _ROW.match(line.rstrip())
        if not m:
            continue
        form, company, cik, filed, path = (g.strip() for g in m.groups())
        if len(filed) == 8 and filed.isdigit():
            filed = f"{filed[:4]}-{filed[4:6]}-{filed[6:]}"
        out.append(IndexEntry(form, company, cik, filed, path))
    return out
