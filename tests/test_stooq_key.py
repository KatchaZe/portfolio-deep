"""
test_stooq_key: Stooq needs an API key since March 2026. Without STOOQ_API_KEY nothing
is sent and the reason is explicit; with it the key rides as `apikey`; an HTML answer
is a named failure, and no error message carries the URL (it holds the key).
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from pipeline import prices
from sources import stooq, yahoo

CSV = "Date,Open,High,Low,Close,Volume\n2026-11-27,1,1,1,101.5,1000\n"


class _R:
    def __init__(self, status, text):
        self.status_code, self.text = status, text


class Http:
    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def get(self, url, params=None, headers=None, timeout=None):
        self.sent.append((url, dict(params or {})))
        return self.answer


class StooqKey(unittest.TestCase):
    def setUp(self):
        self.keep = config.STOOQ_API_KEY

    def tearDown(self):
        config.STOOQ_API_KEY = self.keep

    def test_no_key_sends_nothing_and_says_why(self):
        config.STOOQ_API_KEY = ""
        http = Http(_R(200, CSV))
        with self.assertRaises(stooq.StooqUnavailable) as cm:
            stooq.fetch_chart("MU", requests_mod=http)
        self.assertEqual(str(cm.exception), stooq.KEY_MISSING)
        self.assertIn("Stooq ต้องใช้ API key", stooq.KEY_MISSING)
        self.assertEqual(http.sent, [])
        self.assertEqual(stooq.status(), stooq.KEY_MISSING)

    def test_the_key_is_sent_as_apikey(self):
        config.STOOQ_API_KEY = "K123"
        http = Http(_R(200, CSV))
        self.assertEqual(stooq.fetch_chart("MU", requests_mod=http)["closes"], [101.5])
        self.assertEqual(http.sent[0][1], {"s": "mu.us", "i": "d", "apikey": "K123"})
        self.assertIsNone(stooq.status())

    def test_an_html_answer_is_named_and_the_key_never_leaks(self):
        config.STOOQ_API_KEY = "K123"
        for answer, why in ((_R(200, "<html>get an API key</html>"), stooq.HTML_ANSWER),
                            (_R(403, "denied"), "Stooq HTTP 403")):
            with self.assertRaises(stooq.StooqUnavailable) as cm:
                stooq.fetch_chart("MU", requests_mod=Http(answer))
            self.assertEqual(str(cm.exception), why)
            self.assertNotIn("K123", str(cm.exception))

    def test_the_short_ladder_names_the_missing_key(self):
        config.STOOQ_API_KEY = ""
        keep = yahoo.fetch_chart
        yahoo.fetch_chart = lambda *a, **k: (_ for _ in ()).throw(OSError("yahoo blocked"))
        try:
            with self.assertRaises(RuntimeError) as cm:
                prices.fetch_daily_series("MU")
        finally:
            yahoo.fetch_chart = keep
        self.assertIn(stooq.KEY_MISSING, str(cm.exception))


if __name__ == "__main__":
    unittest.main()
