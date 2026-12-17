"""R4 (review C3): a holding with a short history (a new listing) no longer cuts every
statistic to its window. The long names keep their full-history vols and correlations;
only the pairs touching the short name use its window, and the matrix stays PSD."""
import datetime as dt
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import risk_report
from tests.test_risk_report import _store

N_LONG, N_IPO = 500, 80
DATES = [(dt.date(2024, 1, 1) + dt.timedelta(days=i)).isoformat() for i in range(N_LONG)]


def _returns():
    rnd = random.Random(7)
    calm = [rnd.gauss(0, 0.01) for _ in range(N_LONG - N_IPO)]
    wild = [rnd.gauss(0, 0.03) for _ in range(N_IPO)]       # the IPO's window is turbulent
    mkt = calm + wild
    out = {"SPY": mkt}
    for k, t in enumerate(("AAA", "BBB", "CCC")):
        out[t] = [0.8 * m + rnd.gauss(0, 0.01 + 0.004 * k) for m in mkt]
    out["NEW"] = [1.2 * m + rnd.gauss(0, 0.02) for m in mkt[-N_IPO:]]
    for sym in ("QQQ", "GLD", "IBIT"):
        out[sym] = [rnd.gauss(0, 0.01) for _ in range(N_LONG)]
    return out


RETS = _returns()


def _provider(tickers, *a, **k):
    data = {}
    for t in tickers:
        r = RETS[t]
        data[t] = {"returns": r, "dates": DATES[-len(r):], "vol": None, "source": "stooq",
                   "as_of": DATES[-1], "n": len(r)}
    return data, 0, {"cache": "miss", "key": "test", "quota_degraded": False}


def _corr(tickers):
    payload, _ = risk_report.build(_store(tickers), "", 0, 250, 20.0, 1.0, False,
                                   fetch_returns=_provider, fetch_long=lambda t: {})
    co = payload["correlation"]
    order, m = co["order"], co["matrix"]
    return {(a, b): m[order.index(a)][order.index(b)] for a in order for b in order}, co


def test_a_new_listing_does_not_move_the_long_pairs():
    without, _ = _corr(["AAA", "BBB", "CCC"])
    with_ipo, co = _corr(["AAA", "BBB", "CCC", "NEW"])
    full = riskeng.pair_corr(RETS["AAA"], RETS["BBB"])
    assert abs(with_ipo[("AAA", "BBB")] - round(full, 3)) < 1e-3, (with_ipo[("AAA", "BBB")], full)
    assert abs(with_ipo[("AAA", "BBB")] - without[("AAA", "BBB")]) < 1e-3
    assert co["meta"]["cov_mode"] == "realized" and "pairwise" in co["meta"]["tag"], co["meta"]


def test_pairwise_matrix_is_psd_and_keeps_own_history_vols():
    tk = ["AAA", "BBB", "CCC", "NEW"]
    series = {t: (RETS[t], DATES[-len(RETS[t]):]) for t in tk}
    cov, _ = riskeng.pairwise_cov(series, tk)
    assert abs(cov[0][0] - riskeng.annualized_vol(RETS["AAA"]) ** 2) < 1e-12
    assert riskeng.covariance._cholesky_ok(cov)
    lw = riskeng.shrink_to_constant_corr(cov, 0.3)
    assert riskeng.covariance._cholesky_ok(lw) and lw[0][0] == cov[0][0]


def test_inconsistent_pairs_are_repaired_to_psd():
    # measured on different windows: A-B 0, B-C +1, A-C -1, which no matrix can hold
    x = [1, -1, 2, -2, 1, -1, 2, -2, 1]
    d = [f"2026-01-{i + 1:02d}" for i in range(9)]
    series = {"A": (x, d), "B": (x[:4] + [-v for v in x[4:8]], d[:8]),
              "C": ([-v for v in x[4:]], d[4:])}
    cov, repaired = riskeng.pairwise_cov(series, ["A", "B", "C"])
    assert repaired is True and riskeng.covariance._cholesky_ok(cov)


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix_r4_short_history PASSED")
