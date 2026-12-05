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

    def get(self, url, cache_name=None, retries=3):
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


if __name__ == "__main__":
    unittest.main()
