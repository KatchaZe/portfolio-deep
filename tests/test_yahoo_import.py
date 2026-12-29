"""Yahoo's estimates read on the user's PC, for a refresh Yahoo refuses (2026-12-29: 429 for
all 25 names on Render, so the free years 1-2 never reached the model).

Run: python -m tests.test_yahoo_import
"""
import copy
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from pipeline import fundamentals as fu, normalize
from sources import yahoo, yahoo_import as yi
from tests import test_combined_years as years
from tools import webull_sync as ws

TODAY = dt.date(2026, 12, 30)
RAW = lambda v: {"raw": v}      # noqa: E731
RESULT = {
    "earningsTrend": {"trend": [
        {"period": "0y", "endDate": "2026-12-31", "revenueEstimate": {"growth": RAW(.25), "numberOfAnalysts": RAW(33)},
         "earningsEstimate": {"avg": RAW(5.0)}},
        {"period": "+1y", "endDate": "2027-12-31", "revenueEstimate": {"growth": RAW(.22), "numberOfAnalysts": RAW(31)},
         "earningsEstimate": {"avg": RAW(6.0)}}]},
    "earningsHistory": {"history": []},
    "defaultKeyStatistics": {"forwardEps": RAW(6.0), "beta": RAW(9.9), "sharesOutstanding": RAW(1)},
    "financialData": {"financialCurrency": "USD", "currentPrice": RAW(1.0)},
    "price": {"currency": "USD", "regularMarketPrice": RAW(1.0), "marketCap": RAW(2.0)}}
REFUSED = {"_error": "Yahoo 429 Too Many Requests"}


def doc(as_of="2026-12-30", schema=yi.SCHEMA):
    return {"schema": schema, "records": {"XYZ": {"as_of": as_of, "result": RESULT}}}


class App(unittest.TestCase):
    def test_a_live_answer_always_wins(self):
        live = {"quoteSummary": {"result": [{"x": 1}]}}
        self.assertIs(yi.stand_in(live, "XYZ", TODAY, lambda: self.fail("file read")), live)

    def test_a_refusal_takes_the_file_and_says_so(self):
        got = yi.stand_in(REFUSED, "XYZ", TODAY, doc)
        ff = normalize.build("XYZ", yahoo_qs=got)
        self.assertEqual(ff.rev_growth_path, [[.25, 33], [.22, 31]])
        self.assertEqual(ff.provenance["yahoo_read_on"], "2026-12-30")
        self.assertTrue(any("คอมของคุณ" in f and "2026-12-30" in f and "429" in f for f in ff.flags), ff.flags)
        self.assertFalse(any(f.startswith("yahoo unavailable") for f in ff.flags))

    def test_price_beta_and_count_never_come_from_the_file(self):
        y = yahoo.parse_consensus(yi.stand_in(REFUSED, "XYZ", TODAY, doc))
        self.assertEqual([y[k] for k in ("price", "beta", "shares", "market_cap")], [None] * 4)
        self.assertIsNotNone(y["forward_eps"])

    def test_old_missing_or_broken_files_are_not_used(self):
        def boom():
            raise RuntimeError("drive")
        for f in (lambda: doc("2026-11-29"), lambda: doc("2027-01-02"), lambda: doc(schema="x"), lambda: None,
                  lambda: {"schema": yi.SCHEMA, "records": {"XYZ": {}}}, boom):
            self.assertIs(yi.stand_in(REFUSED, "XYZ", TODAY, f), REFUSED)
        self.assertIsNot(yi.stand_in(REFUSED, "XYZ", TODAY, lambda: doc("2026-11-30")), REFUSED)   # 30 days

    def test_the_file_gives_years_1_2_and_keeps_its_own_date(self):
        ff = years.facts()                                          # Yahoo's years 1-2 on the facts
        ff.provenance["yahoo_read_on"] = "2026-12-28"
        ff, src = years.refresh(ff, 11)                             # 2026-12-30
        self.assertTrue(src.startswith("yahoo+import:"))
        self.assertEqual(ff.consensus_as_of, "2026-12-28")
        live, _ = years.refresh(years.facts(), 11)
        self.assertEqual(live.consensus_as_of, "2026-12-30")

    def test_a_refresh_asks_the_file_only_after_yahoo(self):
        with mock.patch.object(fu.yahoo, "fetch_consensus", lambda t: REFUSED), \
             mock.patch.object(yi, "load", lambda p, n: doc()), mock.patch.object(fu, "_app_today", lambda: TODAY):
            self.assertEqual(fu._yahoo_answer("XYZ")["_read_on"], "2026-12-30")
            self.assertIs(fu._yahoo_answer("ABC"), REFUSED)

    def test_drive_is_asked_every_ten_minutes_and_the_copy_serves_an_outage(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(yi._state, {"at": None, "doc": None}):
            path, asked = os.path.join(d, "c", "y.json"), []
            read = lambda n: asked.append(n) or doc()               # noqa: E731
            for clock in (0, 599):
                self.assertEqual(yi.load(path, "y.json", lambda: clock, read), doc())
            self.assertEqual(len(asked), 1)
            self.assertEqual(yi.load(path, "y.json", lambda: 601, lambda n: None), doc())

    def test_both_sides_agree_on_the_format(self):
        self.assertEqual((ws.YAHOO_KEEP, ws.YAHOO_FILE), (yi.KEEP, config.YAHOO_IMPORT_NAME))
        out = ws.merge_yahoo({"XYZ": RESULT}, None, ["XYZ"], "2026-12-30")
        self.assertIsNotNone(yi.record(out, "XYZ", TODAY))


def rows(end0, end1, ago, g0=.6814, g1=.5648, ccy="USD"):
    row = lambda p, e, g, a, eps: {"period": p, "endDate": e, "earningsEstimate": {"avg": RAW(eps)},   # noqa: E731
                                   "revenueEstimate": {"growth": RAW(g), "yearAgoRevenue": RAW(a), "numberOfAnalysts": RAW(38),
                                                       "revenueCurrency": ccy}}
    return {"quoteSummary": {"result": [{"earningsTrend": {"trend": [
        row("0y", end0, g0, ago, 20.0), row("+1y", end1, g1, ago * (1 + g0), 31.0)]}}]}}


class YearLabels(unittest.TestCase):
    """AVGO, 2026-12-30: FY2026 (to 2026-11-01) reported, Yahoo's figures moved on, its dates not."""
    FILED = [106.531e9, 63.887e9]

    def path(self, qs, last="2026-11-01", filed=FILED):
        out = yahoo.align_years(qs, last, lambda ccy: filed if ccy == "USD" else [])
        return yahoo.parse_revenue_path(out, last), out

    def test_figures_a_year_ahead_of_their_dates(self):
        got, out = self.path(rows("2026-10-31", "2027-10-31", 106.531e9))
        self.assertEqual(got, [[.6814, 38], [.5648, 38]])
        self.assertEqual([t["endDate"] for t in out["quoteSummary"]["result"][0]["earningsTrend"]["trend"]],
                         ["2027-10-31", "2028-10-30"])

    def test_a_reported_year_that_yahoo_has_not_moved_is_dropped(self):
        self.assertEqual(self.path(rows("2026-10-31", "2027-10-31", 63.887e9, g0=.667))[0], [[.5648, 38]])

    def test_a_slow_grower_is_told_apart_by_the_nearer_year(self):
        filed = [101e9, 100e9]
        self.assertEqual(len(self.path(rows("2026-10-31", "2027-10-31", 101e9), filed=filed)[0]), 2)
        self.assertEqual(len(self.path(rows("2026-10-31", "2027-10-31", 100e9), filed=filed)[0]), 1)

    def test_dates_already_moved_are_left_alone(self):
        qs = rows("2027-10-31", "2028-10-31", 106.531e9)
        self.assertIs(self.path(qs)[1], qs)

    def test_what_cannot_be_checked_is_left_out_not_guessed(self):
        for qs, filed in ((rows("2026-10-31", "2027-10-31", 106.531e9, ccy="TWD"), self.FILED),
                          (rows("2026-10-31", "2027-10-31", 200e9), self.FILED)):
            self.assertEqual(self.path(qs, filed=filed)[0], [])

    def test_a_filer_in_another_currency_is_compared_in_its_own(self):
        ff = years.facts()
        ff.currency, ff.revenue_annuals = "EUR", [110e9, 99e9]          # USD, at 1.1
        ff.revenue_annuals_dated = [["2026-11-01", 110e9], ["2025-11-02", 99e9]]
        normalize._apply_yahoo(ff, rows("2026-10-31", "2027-10-31", 100e9, ccy="EUR"), fx_rate=1.1)
        self.assertEqual(ff.rev_growth_path, [[.6814, 38], [.5648, 38]])


def answer(code=200, result=None, text="tok"):
    def raise_for_status():
        if code >= 400:
            raise RuntimeError(f"HTTP {code}")
    return SimpleNamespace(status_code=code, text=text, raise_for_status=raise_for_status,
                           json=lambda: {"quoteSummary": {"result": [copy.deepcopy(result)] if result else None}})


class Script(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.sent, self.asked = [], []
        for name, val in (("HERE", self.dir), ("LOG_FILE", self.dir / "x.log"), ("YAHOO_GAP_S", 0),
                          ("drive_service", lambda: None), ("store_tickers", lambda svc: ["AAA", "BBB", "CCC"]),
                          ("upload", lambda svc, data, name: self.sent.append((name, json.loads(data))) or "ok")):
            p = mock.patch.object(ws, name, val); p.start(); self.addCleanup(p.stop)

    def _run(self, answers):
        def get(url, params=None, timeout=None):
            t = url.rsplit("/", 1)[1]
            self.asked.append(t)
            return answers[t]
        with mock.patch.object(ws, "yahoo_session", lambda: (SimpleNamespace(get=get), "tok")):
            return ws.run_yahoo()

    def test_every_name_goes_up_without_price(self):
        self.assertEqual(self._run({t: answer(result=RESULT) for t in ("AAA", "BBB", "CCC")}), 0)
        name, d = self.sent[0]
        self.assertEqual((name, sorted(d["records"])), ("yahoo_consensus.json", ["AAA", "BBB", "CCC"]))
        self.assertEqual(d["records"]["AAA"]["result"]["price"], {"currency": "USD"})

    def test_a_429_stops_at_once_and_keeps_the_last_records(self):
        old = {"records": {t: {"as_of": "2026-12-26", "result": RESULT} for t in ("BBB", "CCC", "SOLD")}}
        (self.dir / ws.YAHOO_FILE).write_text(json.dumps(old), encoding="utf-8")
        self.assertEqual(self._run({"AAA": answer(result=RESULT), "BBB": answer(429)}), 1)
        self.assertEqual(self.asked, ["AAA", "BBB"])
        recs = self.sent[0][1]["records"]
        self.assertEqual({t: r["as_of"] for t, r in recs.items()},
                         {"AAA": dt.date.today().isoformat(), "BBB": "2026-12-26", "CCC": "2026-12-26"})

    def test_one_name_without_estimates_does_not_stop_the_rest(self):
        self.assertEqual(self._run({"AAA": answer(404), "BBB": answer(result={"earningsTrend": {"trend": []}}),
                                    "CCC": answer(result=RESULT)}), 0)
        self.assertEqual(list(self.sent[0][1]["records"]), ["CCC"])

    def test_nothing_read_uploads_nothing(self):
        self.assertEqual(self._run({"AAA": answer(429)}), 1)
        self.assertEqual(self.sent, [])

    def test_one_part_failing_never_stops_the_other(self):
        done = []
        with mock.patch.object(ws, "run_webull", mock.Mock(side_effect=RuntimeError("token"))), \
             mock.patch.object(ws, "run_yahoo", lambda: done.append(1) or 0):
            self.assertEqual(ws.run(), 1)
        self.assertEqual(done, [1])

    def test_the_names_come_from_the_store(self):
        store = json.dumps({"holdings": {"TSM": {}, "NVDA": {}}, "watchlist": ["MU", "TSM"]}).encode()
        call = lambda v: SimpleNamespace(execute=lambda: v)        # noqa: E731
        files = SimpleNamespace(list=lambda **k: call({"files": [{"id": "1"}]}), get_media=lambda fileId: call(store))
        with mock.patch.object(ws, "store_tickers", ORIG_TICKERS):
            self.assertEqual(ws.store_tickers(SimpleNamespace(files=lambda: files)), ["TSM", "NVDA", "MU"])


ORIG_TICKERS = ws.store_tickers

if __name__ == "__main__":
    unittest.main()
