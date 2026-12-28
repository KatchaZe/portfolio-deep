"""
test_consensus_resolver: FMP is the primary consensus, the import file the fallback and
cross-check. The file never replaces an FMP answer; it fills a ticker only when FMP is
refused or empty, and only when fresh and valid; >5% apart on revenue, EBIT or EPS of a
fiscal year is a flagged warning; every field names its source. MU figures as in
test_consensus_import (Bigdata.com read 2026-11-29); anchor and price are synthetic.
"""
import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import store
from domain.facts import FinancialFacts
from pipeline import fmp_cache
from pipeline import fundamentals as fu
from sources import consensus_import as ci
from sources import consensus_source as cs
from sources import fmp
from tests.test_consensus_import import MU, doc, mu
from tests.test_fmp_refusals import BODY_402, _R


def fmp_rows(scale=1.0, field="revenue"):
    rows = []
    for y in MU["years"]:
        r = {"symbol": "MU", "date": y["fy_end"], "revenueAvg": y["revenue"]["mean"] * 1e9,
             "numAnalystsRevenue": y["revenue"].get("n", 0)}
        if "ebit" in y:
            r["ebitAvg"] = y["ebit"]["mean"] * 1e9
        if "eps" in y:
            r["epsAvg"] = y["eps"]["mean"]
        rows.append(r)
    key = {"revenue": "revenueAvg", "ebit": "ebitAvg", "eps": "epsAvg"}[field]
    rows[1][key] *= scale
    return rows


class Fmp:
    def __init__(self, rows):
        self.rows, self.sent = rows, 0

    def get(self, url, params=None, timeout=None):
        self.sent += 1
        return _R(200, self.rows) if self.rows is not None else _R(402, BODY_402)


class Resolver(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.keep = (config.CONSENSUS_IMPORT_ENABLED, config.CONSENSUS_IMPORT_PATH,
                     config.FINNHUB_API_KEY, config.ALPHAVANTAGE_API_KEY, store.today,
                     fmp._session_cached, fmp.LEDGER, fmp_cache.REFUSALS, fmp_cache.CACHE,
                     dict(ci._state))
        config.CONSENSUS_IMPORT_ENABLED = True
        config.CONSENSUS_IMPORT_PATH = os.path.join(self.dir, "consensus_import.json")
        config.FINNHUB_API_KEY = config.ALPHAVANTAGE_API_KEY = ""
        store.today = lambda: "2026-11-29"
        fmp.LEDGER = fmp.Ledger(os.path.join(self.dir, "ledger.json"))
        fmp_cache.REFUSALS = fmp_cache.Refusals(os.path.join(self.dir, "ref.json"))
        fmp_cache.CACHE = fmp_cache.FmpCache(os.path.join(self.dir, "cache.json"))
        ci._state.update(pulled_at=None, source=None, key=None)

    def tearDown(self):
        (config.CONSENSUS_IMPORT_ENABLED, config.CONSENSUS_IMPORT_PATH, config.FINNHUB_API_KEY,
         config.ALPHAVANTAGE_API_KEY, store.today, fmp._session_cached, fmp.LEDGER,
         fmp_cache.REFUSALS, fmp_cache.CACHE, state) = self.keep
        ci._state.clear(); ci._state.update(state)

    def write(self, *records):
        with open(config.CONSENSUS_IMPORT_PATH, "w") as fh:
            json.dump(doc(*records), fh)

    def run_mu(self, rows):
        fmp._session_cached = Fmp(rows)
        fmp_cache.CACHE = fmp_cache.FmpCache(tempfile.mktemp(dir=self.dir))   # each run cold
        ff = FinancialFacts("MU")
        ff.price, ff.fiscal_year, ff.revenue_annuals, ff.currency = 900.0, "2026-09-03", [100e9], "USD"
        est, _ = fu._estimate_path(ff, "MU", "k1")
        fu._blend_forward_eps(ff, "MU", est)
        fu._finish_consensus_sources(ff)
        return ff

    def test_fmp_wins_over_a_matching_import_and_the_file_is_the_cross_check(self):
        self.write(MU)
        ff = self.run_mu(fmp_rows())
        self.assertEqual(ff.provenance["rev_growth_path"], "fmp/estimates")
        self.assertEqual(ff.forward_eps_sources.keys(), {"fmp"})       # not blended beside FMP
        c = ff.consensus_sources
        self.assertEqual(c["chosen"], "fmp")
        self.assertEqual(c["cross_check"], "import:bigdata.com(fmp) (2026-11-29)")
        self.assertEqual(c["disagreements"], [])
        self.assertEqual(c["fields"], {"revenue": "fmp/estimates", "eps": "consensus-blend(fmp)",
                                       "ebit": "fmp (2026-11-29)"})
        self.assertFalse([f for f in ff.flags if "consensus" in f], ff.flags)

    def test_a_disagreement_over_5pct_is_flagged_and_fmp_is_kept(self):
        for field, scale in (("revenue", 1 / 1.06), ("ebit", 1.07), ("eps", 0.94)):
            self.write(MU)
            ff = self.run_mu(fmp_rows(scale, field))
            self.assertEqual(ff.provenance["rev_growth_path"], "fmp/estimates", field)
            d = ff.consensus_sources["disagreements"]
            self.assertEqual([(x["fy_end"], x["field"]) for x in d], [("2027-09-02", field)])
            self.assertEqual(d[0]["chosen"], "fmp")
            warn = [f for f in ff.flags if f.startswith("consensus ต่างกันเกิน 5% ใน 1 จุด")]
            self.assertEqual(len(warn), 1, ff.flags)
            self.assertIn("ไม่ได้แทนที่", warn[0])
        ff = self.run_mu(fmp_rows(1.04, "revenue"))                     # 4% apart: quiet
        self.assertEqual(ff.consensus_sources["disagreements"], [])

    def test_many_disagreements_are_one_flag(self):
        self.write(mu(years=[dict(y, revenue=dict(y["revenue"], mean=y["revenue"]["mean"] * 1.2,
                                                  low=None, high=None)) for y in MU["years"]]))
        ff = self.run_mu(fmp_rows())
        self.assertEqual(len(ff.consensus_sources["disagreements"]), 4)
        warn = [f for f in ff.flags if f.startswith("consensus ต่างกันเกิน")]
        self.assertEqual(len(warn), 1, ff.flags)
        self.assertIn("ใน 4 จุด", warn[0])
        self.assertIn("และอีก 2 จุด", warn[0])

    def test_the_path_under_a_disagreement_is_fmps_own(self):
        self.write(MU)
        base = self.run_mu(fmp_rows()).rev_growth_path
        self.write(mu(years=[dict(y, revenue=dict(y["revenue"], mean=y["revenue"]["mean"] * 1.3))
                             for y in MU["years"]]))
        ci._state.update(key=None)
        self.assertEqual(self.run_mu(fmp_rows()).rev_growth_path, base)

    def test_the_import_fills_when_fmp_is_refused_and_says_so(self):
        self.write(MU)
        ff = self.run_mu(None)                                          # FMP answers 402
        self.assertEqual(ff.provenance["rev_growth_path"], "import:bigdata.com(fmp) (2026-11-29)")
        self.assertIn("consensus จาก Bigdata (นำเข้า 2026-11-29)", ff.flags)
        self.assertEqual(ff.forward_eps_sources.keys(), {"import"})
        c = ff.consensus_sources
        self.assertEqual(c["chosen"], "import:bigdata.com(fmp)")
        self.assertEqual(c["label"], "consensus จาก Bigdata (นำเข้า 2026-11-29)")
        self.assertIn("แพ็กเกจปัจจุบันไม่ครอบคลุม analyst-estimates", c["refusals"][0]["reason"])
        self.assertEqual(c["fields"]["revenue"], "import:bigdata.com(fmp) (2026-11-29)")

    def test_the_import_fills_when_fmp_has_no_rows(self):
        self.write(MU)
        ff = self.run_mu([])
        self.assertEqual(ff.consensus_sources["chosen"], "import:bigdata.com(fmp)")

    def test_a_stale_import_is_not_used_and_the_flag_says_stale(self):
        self.write(mu(as_of="2026-10-29"))                              # 31 days old
        ff = self.run_mu(None)
        self.assertFalse(ff.rev_growth_path)
        self.assertTrue(any("consensus import not used: rejected: stale" in f for f in ff.flags))
        for as_of, aged in (("2026-11-20", False), ("2026-11-19", True), ("2026-10-30", True)):   # 9, 10, 30 days
            self.write(mu(as_of=as_of))
            ci._state.update(key=None)
            ff = self.run_mu(None)
            self.assertEqual(ff.consensus_sources["chosen"], "import:bigdata.com(fmp)")
            self.assertEqual(any("ไฟล์ไม่ได้อัปเดตตามรอบสัปดาห์" in f for f in ff.flags), aged, as_of)

    def test_a_stale_import_beside_fmp_raises_no_noise(self):
        self.write(mu(as_of="2026-10-20"))
        ff = self.run_mu(fmp_rows())
        self.assertFalse([f for f in ff.flags if "import" in f], ff.flags)
        self.assertIsNone(ff.consensus_sources["cross_check"])

    def test_a_unit_error_is_refused_with_its_reason(self):
        self.write(mu(unit="units"))                                    # billions read as dollars
        ff = self.run_mu(None)
        self.assertFalse(ff.rev_growth_path)
        self.assertTrue(any("a unit or currency error" in f for f in ff.flags), ff.flags)

    def test_no_import_file_changes_nothing(self):
        ff = self.run_mu(fmp_rows())
        self.assertEqual(ff.consensus_sources["chosen"], "fmp")
        self.assertIsNone(ff.consensus_sources["cross_check"])
        ff2 = self.run_mu(None)
        self.assertFalse(ff2.rev_growth_path)
        self.assertIsNone(ff2.consensus_sources["chosen"])

    def test_resolver_order_is_fmp_then_import(self):
        good, _ = ci.parse_file(doc(MU), ci.dt.date(2026, 11, 29))
        frec = cs.fmp_record("MU", fmp_rows(), "2026-11-29")
        res = cs.resolve([cs.Fixed("fmp", frec), cs.Fixed("import", good["MU"])], "MU", "2026-09-03")
        self.assertEqual(res.record.source, "fmp")
        res = cs.resolve([cs.Fixed("fmp", cs.Refusal("fmp", "402")),
                          cs.Fixed("import", good["MU"])], "MU", "2026-09-03")
        self.assertEqual(res.record.source, "import:bigdata.com(fmp)")
        self.assertEqual(res.refusals[0].reason, "402")


class DriveSync(unittest.TestCase):
    def setUp(self):
        from sources import gdrive_store
        self.g, self.keep = gdrive_store, (gdrive_store.read_store_folder_json, dict(ci._state))
        self.pulls = []
        gdrive_store.read_store_folder_json = lambda name: self.pulls.append(name) or (doc(MU), "ok", None)
        ci._state.update(pulled_at=None, source=None, key=None)
        self.path = os.path.join(tempfile.mkdtemp(), "c", "consensus_import.json")

    def tearDown(self):
        self.g.read_store_folder_json = self.keep[0]
        ci._state.clear(); ci._state.update(self.keep[1])

    def test_the_drive_file_is_pulled_once_per_window_and_parsed(self):
        src = ci.source(self.path, "consensus_import.json", ci.dt.date(2026, 11, 29))
        self.assertEqual(src.get("MU").ticker, "MU")
        ci.source(self.path, "consensus_import.json", ci.dt.date(2026, 11, 29))
        self.assertEqual(self.pulls, ["consensus_import.json"])
        self.assertEqual(ci.drive_status()["status"], "ok")

    def test_no_file_anywhere_is_a_source_that_says_why(self):
        # E145: this was `assertIsNone`, the silent path the K7 dashboard check found
        self.g.read_store_folder_json = lambda name: (None, "absent", "no consensus_import.json")
        src = ci.source(self.path, "consensus_import.json", ci.dt.date(2026, 11, 29))
        self.assertIn("ไม่พบ consensus_import.json", src.get("MU").reason)
        self.assertTrue(src.file_error)

    def test_import_is_on_by_default(self):
        import importlib
        env = os.environ.pop("CONSENSUS_IMPORT", None)
        try:
            self.assertTrue(importlib.reload(config).CONSENSUS_IMPORT_ENABLED)
        finally:
            if env is not None:
                os.environ["CONSENSUS_IMPORT"] = env
            importlib.reload(config)


if __name__ == "__main__":
    unittest.main()
