"""Round 4, review P3 + P4 (+ the compound_onto minor): the book calendar is SPY's trading
days together with the 5-day holdings', not the 5-day holdings' alone.

P3: the trading days a 7-day asset (BTC-USD) is compounded onto were the dates of the
book's 5-day holdings. When those were recent listings, BTC's 2-year history was cut to
their span (130 or 30 days), so its vol, its pairs, the window reason and, for a 30-day
listing, the covariance mode (BTC fell to the crypto proxy vol) came from a history it
does not have. The crisis long series had the same cut.
P4: an all-crypto book had no 5-day holding, so nothing moved and it ran on 7-day
returns x sqrt(252) (vol ~17% low) with a "1 ปี" bootstrap of 252 calendar days.
SPY is always fetched over the same window (REFS), so its dates now join the calendar
(SPY's long series for the crisis). A stock-only book is unchanged.
Minor: when the series reaches back before the calendar, the first calendar day is left
out for it, since the day before it is unknown (an exchange holiday dropped that day's
crypto move from the first return)."""
import datetime as dt
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import risk_report
from tests._harness import check
from tests.test_risk_report import _store

START = dt.date(2024, 12, 2)                                    # a Monday
DAYS = [START + dt.timedelta(days=i) for i in range(740)]
WK = [d.isoformat() for d in DAYS if d.weekday() < 5]
ALL = [d.isoformat() for d in DAYS]


def _series(n_new=None, seed=3):
    rnd = random.Random(seed)
    R = {"BTC-USD": ([rnd.gauss(0, 0.03) for _ in ALL], ALL)}
    if n_new:
        R["NEW"] = ([rnd.gauss(0, 0.02) for _ in WK[-n_new:]], WK[-n_new:])
    for s in ("SPY", "QQQ", "GLD", "IBIT", "AAA", "BBB"):
        R[s] = ([rnd.gauss(0, 0.012) for _ in WK], WK)
    return R


def _rdata(R):
    return {t: {"returns": r, "dates": d, "n": len(r), "vol": None, "source": "yahoo",
                "as_of": WK[-1]} for t, (r, d) in R.items()}


def _desk(tickers, R, long=None):
    rd = _rdata(R)

    def prov(tks, *a, **k):
        return {t: rd[t] for t in tks if t in rd}, 0, {"cache": "miss"}
    long = R if long is None else long
    p, _ = risk_report.build(_store(tickers), "", 0, 250, 20.0, 1.0, False, fetch_returns=prov,
                             fetch_long=lambda t: {k: long[k] for k in t if k in long})
    assert p["status"] == "ok", p
    return p


def test_a_new_listing_no_longer_cuts_btc():
    for n_new in (130, 30):
        R = _series(n_new)
        moved = risk_report._on_trading_days(_rdata(R), ["BTC-USD", "NEW"])
        check(moved["BTC-USD"]["n"] == len(WK) and moved["BTC-USD"]["dates"] == WK,
              f"BTC + {n_new}-day listing: BTC keeps its whole history on SPY's days",
              f"{moved['BTC-USD']['n']} first {moved['BTC-USD']['dates'][:1]}")
        h = _desk(["BTC-USD", "NEW"], R)["stress"]["headline"]
        check([x["ticker"] for x in h["holdings"]] == ["NEW"],
              f"BTC + {n_new}-day listing: only NEW is named as cutting the window", str(h["holdings"]))
    p = _desk(["BTC-USD", "NEW"], _series(30))
    m = p["meta"]
    check(m["cov_mode"] == "mixed" and "BTC-USD" not in p["correlation"]["meta"]["proxy_tickers"],
          "30-day listing: BTC's vol is measured, not the crypto proxy", f"{m['cov_mode']} {m['cov_tag']}")


def test_an_all_crypto_book_runs_on_trading_days():
    R = _series()
    moved = risk_report._on_trading_days(_rdata(R), ["BTC-USD"])
    check(moved["BTC-USD"]["dates"] == WK, "all-crypto: BTC is put on SPY's trading days",
          str(moved["BTC-USD"]["n"]))
    g_all = math.prod(1 + x for x, d in zip(*R["BTC-USD"]) if d <= WK[-1])
    g_cal = math.prod(1 + x for x in moved["BTC-USD"]["returns"])
    check(abs(g_all / g_cal - 1) < 1e-9, "every move up to the last trading day is kept")
    p = _desk(["BTC-USD"], R)
    vol = p["snapshot"]["port_vol_pct"]
    expect = 3 * math.sqrt(252 * 7 / 5)                       # 56.3 on this holiday-free calendar
    check(abs(vol - expect) < 4, "all-crypto vol is the trading-day vol (~56%), not 7-day x sqrt(252) (~48%)",
          f"{vol} vs {expect:.1f}")
    check(p["stress"]["var_boot"]["n"] == len(WK), "the bootstrap reads trading days",
          str(p["stress"]["var_boot"]["n"]))


def test_without_spy_the_old_calendar_holds():
    R = _series(130)
    rd = {t: v for t, v in _rdata(R).items() if t != "SPY"}
    moved = risk_report._on_trading_days(rd, ["BTC-USD", "NEW"])
    # BTC reaches back before NEW's first day, so that first day is left out (the minor)
    check(moved["BTC-USD"]["dates"] == WK[-129:], "no SPY: the holdings' days are the calendar",
          f"{moved['BTC-USD']['n']} first {moved['BTC-USD']['dates'][:1]}")


def test_a_stock_only_book_is_unchanged():
    R = _series(130)
    rd = _rdata(R)
    check(risk_report._on_trading_days(rd, ["AAA", "BBB", "NEW"]) == rd, "stock-only rdata untouched")


def test_the_crisis_long_series_keeps_btc():
    R = _series(130)
    long = dict(R)
    long["NEW"] = (R["NEW"][0][-60:], R["NEW"][1][-60:])         # a short long-cache
    seen = {}

    def fetch_long(tks):
        out = {k: long[k] for k in tks if k in long}
        seen.update(out)
        return out
    rd = risk_report._on_trading_days(_rdata(R), ["BTC-USD", "NEW"])
    cov = riskeng.cov_matrix(riskeng.align_on_dates(rd, ["BTC-USD", "NEW"])[0], ["BTC-USD", "NEW"])
    (_c, _info), long_series, _days = risk_report._crisis(cov, ["BTC-USD", "NEW"],
                                                          {"BTC-USD": "crypto", "NEW": "equity"}, fetch_long)
    check(long_series["BTC-USD"][1] == WK, "the crisis long series keeps BTC on SPY's long calendar",
          f"{len(long_series['BTC-USD'][1])} first {long_series['BTC-USD'][1][:1]}")


def test_a_holiday_before_the_first_calendar_day_drops_no_move():
    # Sat 2025-01-18 .. Tue 01-21; Mon 01-20 is a market holiday, the calendar starts on Tue
    rets = [0.01, 0.02, 0.05, 0.03]
    dates = ["2025-01-18", "2025-01-19", "2025-01-20", "2025-01-21"]
    r, d = riskeng.compound_onto(rets, dates, ["2025-01-21", "2025-01-22"])
    check("2025-01-21" not in d, "the first calendar day is left out when its start is unknown", f"{d} {r}")
    # a series that starts inside the calendar keeps its first day as before
    r2, d2 = riskeng.compound_onto([0.01, 0.02], ["2025-01-21", "2025-01-22"], ["2025-01-21", "2025-01-22"])
    check(d2 == ["2025-01-21", "2025-01-22"], "a series starting on the calendar keeps every day", str(d2))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix4_r_book_calendar PASSED")
