"""tools/fv_backtest.py sees only what was on file on the day, and its report is right on
returns whose answer is known."""
import contextlib
import copy
import io
import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                         # noqa: E402
from tests._harness import check, run_suite           # noqa: E402
from tools import fv_backtest as B                    # noqa: E402


def _row(y, val, filed, start=None):
    return {"start": start or f"{y}-01-01", "end": f"{y}-12-31", "val": val, "filed": filed, "form": "10-K"}


def _cf(tag, rows):
    return {"cik": 1, "facts": {"us-gaap": {tag: {"units": {"USD": rows}}}}}


def test_only_what_was_filed():
    cf = _cf("Revenues", [_row(2016, 10, "2017-02-01"), _row(2016, 99, "2018-02-01"), _row(2017, 20, "2018-02-01")])
    before = copy.deepcopy(cf)
    got = B.as_of(cf, "2017-06-30")["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
    check([e["val"] for e in got] == [10], "a later year and a later restatement are both unseen", str(got))
    check(cf == before, "the file itself is not changed")
    check("Revenues" not in B.as_of(cf, "2016-06-30")["facts"]["us-gaap"], "nothing filed yet: no concept at all")


def test_a_retired_revenue_tag():
    cf = _cf("SalesRevenueGoodsNet", [_row(2015, 7, "2016-02-01"), _row(2016, 8, "2017-02-01")])
    cf["facts"]["us-gaap"]["SalesRevenueNet"] = {"units": {"USD": [_row(2015, 7, "2016-02-01")]}}
    got = B.as_of(cf, "2017-06-30")["facts"]["us-gaap"]["SalesRevenueNet"]["units"]["USD"]
    check(sorted(e["val"] for e in got) == [7, 8], "goods-only sales stand in, each period once", str(got))
    cf["facts"]["us-gaap"]["Revenues"] = {"units": {"USD": [_row(2016, 50, "2017-02-01")]}}
    got = B.as_of(cf, "2017-06-30")["facts"]["us-gaap"]["SalesRevenueNet"]["units"]["USD"]
    check([e["val"] for e in got] == [7], "a current total wins: goods are then only part of it", str(got))


def test_large_enough():
    ok = B.large_enough(_cf("Revenues", [_row(y, 600e6, f"{y + 1}-02-01") for y in (2014, 2015)]))
    check(ok == [2015, 2016, 2017] or ok == [2015, 2016], "years with revenue on file and still current", str(ok))
    check(B.large_enough(_cf("Revenues", [_row(2015, 100e6, "2016-02-01")])) == [], "too small")
    bank = _cf("Revenues", [_row(2015, 9e9, "2016-02-01")])
    bank["facts"]["us-gaap"]["Deposits"] = {"units": {}}
    check(B.large_enough(bank) == [], "a bank is left out")


def test_the_price_of_the_day():
    june = {y: B.dt.datetime(y, 6, 1, 4, tzinfo=B.dt.timezone.utc).timestamp() for y in (2019, 2020, 2021)}
    split = B.dt.datetime(2020, 8, 31, 13, 30, tzinfo=B.dt.timezone.utc).timestamp()
    got = B.parse_chart({"timestamp": list(june.values()),
                         "events": {"splits": {"1": {"date": split, "numerator": 5, "denominator": 1}}},
                         "indicators": {"quote": [{"close": [20.0, 40.0, None]}], "adjclose": [{"adjclose": [19.0, 39.0, 5.0]}]}})
    check(got["june"] == {"2019": [100.0, 19.0], "2020": [200.0, 39.0]},
          "a later 5:1 split is taken back out of the price, not of the return", str(got))
    check(got["splits"] == [["2020-08-31", 5.0]], "the split is kept", str(got["splits"]))


def _panel(link, n=100, years=range(2013, 2024), seed=3):
    rnd, rows = random.Random(seed), []
    for y in years:
        for i in range(n):
            u, noise = rnd.random(), rnd.random()
            rows.append({"year": y, "cik": i, "fv": 100 * u, "price": 100.0, "ebit_ev": noise, "growth": noise, "moat": "none",
                         "amort": 0, "industry": "x", "ret3": link * u + (1 - abs(link)) * noise, "ret1": noise})
    return rows


def test_the_verdict():
    v = B.verdict(_panel(1.0))
    check(v["passed"] and v["worth_it"] and abs(v["mean_ic"] - 1) < 1e-9, "a perfect signal passes", str(v["mean_ic"]))
    v = B.verdict(_panel(-1.0))
    check(not v["passed"] and abs(v["mean_ic"] + 1) < 1e-9 and v["spread"] < 0, "a backwards one fails", str(v["mean_ic"]))
    v = B.verdict(_panel(0.3))
    check(v["passed"] and not v["worth_it"], "it works, but the plain ratio works better", str((v["mean_ic"], v["cheap_ic"])))
    fails = sum(B.verdict([dict(r, ret3=r["ret1"], ebit_ev=None) for r in _panel(1.0, seed=s)])["passed"] for s in range(20))
    check(fails <= 4, "noise passes about one time in twenty", str(fails))


def test_a_worthless_value_ranks_last():
    check(B.fv_signal({"fv": None, "price": 10}) == 0 == B.fv_signal({"fv": -5, "price": 10}), "no value is the bottom")
    check(B.ranks([5, 1, 1, 9]) == [2, .5, .5, 3], "ties share a rank", str(B.ranks([5, 1, 1, 9])))


def test_prices_go_on_and_stop_when_refused():
    first, B.first_tickers = B.first_tickers, lambda: {i: f"T{i}" for i in range(40)}
    asked = []

    def fetch(t, bad=("T1",)):
        asked.append(t)
        if t in bad:
            raise OSError("no")
        return {"june": {"2020": [1, 1]}, "splits": []}
    try:
        with tempfile.TemporaryDirectory() as d:
            got = B.prices([{"cik": i} for i in (0, 1, 2)], d, fetch, 0)
            check(got[1] is None and got[0] and got[2], "an unknown ticker is null once Yahoo answers the next", str(got))
            asked.clear()
            B.prices([{"cik": i} for i in (0, 1, 2, 3)], d, fetch, 0)
            check(asked == ["T3"], "a second run asks only for what is missing", str(asked))
            try:
                B.prices([{"cik": i} for i in range(40)], d, lambda t: fetch(t, [f"T{i}" for i in range(40)]), 0)
                check(False, "a refusal must stop the run")
            except SystemExit:
                check(True, "twenty refusals in a row stop it")
            asked.clear()
            B.prices([{"cik": i} for i in range(40)], d, fetch, 0)
            check(len(asked) == 36, "and none of them was written down as delisted", str(len(asked)))
    finally:
        B.first_tickers = first


def test_the_report_prints():
    rows = _panel(0.5) + [{"why": "revenue", "year": 2013}]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        B.score(rows, [{"cik": 1, "years": [2013]}], {1: None})
    check("RESULT: PASS" in out.getvalue() and "not scored: {'revenue': 1}" in out.getvalue(), "the report", out.getvalue()[:300])
    check(config.ERP < 0.2, "config is intact")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fv_backtest PASSED")
