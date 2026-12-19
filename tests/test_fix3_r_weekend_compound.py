"""Round 3, review N3: a 7-day asset's weekend moves are compounded, not dropped.

BTC-USD and ETH-USD trade every day; stocks trade on weekdays. Putting the 7-day series on
the book's trading days used to keep only those days, so a Monday return covered Sunday ->
Monday and the Saturday/Sunday moves vanished: ~2/7 of the variance (the recheck's case:
BTC vol 45.8% for a true 57.3%). The weekend (and exchange-holiday) returns now compound
into the next trading day, so the vol, the covariance, the bootstrap and the historical
VaR see the whole move. A stock-only book is untouched."""
import datetime as dt
import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import risk_report
import tests.test_fix2_r_seven_day as S
from tests.test_risk_report import _store


def test_the_weekend_lands_in_monday():
    # Fri 2025-06-06, Sat, Sun, Mon 2025-06-09; the calendar trades Fri and Mon
    r, d = riskeng.compound_onto([0.01, 0.02, -0.01, 0.03],
                                 ["2025-06-06", "2025-06-07", "2025-06-08", "2025-06-09"],
                                 ["2025-06-05", "2025-06-06", "2025-06-09"])
    assert d == ["2025-06-06", "2025-06-09"], d
    assert abs(r[0] - 0.01) < 1e-15, r
    assert abs(r[1] - (1.02 * 0.99 * 1.03 - 1)) < 1e-15, r


def test_compounding_keeps_the_whole_move_and_drops_only_the_untraded_tail():
    btc_r, btc_d = S.SERIES["BTC-USD"]
    r, d = riskeng.compound_onto(btc_r, btc_d, S.WK)
    assert d == S.WK, (d[:3], len(d), len(S.WK))
    # every move up to the last trading day is kept: the growth over the span is the same
    span = [x for x, y in zip(btc_r, btc_d) if y <= S.WK[-1]]
    g_all, g_cal = math.prod(1 + x for x in span), math.prod(1 + x for x in r)
    assert abs(g_all / g_cal - 1) < 1e-9, (g_all, g_cal)


def test_a_level_series_and_a_mismatched_series_come_back_unchanged():
    r, d = riskeng.compound_onto([0.1, 0.2], ["2025-06-07"], ["2025-06-09"])
    assert (r, d) == ([0.1, 0.2], ["2025-06-07"]), (r, d)


def test_btc_vol_sees_the_weekend():
    """20 draws of the recheck's case (iid 3%/day on 7 days, stocks on 5). Dropping the
    weekend measured ~47.7%; compounding gives sigma*sqrt(252*7/5) = 56.3% on this synthetic
    calendar (260 weekdays a year, no holidays; on a real calendar the holidays compound
    too and 252 trading days carry the full year: 57.3%)."""
    vols, stock = [], []
    for seed in range(1, 21):
        rnd = random.Random(seed)
        start = dt.date(2025, 1, 6)
        days = [start + dt.timedelta(days=i) for i in range(560)]
        wk = [x.isoformat() for x in days if x.weekday() < 5]
        al = [x.isoformat() for x in days]
        R = {"AAA": ([rnd.gauss(0, 0.012) for _ in wk], wk),
             "BBB": ([rnd.gauss(0, 0.015) for _ in wk], wk),
             "BTC-USD": ([rnd.gauss(0, 0.03) for _ in al], al)}
        rd = {t: {"returns": r, "dates": d, "n": len(r)} for t, (r, d) in R.items()}
        tk = ["AAA", "BBB", "BTC-USD"]
        cov, mode, *_ = risk_report._covariance(rd, tk, risk_report._book(_store(tk)))
        assert mode == "realized", mode
        vols.append(math.sqrt(cov[2][2]) * 100)
        stock.append(math.sqrt(cov[0][0]) * 100)
    expect = 3 * math.sqrt(252 * 7 / 5)
    assert abs(statistics.mean(vols) - expect) < 1.5, (statistics.mean(vols), expect)
    assert abs(statistics.mean(stock) - 1.2 * math.sqrt(252)) < 0.5, statistics.mean(stock)


def test_the_pairwise_path_compounds_too():
    tk = ["AAA", "BBB", "BTC-USD", "NEW"]
    _cov, mode, tag, _px, _n, raw, _sh = risk_report._covariance(S._rdata(tk), tk, None)
    assert mode == "realized" and "pairwise" in tag and "BTC-USD" not in tag, tag
    btc = riskeng.compound_onto(*S.SERIES["BTC-USD"], S.WK)[0]
    i = tk.index("BTC-USD")
    assert abs(raw[i][i] - riskeng.annualized_vol(btc) ** 2) < 1e-12, raw[i][i]


def test_bootstrap_and_historical_var_read_the_compounded_days():
    tk = ["AAA", "BBB", "BTC-USD"]
    p, _ = risk_report.build(_store(tk), "", 0, 250, 20.0, 1.0, False,
                             fetch_returns=S._provider, fetch_long=lambda t: {})
    st = p["stress"]
    assert st["headline"]["method"] == "bootstrap" and st["headline"]["window_days"] == len(S.WK)
    rd = {t: {"returns": r, "dates": d} for t, (r, d) in S.SERIES.items() if t in tk}
    rd["BTC-USD"] = dict(zip(("returns", "dates"),
                             riskeng.compound_onto(*S.SERIES["BTC-USD"], S.WK)))
    w = riskeng.capital_weights(risk_report._book(_store(tk)).positions)
    prets, _d = riskeng.portfolio_returns_dated(rd, tk, w)
    assert st["var_hist"] == riskeng.historical_var(prets, 1.0), (st["var_hist"],)
    assert st["var_boot"]["var95_pct"] == riskeng.bootstrap_var(prets, 1.0)["var95_pct"], st["var_boot"]


def test_the_whatif_before_var_is_the_desks_own_on_compounded_days():
    """A tiny buy of a holding: 'before' is the desk's own bootstrap VaR, on the same
    compounded days the desk measures, not the weekend-dropped ones."""
    tk = ["AAA", "BBB", "BTC-USD"]
    s = _store(tk)
    s["cash"] = {"usd": 1000}
    desk, _ = risk_report.build(s, "", 0, 250, 20.0, 1.0, False,
                                fetch_returns=S._provider, fetch_long=lambda t: {})
    w = risk_report.whatif(s, [{"ticker": "AAA", "amount": 1.0}],
                           fetch_returns=S._provider, fetch_long=lambda t: {})
    assert w["var_basis"]["method"] == "bootstrap", w["var_basis"]
    assert w["before"]["var95_pct"] == desk["stress"]["var"]["var95_pct"], (w["before"], desk["stress"]["var"])
    dropped = {t: {"returns": [x for x, y in zip(*S.SERIES[t]) if y in set(S.WK)],
                   "dates": S.WK} for t in tk}
    tkb, wb, cb = risk_report._book_weights(s)
    old = risk_report._bootstrap_var(dropped, tkb, wb, 1.0, invested=1 - cb)["var95_pct"]
    assert old != w["before"]["var95_pct"], old


def test_a_stock_only_book_is_untouched():
    tk = ["AAA", "BBB", "NEW"]
    rd = S._rdata(tk + ["SPY"])
    assert risk_report._on_trading_days(rd, tk) == rd
    # an all-7-day book goes onto SPY's trading days since round 4 (review P4); without
    # SPY there is no 5-day calendar and it keeps its own
    rd2 = S._rdata(["BTC-USD"])
    assert risk_report._on_trading_days(rd2, ["BTC-USD"]) == rd2


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix3_r_weekend_compound PASSED")
