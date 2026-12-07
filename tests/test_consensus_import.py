"""
test_consensus_import — the connector consensus file (sources/consensus_import), the
provider-agnostic resolver (sources/consensus_source) and the refresh hook behind
CONSENSUS_IMPORT. MU estimates are the Bigdata.com (FMP) figures read 2026-11-29;
the filed revenue anchor and the price are synthetic.
"""
import copy
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import store
from domain.facts import FinancialFacts
from pipeline import fundamentals as fu
from sources import consensus_import as ci
from sources.consensus_source import ConsensusRecord, Refusal, resolve, revenue_path

TODAY = dt.date(2026, 11, 29)
MU = {"ticker": "MU", "as_of": "2026-11-29", "source": "bigdata.com(fmp)", "currency": "USD",
      "unit": "billions",
      "years": [
          {"fy_end": "2026-09-03", "revenue": {"mean": 100.0, "n": 30}},
          {"fy_end": "2027-09-02", "revenue": {"mean": 277.36, "low": 250.0, "high": 300.0, "n": 30},
           "ebit": {"mean": 235.54}, "eps": {"mean": 175.22, "n": 28}},
          {"fy_end": "2028-08-31", "revenue": {"mean": 321.35, "n": 20}, "eps": {"mean": 200.0}},
          {"fy_end": "2029-08-30", "revenue": {"mean": 317.86, "n": 8}},
          {"fy_end": "2030-08-29", "revenue": {"mean": 392.83, "n": 3}}],
      "price_target": {"mean": 1590.0, "low": 900.0, "high": 2200.0, "n": 70}}


def doc(*records):
    return {"schema": ci.SCHEMA, "generated_at": "2026-11-29T03:00:00Z",
            "records": [copy.deepcopy(r) for r in records]}


def mu(**change):
    r = copy.deepcopy(MU)
    r.update(change)
    return r


def reason(record):
    good, bad = ci.parse_file(doc(record), TODAY)
    return bad.get(record["ticker"])


class ParseFile(unittest.TestCase):
    def test_valid_record_is_scaled_by_its_unit(self):
        good, bad = ci.parse_file(doc(MU), TODAY)
        self.assertEqual(bad, {})
        y = good["MU"].years[1]
        self.assertEqual(y.revenue.mean, 277.36e9)
        self.assertEqual(y.ebit.mean, 235.54e9)
        self.assertEqual(y.eps.mean, 175.22)                 # per share: never scaled
        self.assertEqual(good["MU"].price_target.n, 70)
        self.assertEqual(good["MU"].source, "import:bigdata.com(fmp)")

    def test_unit_is_required(self):
        self.assertIn("unit must be one of", reason(mu(unit=None)))

    def test_staleness_limit_is_inclusive_at_nine_days(self):      # E150: weekly task + slack
        self.assertIsNone(reason(mu(as_of="2026-11-20")))
        self.assertIn("stale", reason(mu(as_of="2026-11-19")))

    def test_future_as_of_is_refused(self):
        self.assertIn("in the future", reason(mu(as_of="2026-11-30")))

    def test_low_above_mean_is_refused(self):
        r = mu()
        r["years"][1]["revenue"]["low"] = 290.0
        self.assertIn("low <= mean <= high", reason(r))

    def test_year_on_year_outlier_is_refused(self):
        r = mu()
        r["years"][2]["revenue"]["mean"] = 2773.6           # a 10x typo in one year
        self.assertIn("outlier", reason(r))

    def test_missing_fiscal_year_is_refused(self):
        r = mu()
        del r["years"][2]                                    # 2027 -> 2029, two years apart
        self.assertIn("days apart", reason(r))

    def test_duplicate_ticker_rejects_both_copies(self):
        good, bad = ci.parse_file(doc(MU, MU), TODAY)
        self.assertNotIn("MU", good)
        self.assertIn("twice", bad["MU"])

    def test_wrong_schema_rejects_the_file(self):
        with self.assertRaises(ci.ImportError_):
            ci.parse_file({"schema": "other", "records": [MU]}, TODAY)


class AgainstFilings(unittest.TestCase):
    def setUp(self):
        self.rec = ci.parse_file(doc(MU), TODAY)[0]["MU"]

    def test_aligned_record_passes(self):
        self.assertIsNone(ci.check_against_filings(self.rec, "2026-09-03", 100e9, 900.0))

    def test_calendar_year_consensus_against_a_september_filer(self):
        why = ci.check_against_filings(self.rec, "2026-12-31", 100e9, 900.0)
        self.assertIn("do not line up", why)

    def test_revenue_scale_error(self):
        why = ci.check_against_filings(self.rec, "2026-09-03", 100e6, 900.0)   # anchor in $M
        self.assertIn("unit or currency error", why)

    def test_forward_pe_band(self):
        why = ci.check_against_filings(self.rec, "2026-09-03", 100e9, 900_000.0)
        self.assertIn("forward P/E", why)

    def test_currency_must_match_the_filer(self):
        why = ci.check_against_filings(self.rec, "2026-09-03", 100e9, 900.0, "TWD")
        self.assertIn("not the filer's", why)


class _Fixed:
    def __init__(self, name, answer):
        self.name, self.answer = name, answer

    def get(self, ticker):
        return self.answer


class Resolve(unittest.TestCase):
    def setUp(self):
        self.rec = ci.parse_file(doc(MU), TODAY)[0]["MU"]

    def test_first_usable_wins_and_refusals_are_kept(self):
        srcs = [_Fixed("fmp", Refusal("fmp", "HTTP 402: symbol not in the free plan")),
                _Fixed("import", self.rec)]
        res = resolve(srcs, "MU", "2026-09-03")
        self.assertIs(res.record, self.rec)
        self.assertEqual(res.refusals[0].reason, "HTTP 402: symbol not in the free plan")
        self.assertEqual(res.provenance["rev_growth_path"], "import:bigdata.com(fmp) (2026-11-29)")

    def test_a_disagreeing_later_source_is_reported_not_dropped(self):
        other = ConsensusRecord("MU", "2026-11-28", "yahoo", "USD",
                                tuple(y if y.fy_end != "2027-09-02" else
                                      y.__class__(y.fy_end, y.revenue.__class__(250e9, n=25))
                                      for y in self.rec.years))
        res = resolve([_Fixed("import", self.rec), _Fixed("yahoo", other)], "MU", "2026-09-03")
        self.assertIs(res.record, self.rec)
        self.assertEqual(len(res.disagreements), 1)
        self.assertIn("yahoo revenue 2027-09-02", res.disagreements[0]["text"])

    def test_check_refusal_moves_on_to_the_next_source(self):
        res = resolve([_Fixed("import", self.rec)], "MU", "2026-09-03",
                      check=lambda r: "fiscal years do not line up")
        self.assertIsNone(res.record)
        self.assertEqual(res.refusals[0].reason, "fiscal years do not line up")

    def test_a_raising_provider_is_a_refusal(self):
        class Boom:
            name = "boom"

            def get(self, t):
                raise RuntimeError("socket closed")
        res = resolve([Boom(), _Fixed("import", self.rec)], "MU", "2026-09-03")
        self.assertIs(res.record, self.rec)
        self.assertIn("socket closed", res.refusals[0].reason)

    def test_revenue_path_starts_from_the_filed_year(self):
        path = revenue_path(self.rec, "2026-09-03", 100e9)
        self.assertEqual([p[0] for p in path], [1.7736, 0.1586, -0.0109, 0.2359])
        self.assertEqual([p[1] for p in path], [30, 20, 8, 3])


class FileSource(unittest.TestCase):
    def test_missing_file_is_a_refusal_with_its_reason(self):
        src = ci.FileImportSource("/nonexistent/consensus_import.json", TODAY)
        self.assertIn("consensus_import.json ใช้ไม่ได้", src.get("MU").reason)

    def test_absent_and_rejected_tickers_say_which(self):
        src = ci.FileImportSource(None, TODAY, loader=lambda: doc(MU, mu(ticker="MCD", unit="x")))
        self.assertEqual(src.get("NVDA").reason, "not in the import file")
        self.assertIn("rejected: unit", src.get("MCD").reason)
        self.assertEqual(src.get("mu").ticker, "MU")


class RefreshHook(unittest.TestCase):
    def setUp(self):
        self.keep = (config.CONSENSUS_IMPORT_ENABLED, config.CONSENSUS_IMPORT_PATH,
                     config.FINNHUB_API_KEY, config.ALPHAVANTAGE_API_KEY, store.today)
        self.dir = tempfile.mkdtemp()
        config.CONSENSUS_IMPORT_PATH = os.path.join(self.dir, "consensus_import.json")
        with open(config.CONSENSUS_IMPORT_PATH, "w") as fh:
            json.dump(doc(MU), fh)
        config.FINNHUB_API_KEY = config.ALPHAVANTAGE_API_KEY = ""
        store.today = lambda: "2026-11-29"

    def tearDown(self):
        (config.CONSENSUS_IMPORT_ENABLED, config.CONSENSUS_IMPORT_PATH,
         config.FINNHUB_API_KEY, config.ALPHAVANTAGE_API_KEY, store.today) = self.keep

    def facts(self):
        ff = FinancialFacts("MU")
        ff.price, ff.fiscal_year, ff.revenue_annuals = 900.0, "2026-09-03", [100e9]
        return ff

    def test_flag_off_leaves_the_refresh_untouched(self):
        config.CONSENSUS_IMPORT_ENABLED = False
        ff = self.facts()
        fu._estimate_path(ff, "MU", "")
        fu._blend_forward_eps(ff, "MU", None)
        self.assertFalse(ff.rev_growth_path)
        self.assertIsNone(ff.forward_eps)

    def test_flag_on_fills_path_and_eps_with_provenance(self):
        config.CONSENSUS_IMPORT_ENABLED = True
        ff = self.facts()
        fu._estimate_path(ff, "MU", "")
        fu._blend_forward_eps(ff, "MU", None)
        self.assertEqual(ff.rev_growth_path[0], [1.7736, 30])
        self.assertEqual(ff.provenance["rev_growth_path"], "import:bigdata.com(fmp) (2026-11-29)")
        self.assertEqual(ff.provenance["forward_eps"], "consensus-blend(import)")
        # NTM on 2026-11-29: 277 days of FY2027 left -> 0.759 x 175.22 + 0.241 x 200
        self.assertAlmostEqual(ff.forward_eps, 181.19, places=1)

    def test_replacing_a_yahoo_path_is_flagged(self):
        config.CONSENSUS_IMPORT_ENABLED = True
        ff = self.facts()
        ff.set("rev_growth_path", [[0.5, 10], [0.1, 8]], "yahoo")
        fu._estimate_path(ff, "MU", "")
        self.assertTrue(any("replaced the yahoo revenue path" in f for f in ff.flags), ff.flags)

    def test_a_rejected_import_is_flagged_with_its_reason(self):
        config.CONSENSUS_IMPORT_ENABLED = True
        with open(config.CONSENSUS_IMPORT_PATH, "w") as fh:
            json.dump(doc(mu(as_of="2026-11-10")), fh)
        ff = self.facts()
        fu._estimate_path(ff, "MU", "")
        self.assertFalse(ff.rev_growth_path)
        self.assertTrue(any("consensus import not used: rejected: stale" in f for f in ff.flags),
                        ff.flags)


if __name__ == "__main__":
    unittest.main()
