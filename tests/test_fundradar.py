import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

from fundradar import formd
from fundradar.edgar import Edgar, UserAgentMissing, parse_index, user_agent
from fundradar.profile import load
from fundradar.report import write_csv, write_html, write_markdown
from fundradar.score import money, rank

FIX = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).parent.parent
TODAY = date(2026, 12, 3)


def fixture(name, acc="0000000000-26-000000", filed="2026-12-01"):
    return formd.parse((FIX / name).read_bytes(), acc, filed)


class ParseFormD(unittest.TestCase):
    def test_fund_fields(self):
        f = fixture("fund_i.xml")
        self.assertEqual(f.name, "Hudson Line Capital Fund I, L.P.")
        self.assertEqual((f.city, f.state, f.cik), ("New York", "NY", "9990001"))
        self.assertTrue(f.is_fund)
        self.assertEqual(f.fund_type, "Private Equity Fund")
        self.assertEqual((f.offering, f.sold, f.remaining), (250e6, 60e6, 190e6))
        self.assertEqual(f.first_sale, "2026-11-20")
        self.assertEqual(f.exemptions, ["06b", "3C", "3C.7"])
        self.assertEqual(f.investors, 14)
        self.assertEqual(f.placement_agents, ["Park Lane Placement LLC"])
        self.assertEqual(f.people[0].name, "Jane Rivera")
        self.assertIn("Managing Partner", f.people[0].label())

    def test_namespaced_and_indefinite(self):
        f = fixture("hedge_ns.xml")
        self.assertEqual(f.fund_type, "Hedge Fund")
        self.assertIsNone(f.offering)
        self.assertEqual(f.first_sale, "")

    def test_amendment(self):
        f = fixture("amendment_tx.xml")
        self.assertTrue(f.is_amendment)
        self.assertEqual(f.form, "D/A")

    def test_operating_company(self):
        f = fixture("startup.xml")
        self.assertFalse(f.is_fund)
        self.assertEqual(f.kind, "Other Technology")


class Names(unittest.TestCase):
    def test_manager_key_folds_vehicles(self):
        names = ["Hudson Line Capital Fund I, L.P.", "Hudson Line Capital Fund I (Offshore), L.P.",
                 "Hudson Line Capital Fund I-A, L.P.", "HUDSON LINE CAPITAL FUND I PARALLEL LP"]
        self.assertEqual({formd.manager_key(n) for n in names}, {"hudson line capital"})
        self.assertNotEqual(formd.manager_key("Bowery Macro Master Fund Ltd."),
                            formd.manager_key("Hudson Line Capital Fund I, L.P."))

    def test_fund_number(self):
        cases = {"Acme Fund I, L.P.": 1, "Acme Ventures Fund III, L.P.": 3, "Acme Fund IV LP": 4,
                 "Acme Fund 2, LLC": 2, "Acme Opportunities LP": None, "Acme Fund IX": 9,
                 "Staple Street Capital IV, L.P.": 4, "22C Capital III Plus, L.P.": 3,
                 "Acme Partners II-A, L.P.": 2, "Acme Capital Management LLC": None}
        for name, n in cases.items():
            self.assertEqual(formd.fund_number(name), n, name)

    def test_money(self):
        self.assertEqual(money(250e6), "$250M")
        self.assertEqual(money(2.5e6), "$2.5M")
        self.assertEqual(money(1.2e9), "$1.2B")
        self.assertEqual(money(500e9), "$500B")
        self.assertEqual(money(3.1e12), "$3.1T")
        self.assertEqual(money(None), "Indefinite")


class Ranking(unittest.TestCase):
    def setUp(self):
        self.filings = [fixture("fund_i.xml", "a1"), fixture("fund_i_offshore.xml", "a2"),
                        fixture("hedge_ns.xml", "a3"), fixture("amendment_tx.xml", "a4"),
                        fixture("startup.xml", "a5")]

    def test_new_funds_profile(self):
        leads, dropped = rank(self.filings, load(ROOT / "profiles/new-funds-ny.toml"), TODAY)
        names = [f.name for f in leads]
        self.assertEqual(names[0], "Hudson Line Capital Fund I, L.P.")
        self.assertEqual(leads[0].vehicles, 2)                  # offshore feeder folded in
        self.assertIn("Bowery Macro Master Fund Ltd.", names)
        self.assertNotIn("Ledgerly, Inc.", names)               # not a fund
        self.assertEqual(dropped.get("amendment"), 1)
        self.assertEqual(dropped.get("sibling vehicle"), 1)
        top = leads[0]
        self.assertGreaterEqual(top.score, 80)
        self.assertTrue(any("first fund" in r for r in top.reasons))
        self.assertTrue(any("3(c)(7)" in r for r in top.reasons))

    def test_startups_profile(self):
        leads, _ = rank(self.filings, load(ROOT / "profiles/startups-raising-ny.toml"), TODAY)
        self.assertEqual([f.name for f in leads], ["Ledgerly, Inc."])

    def test_large_manager_scores_lower(self):
        p = load(ROOT / "profiles/new-funds-ny.toml")
        small = fixture("fund_i.xml", "s1")
        big = fixture("fund_i.xml", "b1")
        big.name = "Blackstone Capital Partners IX, L.P."
        leads, _ = rank([small, big], p, TODAY)
        by = {f.name: f.score for f in leads}
        self.assertGreater(by["Hudson Line Capital Fund I, L.P."], by["Blackstone Capital Partners IX, L.P."] + 20)

    def test_dedupes_by_accession(self):
        twice = [fixture("fund_i.xml", "same"), fixture("fund_i.xml", "same")]
        leads, _ = rank(twice, load(ROOT / "profiles/new-funds-ny.toml"), TODAY)
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0].vehicles, 1)


class Spv(unittest.TestCase):
    def test_looks_like_spv(self):
        from fundradar.score import looks_like_spv
        self.assertTrue(looks_like_spv("APV ILND 2026 LLC"))
        self.assertTrue(looks_like_spv("LCV Carbon Arc 2026 LLC"))
        self.assertFalse(looks_like_spv("Hudson Line Capital Fund I, L.P."))
        self.assertFalse(looks_like_spv("Acme 2026 Fund, L.P."))


class Index(unittest.TestCase):
    def test_parse_index(self):
        rows = parse_index((FIX / "form.20261201.idx").read_text())
        self.assertEqual([r.form for r in rows], ["10-K", "D", "D/A", "D"])
        d = rows[1]
        self.assertEqual((d.company, d.cik, d.filed), ("Hudson Line Capital Fund I, L.P.", "9990001", "2026-12-01"))
        self.assertEqual(d.accession, "0009990001-26-000001")
        self.assertEqual(d.primary_doc,
                         "https://www.sec.gov/Archives/edgar/data/9990001/000999000126000001/primary_doc.xml")


class FakeEdgar(Edgar):
    """Serves fixtures instead of calling the SEC."""
    files = {"form.20261201.idx": "form.20261201.idx",
             "000999000126000001": "fund_i.xml", "000999000426000002": "amendment_tx.xml",
             "000999000526000003": "startup.xml"}

    def get(self, url, cache_name=None, retries=3, **kw):
        for key, name in self.files.items():
            if key in url:
                return (FIX / name).read_bytes()
        return None


class EndToEnd(unittest.TestCase):
    def test_user_agent_required(self):
        old = os.environ.pop("SEC_USER_AGENT", None)
        try:
            with self.assertRaises(UserAgentMissing):
                user_agent()
        finally:
            if old is not None:
                os.environ["SEC_USER_AGENT"] = old

    def test_pipeline_writes_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            sec = FakeEdgar(Path(tmp) / "cache", ua="Fund Radar test@example.com")
            entries = sec.form_d_entries(date(2026, 12, 1), date(2026, 12, 1), amendments=True)
            self.assertEqual(len(entries), 3)
            filings = [formd.parse(b, e.accession, e.filed) for e, b in sec.primary_docs(entries)]
            profile = load(ROOT / "profiles/new-funds-ny.toml")
            leads, _ = rank(filings, profile, TODAY)
            out = Path(tmp)
            write_html(leads, out / "r.html", profile.name, "summary")
            write_csv(leads, out / "r.csv")
            write_markdown(leads, out / "r.md", profile.name, "summary")
            page = (out / "r.html").read_text()
            self.assertIn("Hudson Line Capital Fund I", page)
            self.assertIn("Jane Rivera", page)
            self.assertIn("sec.gov/Archives/edgar/data/9990001", page)
            self.assertEqual(len((out / "r.csv").read_text().strip().splitlines()), 2)


class Email(unittest.TestCase):
    def test_builds_digest_with_attachments(self):
        from fundradar.emailer import build
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            prof = ROOT / "profiles/new-funds-ny.toml"
            leads, _ = rank([fixture("fund_i.xml", "e1")], load(prof), TODAY)
            write_html(leads, out / "new-funds-ny.html", "t", "s")
            write_csv(leads, out / "new-funds-ny.csv")
            write_markdown(leads, out / "new-funds-ny.md", "t", "1 lead this week")
            msg = build([prof], out, "from@example.com", "to@example.com")
            self.assertIn("1 new leads", msg["Subject"])
            names = [a.get_filename() for a in msg.iter_attachments()]
            self.assertEqual(len(names), 2)
            body = msg.get_body(("html",)).get_content()
            self.assertIn("Hudson Line Capital Fund I", body)
            self.assertIn("first fund", body)


ROSTER_COLS = ["Organization CRD#", "Primary Business Name", "Legal Name", "Main Office City",
               "Main Office State", "Website Address", "SEC Status Effective Date", "5A", "5F(2)(c)",
               "Count of Private Funds - 7B(1)", "Total number of Hedge funds", "Total number of PE funds",
               "Total number of VC funds", "Total number of Real Estate funds", "Total number of Other funds",
               "Total Gross Assets of Private Funds"]


def roster_zip(rows):
    import csv, io, zipfile
    text = io.StringIO()
    w = csv.writer(text)
    w.writerow(ROSTER_COLS)
    for r in rows:
        w.writerow([r.get(c, "") for c in ROSTER_COLS])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("roster.csv", text.getvalue().encode("latin-1"))
    return buf.getvalue()


ADV_DIR = "/files/investment/data/other/information-about-registered-investment-advisers-exempt-reporting-advisers/"
SEARCH = """<feed><company-info><cik>0009990011</cik><conformed-name>HUDSON LINE CAPITAL FUND I, L.P.</conformed-name></company-info>
<company-info><cik>0009990012</cik><conformed-name>Hudson Line Capital Fund II, L.P.</conformed-name></company-info>
<company-info><cik>0009990013</cik><conformed-name>Hudson Line Capital Fund III, L.P.</conformed-name></company-info>
<company-info><cik>0009990099</cik><conformed-name>Hudson Line Capital Partners Holdings LLC</conformed-name></company-info></feed>"""


def cik_feed(acc, filed):
    return (f"<feed><entry><content><accession-number>{acc}</accession-number>"
            f"<filing-date>{filed}</filing-date><filing-type>D</filing-type></content></entry></feed>")


class EnrichEdgar(Edgar):
    """Serves an adviser roster and EDGAR search feeds."""
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.registered = roster_zip([
            {"Organization CRD#": "111", "Primary Business Name": "HUDSON LINE CAPITAL MANAGEMENT LLC",
             "Main Office City": "NEW YORK", "Main Office State": "NY", "Website Address": "https://www.hudsonline.example",
             "SEC Status Effective Date": "03/01/2025", "5A": "9", "5F(2)(c)": "300000000",
             "Count of Private Funds - 7B(1)": "2", "Total number of PE funds": "2"},
            {"Organization CRD#": "222", "Primary Business Name": "Bowery Partners LLC", "Main Office State": "CT",
             "Count of Private Funds - 7B(1)": "4", "Total number of Real Estate funds": "4"}])
        self.exempt = roster_zip([
            {"Organization CRD#": "333", "Primary Business Name": "Hudson Ventures LLC", "Main Office State": "CA",
             "Total number of VC funds": "3"}])

    def get(self, url, cache_name=None, retries=3, **kw):
        if url.endswith("exempt-reporting-advisers"):
            return (f'<a href="{ADV_DIR}ia120126-exempt.zip">x</a><a href="{ADV_DIR}ia120126.zip">y</a>').encode()
        if url.endswith("ia120126.zip"):
            return self.registered
        if url.endswith("ia120126-exempt.zip"):
            return self.exempt
        if "company=" in url:
            return SEARCH.encode()
        if "CIK=9990011" in url:
            return cik_feed("0009990011-14-000001", "2014-05-02").encode()
        if "CIK=9990012" in url:
            return cik_feed("0009990012-20-000001", "2020-06-10").encode()
        if "9990011/000999001114000001" in url:
            return (FIX / "fund_i.xml").read_bytes().replace(b"250000000", b"80000000")
        if "9990012/000999001220000001" in url:
            return (FIX / "fund_i.xml").read_bytes().replace(b"250000000", b"150000000")
        return None


class Enrich(unittest.TestCase):
    def setUp(self):
        from fundradar.enrich import AdviserIndex
        self.tmp = tempfile.TemporaryDirectory()
        self.sec = EnrichEdgar(Path(self.tmp.name), ua="Fund Radar test@example.com")
        self.index = AdviserIndex(self.sec).load()

    def tearDown(self):
        self.tmp.cleanup()

    def test_loads_both_rosters(self):
        # The SEC folder name contains "exempt"; the registered file must still be found
        self.assertEqual(self.index.months, ["ia120126.zip", "ia120126-exempt.zip"])

    def test_name_keys_and_entities(self):
        from fundradar.enrich import entity_name, name_keys
        self.assertEqual(name_keys("CP Capital Management LLC"), {"cp capital management", "cp capital", "cp"})
        self.assertEqual(entity_name("N/a Blue Owl Real Estate Debt Advisors"), "Blue Owl Real Estate Debt Advisors")
        self.assertEqual(entity_name("General Partner of the General Partner Acme GP LLC"), "Acme GP LLC")
        self.assertEqual(entity_name("Nathan Smith"), "Nathan Smith")

    def test_matches_manager(self):
        f = fixture("fund_i.xml")
        f.manager = formd.manager_key(f.name)
        a = self.index.match(f)
        self.assertEqual((a.name, a.crd, a.site), ("Hudson Line Capital Management LLC", "111", "hudsonline.example"))
        self.assertEqual(a.url, "https://adviserinfo.sec.gov/firm/summary/111")

    def test_rejects_wrong_kind_of_firm(self):
        f = fixture("fund_i.xml")
        f.name, f.fund_type, f.people = "Bowery Partners Fund I, L.P.", "Venture Capital Fund", []
        f.manager = formd.manager_key(f.name)
        self.assertIsNone(self.index.match(f))      # a Connecticut real estate firm, not this VC fund

    def test_one_word_trim_not_indexed(self):
        self.assertNotIn("hudson", self.index.by_key)   # "Hudson Ventures" must not answer for "Hudson ..."

    def test_fund_history_and_scoring(self):
        from fundradar.enrich import enrich
        from fundradar.report import manager_line, row
        from fundradar.score import apply_enrichment
        f = fixture("fund_i.xml")
        f.name = "Hudson Line Capital Fund III, L.P."
        leads, _ = rank([f], load(ROOT / "profiles/new-funds-ny.toml"), TODAY)
        before = leads[0].score
        enrich(leads, self.sec)
        lead = leads[0]
        self.assertEqual([(p.number, p.filed, p.offering) for p in lead.prior_funds],
                         [(1, "2014-05-02", 80e6), (2, "2020-06-10", 150e6)])
        apply_enrichment(lead, TODAY)
        self.assertGreater(lead.score, before)
        self.assertTrue(lead.reasons[0].startswith("growing manager: Fund 2 was $150M"))
        self.assertTrue(any("new firm" in r for r in lead.reasons))
        self.assertIn("9 staff", manager_line(lead, links=False))
        r = row(lead)
        self.assertEqual(r["manager_website"], "https://www.hudsonline.example")
        self.assertEqual(lead.adviser.site, "hudsonline.example")
        self.assertIn("Fund II", r["earlier_funds"])

    def test_social_site_and_big_manager(self):
        from fundradar.enrich import Adviser
        from fundradar.score import apply_enrichment
        a = Adviser("Big Co", "9", "Registered", state="NY",
                    website="HTTPS://WWW.LINKEDIN.COM/COMPANY/BIG-CO/", employees=3000, aum=500e9)
        self.assertEqual(a.site, "LinkedIn")
        f = fixture("fund_i.xml")
        f.score, f.reasons, f.adviser = 60.0, ["new fund vehicle"], a
        apply_enrichment(f, TODAY)
        self.assertEqual(f.score, 45.0)
        self.assertTrue(f.reasons[0].startswith("large established manager (3000 staff, $500B AUM)"))


if __name__ == "__main__":
    unittest.main()
