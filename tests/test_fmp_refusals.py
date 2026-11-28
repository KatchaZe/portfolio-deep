"""
test_fmp_refusals: FMP plan refusals (402) are remembered per endpoint and ticker for 7
days and not sent again, named in the ticker's flags, counted as quota saved, and
forgotten when the API key or FMP_PLAN changes or a probe call answers 200.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from domain.facts import FinancialFacts
from pipeline import fmp_cache
from pipeline import fundamentals as fu
from sources import fmp

BODY_402 = ("Premium Query Parameter: 'Special Endpoint : This value set for 'symbol' is not "
            "available under your current subscription please visit our subscription page to "
            "upgrade your plan at https://site.financialmodelingprep.com/pricing-plans'")
ROWS = [{"date": "2027-09-02", "revenueAvg": 2.7e11, "epsAvg": 175.0, "numAnalystsRevenue": 30}]


class _R:
    def __init__(self, status, body):
        self.status_code = status
        self.text = body if isinstance(body, str) else json.dumps(body)
        self._body = body

    def json(self):
        return json.loads(self.text)


class Fake:
    """FMP whose plan covers MSFT only (until `covers_all` is set)."""

    def __init__(self):
        self.sent, self.covers_all = [], False

    def get(self, url, params=None, timeout=None):
        self.sent.append((fmp.endpoint_name(url, params), params.get("symbol"), params.get("apikey")))
        if params.get("symbol") == "MSFT" or self.covers_all:
            return _R(200, ROWS)
        return _R(402, BODY_402)


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


class RefusalCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fake, self.clock = Fake(), Clock()
        self.keep = (fmp._session_cached, fmp.LEDGER, fmp_cache.REFUSALS, config.FMP_PLAN,
                     config.FMP_REFUSAL_CACHE)
        fmp._session_cached = self.fake
        fmp.LEDGER = fmp.Ledger(os.path.join(self.tmp, "ledger.json"))
        fmp_cache.REFUSALS = fmp_cache.Refusals(os.path.join(self.tmp, "ref.json"), clock=self.clock)
        config.FMP_PLAN, config.FMP_REFUSAL_CACHE = "", True

    def tearDown(self):
        (fmp._session_cached, fmp.LEDGER, fmp_cache.REFUSALS, config.FMP_PLAN,
         config.FMP_REFUSAL_CACHE) = self.keep

    def sent_for(self, t):
        return [s for s in self.fake.sent if s[1] == t]

    def test_a_402_is_sent_once_within_7_days_and_counted_as_saved(self):
        self.assertEqual(fmp.fetch_estimates("MU", "k1"), [])
        self.assertEqual(fmp.fetch_estimates("MU", "k1"), [])
        self.clock.t += 6 * 3600                    # same day, a later refresh
        fmp.fetch_estimates("MU", "k1")
        self.assertEqual(len(self.sent_for("MU")), 1)
        self.assertEqual(fmp.LEDGER.saved(), 2)
        self.assertEqual(fmp.LEDGER.used(), 1)      # a saved call is not a sent one

    def test_a_covered_ticker_is_unaffected(self):
        fmp.fetch_estimates("MU", "k1")
        self.assertEqual(fmp.fetch_estimates("MSFT", "k1"), ROWS)
        self.assertEqual(fmp.fetch_estimates("MSFT", "k1"), ROWS)
        self.assertEqual(len(self.sent_for("MSFT")), 2)
        self.assertEqual(len(self.sent_for("MU")), 1)   # MSFT's 200 does not clear MU

    def test_refusals_are_per_endpoint_and_period(self):
        fmp.fetch_estimates("MU", "k1")
        fmp.fetch_estimates_quarter("MU", "k1")
        fmp.fetch_estimates_quarter("MU", "k1")
        self.assertEqual([s[0] for s in self.sent_for("MU")],
                         ["analyst-estimates (annual)", "analyst-estimates (quarter)"])

    def test_the_refusal_expires_after_7_days(self):
        fmp.fetch_estimates("MU", "k1")
        self.clock.t += 7 * 86400 + 1
        fmp.fetch_estimates("MU", "k1")
        self.assertEqual(len(self.sent_for("MU")), 2)

    def test_a_new_api_key_starts_clean(self):
        fmp.fetch_estimates("MU", "k1")
        fmp.fetch_estimates("LLY", "k1")
        fmp.fetch_estimates("MU", "k2")
        fmp.fetch_estimates("LLY", "k2")        # not today's probe: k2 holds no refusal
        self.assertEqual([s[2] for s in self.sent_for("MU")], ["k1", "k2"])
        self.assertEqual([s[2] for s in self.sent_for("LLY")], ["k1", "k2"])

    def test_a_new_fmp_plan_on_the_same_key_starts_clean(self):
        fmp.fetch_estimates("MU", "k1")
        config.FMP_PLAN = "starter"
        fmp.fetch_estimates("MU", "k1")
        self.assertEqual(len(self.sent_for("MU")), 2)

    def test_the_next_day_probe_finds_an_upgrade_and_clears_the_endpoint(self):
        fmp.fetch_estimates("MU", "k1")
        fmp.fetch_estimates("LLY", "k1")
        self.clock.t += 86400                         # next day, same key, plan upgraded
        self.fake.covers_all = True
        self.assertEqual(fmp.fetch_estimates("MU", "k1"), ROWS)        # the day's probe
        self.assertEqual(fmp.fetch_estimates("LLY", "k1"), ROWS)       # cleared with it
        self.assertEqual(fmp_cache.REFUSALS.count(fmp.key_id("k1")), 0)

    def test_the_probe_is_one_call_per_endpoint_per_day(self):
        for t in ("MU", "LLY", "AVGO"):
            fmp.fetch_estimates(t, "k1")
        self.clock.t += 86400
        for t in ("MU", "LLY", "AVGO"):
            fmp.fetch_estimates(t, "k1")
        self.assertEqual(len(self.fake.sent), 4)

    def test_the_switch_turns_the_cache_off(self):
        config.FMP_REFUSAL_CACHE = False
        fmp.fetch_estimates("MU", "k1")
        fmp.fetch_estimates("MU", "k1")
        self.assertEqual(len(self.sent_for("MU")), 2)

    def test_the_ticker_flag_names_endpoint_and_ticker(self):
        fmp.fetch_estimates("MU", "k1")
        ff = FinancialFacts("MU")
        fu._plan_refusal_flags(ff, "MU", "k1")
        self.assertEqual(len(ff.flags), 1)
        self.assertIn("FMP แพ็กเกจปัจจุบันไม่ครอบคลุม analyst-estimates (annual) ของ MU", ff.flags[0])
        self.assertIn("HTTP 402", ff.flags[0])
        self.assertIn("not available under your current subscription", ff.flags[0])
        self.assertNotIn("http", ff.flags[0].replace("HTTP", ""))   # the upgrade URL is cut


class PlanRefusalParse(unittest.TestCase):
    def test_402_text_and_json_bodies(self):
        self.assertIn("current subscription", fmp.plan_refusal(_R(402, BODY_402)))
        self.assertEqual(fmp.plan_refusal(_R(402, {"Error Message": "Restricted Endpoint"})),
                         "Restricted Endpoint")

    def test_a_bad_key_403_and_a_200_are_not_plan_refusals(self):
        self.assertIsNone(fmp.plan_refusal(_R(403, {"Error Message": "Invalid API KEY."})))
        self.assertIsNone(fmp.plan_refusal(_R(200, ROWS)))
        self.assertIsNone(fmp.plan_refusal(_R(429, "Limit Reach")))

    def test_a_403_that_names_the_plan_is_one(self):
        self.assertTrue(fmp.plan_refusal(_R(403, "Exclusive Endpoint : upgrade your plan")))


if __name__ == "__main__":
    unittest.main()
