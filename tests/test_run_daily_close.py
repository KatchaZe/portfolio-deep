"""test_run_daily_close: Run Daily takes a close as soon as the session is over
(2026-12-29: a run at 08:46 Bangkok still showed the 24 Dec close, 4h46 after the 28 Dec one).

Run: python -m tests.test_run_daily_close
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import pricing                                   # noqa: E402
from pipeline import daily, pricecache, prices               # noqa: E402
from sources import yahoo                                    # noqa: E402
from tests._harness import ROOT, check, run_suite            # noqa: E402

UTC = dt.timezone.utc
DATES, CLOSES = ["2026-12-23", "2026-12-24", "2026-12-28"], [1.0, 2.0, 3.0]
END = 1798491600                                    # 2026-12-28 16:00 New York


def at(*a):
    return dt.datetime(*a, tzinfo=UTC)


def last(now):
    return pricing.t1_close(CLOSES, DATES, pricing.session_cut(now))


def test_close_counts_once_the_session_is_over():
    print("D1 the finished session counts the same evening, an open one never")
    check(last(at(2026, 12, 29, 1, 46)) == (3.0, "2026-12-28"), "08:46 Bangkok: last night's close")
    check(last(at(2026, 12, 28, 16, 45)) == (2.0, "2026-12-24"), "mid-session: the previous close")
    check(last(at(2026, 12, 28, 21, 29)) == (2.0, "2026-12-24"), "16:29 New York: not yet")
    check(last(at(2026, 12, 28, 21, 30)) == (3.0, "2026-12-28"), "16:30 New York: yes")
    check(pricing.session_cut(at(2026, 7, 1, 20, 30)) == "2026-07-02", "summer time: 20:30 UTC")
    check(pricing.session_cut(at(2026, 7, 1, 20, 29)) == "2026-07-01", "summer time: 20:29 UTC not yet")


def test_coin_bar_waits():
    print("D2 a coin's day is not over at the stock market's close")
    now = at(2026, 12, 28, 22, 0)
    check(pricing.cut_for("BTC-USD", now) == "2026-12-28", "BTC-USD: the 28 Dec bar still moves")
    check(pricing.cut_for("GLD", now) == "2026-12-29", "GLD: finished")


def _yahoo(close, traded=END, price=738.58, end=END):
    res = {"meta": {"regularMarketPrice": price, "regularMarketTime": traded,
                    "currentTradingPeriod": {"regular": {"start": END - 23400, "end": end}}},
           "timestamp": [1798122600, END - 23400],
           "indicators": {"quote": [{"close": [740.23, close], "volume": [100, 200]}],
                          "adjclose": [{"adjclose": [740.23, close]}]}}

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"chart": {"result": [res]}}

    class M:
        @staticmethod
        def get(*a, **k):
            return R()
    return M


def _chart(now, **kw):
    clock, yahoo._clock = yahoo._clock, lambda: now
    try:
        return yahoo.fetch_chart("SPY", requests_mod=_yahoo(**kw))
    finally:
        yahoo._clock = clock


def test_null_close_is_read_from_the_quote():
    print("D3 Yahoo's empty close after the session is its own closing price")
    d = _chart(END + 17000, close=None)
    check(d["closes"] == [740.23, 738.58] and d["adj_closes"][-1] == 738.58
          and d["dates"][-1] == "2026-12-28", "filled from regularMarketPrice", str(d))
    check(len(_chart(END - 60, close=None, traded=END - 60)["closes"]) == 1, "session open: stays out")
    check(len(_chart(END + 17000, close=None, traded=END - 7200)["closes"]) == 1,
          "a quote two hours older than the close: stays out")
    check(_chart(END + 17000, close=738.6)["closes"][-1] == 738.6, "a filed close is never replaced")
    d = _chart(END + 50000, close=None, end=END + 86400)
    check(d["closes"][-1] == 738.58, "still filled once Yahoo's period moved to the next day")


def test_cache_ends_with_the_session():
    print("D4 the price cache does not outlive a close")
    with tempfile.TemporaryDirectory() as d:
        pay = {"closes": [1, 2, 2.5], "dates": DATES}          # 2.5 = a mid-session price
        pricecache.write("X", pay, d, now=at(2026, 12, 28, 17, 25).timestamp())
        same = pricecache.read_fresh("X", cache_dir=d, now=at(2026, 12, 28, 20, 0).timestamp())
        check(same == {"closes": [1, 2], "dates": DATES[:2]}, "same session: served, finished days only", str(same))
        check(pricecache.read_fresh("X", cache_dir=d, now=at(2026, 12, 28, 21, 31).timestamp()) is None,
              "after the close: fetched again")
        old = pricecache.read_any("X", cache_dir=d)
        check(old["closes"] == [1, 2], "an outage days later: the mid-session price is not a close", str(old))


def test_lagging_cache_is_asked_again():
    print("D5 a cached series without the last close is fetched again, without FMP")
    now = at(2026, 12, 29, 1, 46)
    check(pricing.lags(DATES[:2], now) and not pricing.lags(DATES, now), "lags() reads the last weekday")
    check(not pricing.lags(["2026-12-24"], at(2026, 12, 24, 22, 0)), "Thursday evening: up to date")
    check(not pricing.lags(["2026-12-18"], at(2026, 12, 20, 12, 0)), "Sunday: Friday's close is the last")
    old = {"closes": [1.0] * 300, "volumes": [1] * 300, "dates": ["2020-01-02"] * 300}
    new = dict(old, dates=["2020-01-03"] * 300, source="yahoo", dividend_adjusted=True)
    spent = []
    keep = (pricecache.read_fresh, pricecache.write, prices._yahoo_adjusted, prices._fmp_adjusted,
            prices._cleaned)
    pricecache.read_fresh, pricecache.write = lambda t, **k: old, lambda *a, **k: True
    prices._yahoo_adjusted, prices._cleaned = lambda t, rng, **k: new, lambda p: p
    prices._fmp_adjusted = lambda *a: spent.append(1)
    try:
        got = prices.fetch_daily_adjusted("X", "key")
    finally:
        (pricecache.read_fresh, pricecache.write, prices._yahoo_adjusted, prices._fmp_adjusted,
         prices._cleaned) = keep
    check(got["dates"][-1] == "2020-01-03" and not spent, "Yahoo asked, no FMP call")


def _store(**days):
    return {"holdings": {t: {} for t in days},
            "momentum": {t: {"v2": {"price_date": d}} for t, d in days.items()}}


def test_summary():
    print("D6 the run says which close it left on file")
    before = daily.close_dates(_store(A="2026-12-24", B="2026-12-24"))
    r = daily.run_summary(before, _store(A="2026-12-28", B="2026-12-28"), ["A", "B"])
    check(r["new_close"] and r["close_date"] == "2026-12-28" and r["on_close"] == 2 and not r["behind"],
          "new close", str(r))
    r = daily.run_summary(before, _store(A="2026-12-24", B="2026-12-24"), ["A", "B"])
    check(not r["new_close"] and r["on_close"] == 2, "nothing new", str(r))
    r = daily.run_summary(before, _store(A="2026-12-28", B="2026-12-24"), ["A", "B"])
    check(r["behind"] == ["B"] and r["on_close"] == 1, "one name behind is named", str(r))
    r = daily.run_summary(before, _store(A="2026-12-24", B="2026-12-24"), [])
    check(r["behind"] == ["A", "B"], "every fetch failed: nothing counts as updated", str(r))


def test_button_text():
    print("D7 the text under the button")
    node = shutil.which("node")
    if not node:
        print("  SKIP: node not installed")
        return
    with open(os.path.join(ROOT, "static", "js", "portfolio.js"), encoding="utf-8") as fh:
        fn = re.search(r"function dailyText\(r\)\{.*?\n\}", fh.read(), re.S).group(0)
    base = {"close_date": "2026-12-28", "new_close": True, "total": 25, "on_close": 25, "behind": []}
    cases = [base, dict(base, new_close=False, close_date="2026-12-24"),
             dict(base, on_close=24, behind=["TSM"]), dict(base, close_date=None), None]
    out = subprocess.run([node, "-e", fn + f"\nconsole.log(JSON.stringify({json.dumps(cases)}.map(dailyText)))"],
                         capture_output=True, text=True, encoding="utf-8")
    t = json.loads(out.stdout)
    check("ราคาปิดล่าสุด 28/12 · อัปเดต 25/25 ตัว" in t[0], "new close", t[0])
    check(t[1].startswith("ยังไม่มีราคาปิดใหม่ · ล่าสุด 24/12"), "nothing new", t[1])
    check("24/25" in t[2] and "TSM" in t[2], "names the one behind", t[2])
    check("ดึงราคาไม่ได้" in t[3] and t[4], "no price, no payload", str(t[3:]))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_run_daily_close PASSED")
