"""
test_yahoo_crumb: the getcrumb answer is validated (never an HTML page or an error text
stored as the crumb), retried once on a fresh cookie session, and a 429 backs off,
starts a cooldown and is recorded with its real status in the flag and provenance.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from domain.facts import FinancialFacts
from pipeline import normalize
from sources import yahoo

QS = {"quoteSummary": {"result": [{"price": {"regularMarketPrice": {"raw": 100.0}}}]}}


class _R:
    def __init__(self, status, text="", ctype="text/plain", reason=None, headers=None, body=None):
        self.status_code, self.text, self.reason = status, text, reason
        self.headers = {"content-type": ctype, **(headers or {})}
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class Yahoo:
    """A fake requests module. `crumbs` and `qs` are answered in order (last repeats)."""

    def __init__(self, crumbs, qs):
        self.crumbs, self.qs, self.log, self.sessions = list(crumbs), list(qs), [], 0

    def _next(self, seq):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def Session(self):
        fake = self
        fake.sessions += 1

        class S:
            headers = {}

            def get(self, url, params=None, timeout=None):
                fake.log.append((url, dict(params or {})))
                if "getcrumb" in url:
                    return fake._next(fake.crumbs)
                if "quoteSummary" in url:
                    return fake._next(fake.qs)
                return _R(200, "<html>cookie</html>", "text/html")
        return S()

    def qs_calls(self):
        return [p for u, p in self.log if "quoteSummary" in u]


class CrumbAndStatus(unittest.TestCase):
    def setUp(self):
        self.slept, self.now = [], [1000.0]
        self.keep = (yahoo._sleep, yahoo._clock, dict(yahoo._cooldown))
        yahoo._sleep = self.slept.append
        yahoo._clock = lambda: self.now[0]
        yahoo._cooldown.update(until=0.0, status=None)

    def tearDown(self):
        yahoo._sleep, yahoo._clock = self.keep[0], self.keep[1]
        yahoo._cooldown.clear(); yahoo._cooldown.update(self.keep[2])

    def test_an_html_crumb_is_never_used_and_a_fresh_session_retries_once(self):
        y = Yahoo([_R(200, "<!doctype html><html>consent</html>", "text/html; charset=utf-8"),
                   _R(200, "AbC.dEf/123")], [_R(200, body=QS)])
        self.assertEqual(yahoo.fetch_consensus("MU", requests_mod=y, retries=1), QS)
        self.assertEqual(y.sessions, 2)                      # inside one round
        self.assertEqual([p["crumb"] for p in y.qs_calls()], ["AbC.dEf/123"])

    def test_a_429_text_is_not_a_crumb(self):
        crumb, why = yahoo.parse_crumb(_R(429, "Too Many Requests", reason="Too Many Requests"))
        self.assertIsNone(crumb)
        self.assertEqual(why, "Yahoo 429 Too Many Requests")
        self.assertIsNone(yahoo.parse_crumb(_R(200, "x" * 65))[0])
        self.assertIsNone(yahoo.parse_crumb(_R(200, "Too Many Requests"))[0])
        self.assertEqual(yahoo.parse_crumb(_R(200, " AbC.dEf/123\n"))[0], "AbC.dEf/123")

    def test_no_valid_crumb_sends_no_quotesummary_and_records_why(self):
        y = Yahoo([_R(200, "<html></html>", "text/html")], [_R(200, body=QS)])
        out = yahoo.fetch_consensus("MU", requests_mod=y, retries=1)
        self.assertEqual(y.qs_calls(), [])
        self.assertEqual(out, {"_error": "Yahoo crumb answered with an HTML page"})
        self.assertEqual(yahoo.LAST_STATUS["MU"], "Yahoo crumb answered with an HTML page")

    def test_a_429_backs_off_records_the_status_and_cools_down(self):
        y = Yahoo([_R(200, "AbC")], [_R(429, "Too Many Requests", headers={"retry-after": "12"})])
        out = yahoo.fetch_consensus("MU", requests_mod=y)
        self.assertEqual(out, {"_error": "Yahoo 429 Too Many Requests"})
        self.assertEqual(self.slept, [12.0])                 # Retry-After honoured
        self.assertEqual(len(y.qs_calls()), 1)               # no query1, no rounds 2-3
        self.now[0] += 30                                    # inside the cooldown
        out2 = yahoo.fetch_consensus("LLY", requests_mod=y)
        self.assertEqual(len(y.qs_calls()), 1)               # LLY was not sent
        self.assertIn("Yahoo 429 Too Many Requests", out2["_error"])
        self.assertIn("not sent", out2["_error"])
        self.now[0] += yahoo.COOLDOWN_429_S
        y.qs = [_R(200, body=QS)]
        self.assertEqual(yahoo.fetch_consensus("LLY", requests_mod=y), QS)

    def test_a_429_without_retry_after_waits_the_named_backoff(self):
        y = Yahoo([_R(200, "AbC")], [_R(429, "")])
        yahoo.fetch_consensus("MU", requests_mod=y)
        self.assertEqual(self.slept, [yahoo.BACKOFF_429_S])

    def test_a_429_on_getcrumb_starts_the_cooldown_too(self):
        y = Yahoo([_R(429, "Too Many Requests")], [_R(200, body=QS)])
        out = yahoo.fetch_consensus("MU", requests_mod=y)
        self.assertEqual(out["_error"], "Yahoo 429 Too Many Requests")
        self.assertEqual(y.sessions, 1)                      # no fresh-session retry into a 429
        self.assertGreater(yahoo._cooldown["until"], self.now[0])

    def test_the_flag_and_provenance_carry_the_real_status(self):
        ff = FinancialFacts("MU")
        normalize._apply_yahoo(ff, {"_error": "Yahoo 429 Too Many Requests"})
        self.assertTrue(any("yahoo unavailable (Yahoo 429 Too Many Requests)" in f for f in ff.flags))
        self.assertEqual(ff.provenance["yahoo"], "Yahoo 429 Too Many Requests")

    def test_impersonation_is_off_by_default_and_falls_back_without_the_package(self):
        self.assertFalse(config.YAHOO_IMPERSONATE)
        import requests
        keep = config.YAHOO_IMPERSONATE
        config.YAHOO_IMPERSONATE = True
        try:
            s = yahoo._new_session(requests)
            self.assertTrue(hasattr(s, "get"))
        finally:
            config.YAHOO_IMPERSONATE = keep


if __name__ == "__main__":
    unittest.main()
