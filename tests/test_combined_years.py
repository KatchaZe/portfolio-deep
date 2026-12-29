"""2026-12-29: no free source has analysts' years 3-5. Yahoo's fresh years 1-2 lead, FMP's or
the file's later growth follows, and a firm without later years takes the tested fade."""
import copy
import datetime as dt
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from domain.engine import deep_v82 as E
from domain.facts import FinancialFacts
from pipeline import dataquality, fmp_cache, fundamentals as fu
from sources import alphavantage, consensus_import as ci

READ = dt.date(2026, 12, 19)
FILE = {"schema": "consensus-import/1", "records": [
    {"ticker": t, "as_of": READ.isoformat(), "source": "bigdata.com(fmp)", "currency": c, "unit": "billions",
     "years": [{"fy_end": f"{y}-12-31", "revenue": {"mean": v, "n": n}} for y, v, n in rows]}
    for t, c, rows in (
        ("XYZ", "USD", [(2026, 120, 30), (2027, 150, 30), (2028, 180, 20), (2029, 198, 12), (2030, 210, 11)]),
        ("TSM", "TWD", [(2026, 5610.2, 40), (2027, 7783.5, 40), (2028, 9847.6, 34), (2029, 11730.1, 30)]))]}
YAHOO = [[0.25, 33], [0.22, 31]]
FMP_TWD = [("2025-12-31", 3805), ("2026-12-31", 5681), ("2027-12-31", 7874), ("2028-12-31", 9939), ("2029-12-31", 12001)]


def facts(t="XYZ", yahoo=YAHOO, last="2025-12-31", rev=100e9):
    ff = FinancialFacts(t)
    ff.currency, ff.fiscal_year = "USD", last
    ff.revenue_annuals, ff.revenue_annuals_dated = [rev], [[last, rev]]
    if t == "TSM":
        ff.provenance["fx_fallback"] = "TWD->USD 0.030319"
        ff.revenue_annuals = [3809.05e9 * 0.030319]
    if yahoo:
        ff.set("rev_growth_path", copy.deepcopy(yahoo), "yahoo")
    return ff


def refresh(ff, age, rows=None, scale=1.0):
    """fundamentals._estimate_path on the day the file is `age` days old."""
    today = READ + dt.timedelta(days=age)
    est = [{"date": d, "revenueAvg": v * 1e9 * (scale if d > "2026" else 1), "numAnalystsRevenue": 23}
           for d, v in rows or []]
    src = lambda n=None: ci.FileImportSource(None, today, n or ci.MAX_AGE_DAYS, loader=lambda: copy.deepcopy(FILE))   # noqa: E731
    cache = SimpleNamespace(get=lambda *a, **k: SimpleNamespace(data=est, hit=True, source="t"))
    with mock.patch.object(fu, "_import_source", src), mock.patch.object(fu, "_app_today", lambda: today), \
         mock.patch.object(fu.store_mod, "today", lambda: today.isoformat()), \
         mock.patch.object(fmp_cache, "CACHE", cache), \
         mock.patch.object(alphavantage, "cached", lambda *a, **k: ({}, 0)):
        fu._estimate_path(ff, ff.ticker, "key")
    return ff, ff.provenance.get("rev_growth_path")


class Path(unittest.TestCase):
    def test_a_fresh_file_is_used_whole(self):
        ff, src = refresh(facts(), 9)
        self.assertEqual([g for g, _ in ff.rev_growth_path], [0.2, 0.25, 0.2, 0.1, 0.0606])
        self.assertTrue(src.startswith("import:"))

    def test_after_nine_days_yahoo_leads_and_the_file_gives_years_3_to_5(self):
        for age in (10, 31, 90):
            ff, src = refresh(facts(), age)
            self.assertEqual(ff.rev_growth_path, YAHOO + [[0.2, 20], [0.1, 12], [0.0606, 11]], age)
            self.assertEqual(src, "yahoo+import:bigdata.com(fmp) (2026-12-19)")
            notes = [f for f in ff.flags if "Bigdata" in f or "import" in f]
            self.assertEqual(len(notes), 1, notes)
            self.assertIn(f"อายุ {age} วัน", notes[0])

    def test_after_ninety_days_the_two_years_stand_alone(self):
        ff, src = refresh(facts(), 91)
        self.assertEqual((ff.rev_growth_path, src), (YAHOO, "yahoo"))

    def test_the_file_moves_on_with_the_fiscal_year(self):
        ff, _ = refresh(facts(last="2026-12-31", rev=121e9), 60)      # FY2026 reported: Yahoo is on 2027-28
        self.assertEqual([g for g, _ in ff.rev_growth_path], [0.25, 0.22, 0.1, 0.0606])

    def test_without_yahoo_the_file_serves_thirty_days(self):
        ff, src = refresh(facts(yahoo=None), 30)
        self.assertTrue(src.startswith("import:") and len(ff.rev_growth_path) == 5)
        self.assertFalse(refresh(facts(yahoo=None), 31)[0].rev_growth_path)

    def test_fmp_in_dollars_is_untouched(self):
        rows = [("2025-12-31", 100), ("2026-12-31", 130), ("2027-12-31", 160), ("2028-12-31", 180)]
        ff, src = refresh(facts(), 40, rows)
        self.assertEqual((src, ff.rev_growth_path[0][0]), ("fmp/estimates", 0.3))

    def test_tsm_takes_year_1_from_yahoo_and_the_rest_from_fmp(self):
        y = [[0.46, 38], [0.37, 40]]
        a, src = refresh(facts("TSM", y), 10, FMP_TWD)
        b, _ = refresh(facts("TSM", y), 40, FMP_TWD, scale=0.9637)          # FMP restated its rate
        self.assertEqual(src, "yahoo+fmp/estimates")
        self.assertEqual(a.rev_growth_path[0], [0.46, 38])
        self.assertEqual([g for g, _ in a.rev_growth_path[1:]], [0.386, 0.2623, 0.2075])
        for (g, _), (h, _) in zip(a.rev_growth_path, b.rev_growth_path):
            self.assertAlmostEqual(g, h, delta=2e-4)
        self.assertFalse([1 for i in dataquality.assess(b) if i["code"] == "fx_path_vs_record"])


class Fade(unittest.TestCase):
    def _fade(self, rows, **k):
        f = FinancialFacts("X"); f.rev_growth_path = rows
        path = E.consensus_growth_path(f, rebase=False)
        with mock.patch.object(E, "ntm_rebase", lambda f, r: r):
            return E.consensus_fade(f, path, 0.05, 10, **k)

    def test_two_years_alone_take_the_tested_fade(self):
        path, note = self._fade([[0.36, 30], [0.30, 30]], cyclical=False)
        self.assertEqual([round(g, 4) for g in path[:5]], [0.36, 0.30, 0.20, 0.14, 0.104])
        self.assertEqual(len(path), 9)
        self.assertIn("no analysts' years 3-5", note)

    def test_later_years_or_a_cyclical_keep_the_old_fade(self):
        three, note = self._fade([[0.36, 30], [0.30, 30], [0.25, 30]], cyclical=False)
        self.assertEqual(round(three[2], 4), 0.25)
        self.assertNotIn("no analysts'", note)
        self.assertGreater(self._fade([[0.36, 30], [0.30, 30]])[0][2], 0.26)


if __name__ == "__main__":
    unittest.main()
