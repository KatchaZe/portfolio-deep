"""Round 2, review C1 + C2: which VaR is the headline.

The block bootstrap leads only when every holding has its own history (cov_mode
"realized") and the window they all share is at least a year of trading days (252).
Otherwise the parametric VaR leads, and the payload names why: the holding(s) without
history, or the holding(s) that cut the shared window, with their day count. A holding
with no history is never counted as cash: neither the bootstrap, the historical VaR nor
the THB view's VaR is shown then."""
import datetime as dt
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import risk_report
from tests.test_risk_report import _store

N = 500
DATES = [(dt.date(2023, 1, 2) + dt.timedelta(days=i)).isoformat() for i in range(N)]


def _rets(n_new=None, seed=7):
    rnd = random.Random(seed)
    mkt = [rnd.gauss(0, 0.012) for _ in range(N)]
    out = {"SPY": mkt}
    for k, t in enumerate(("AAA", "BBB", "CCC")):
        out[t] = [0.8 * m + rnd.gauss(0, 0.01 + 0.004 * k) for m in mkt]
    if n_new:
        out["NEW"] = [1.2 * m + rnd.gauss(0, 0.02) for m in mkt[-n_new:]]
    for sym in ("QQQ", "GLD", "IBIT"):
        out[sym] = [rnd.gauss(0, 0.01) for _ in range(N)]
    return out


def _provider(rets):
    def fetch(tickers, *a, **k):
        data = {}
        for t in tickers:
            r = rets.get(t) or []
            data[t] = {"returns": r, "dates": DATES[-len(r):] if r else [], "vol": None,
                       "source": "stooq", "as_of": DATES[-1], "n": len(r)}
        return data, 0, {"cache": "miss", "key": "t", "quota_degraded": False}
    return fetch


def _fx():
    return [{"d": d, "v": 35.0 + 0.01 * i} for i, d in enumerate(DATES)]


def _stress(tickers, rets):
    p, _ = risk_report.build(_store(tickers), "", 0, 250, 20.0, 1.0, False,
                             fetch_returns=_provider(rets), fetch_long=lambda t: {}, fetch_fx=_fx)
    assert p["status"] == "ok", p
    return p


def test_a_holding_without_history_is_never_cash():
    p = _stress(["AAA", "BBB", "CCC", "NOHIST"], _rets())
    st = p["stress"]
    h = st["headline"]
    assert h["method"] == "parametric" and h["reason"] == "no_history", h
    assert h["holdings"] == [{"ticker": "NOHIST", "days": 0}], h
    assert st["var"] == st["var_param"], st["var"]
    # round 5 (X3): the comparisons read the holdings with history, scaled up, never NOHIST as cash
    assert st["var_boot"]["var95_pct"] is not None and st["var_hist"]["var95_pct"] is not None, st
    assert h["comparison_scope"]["left_out"] == [{"ticker": "NOHIST", "days": 0}], h
    # the THB view measures the holdings with history and names NOHIST (round 4, review W3)
    thb = p["thb_view"]
    assert thb["left_out"] == [{"ticker": "NOHIST", "days": 0}] and "NOHIST" not in thb["covered"], thb


def test_full_history_keeps_the_bootstrap_headline():
    st = _stress(["AAA", "BBB", "CCC"], _rets())["stress"]
    assert st["headline"]["method"] == "bootstrap" and st["headline"]["window_days"] == N - 0, st
    assert st["var"]["method"].startswith("block bootstrap"), st["var"]


def test_a_new_listing_under_a_year_makes_parametric_the_headline():
    st = _stress(["AAA", "BBB", "CCC", "NEW"], _rets(130))["stress"]
    h = st["headline"]
    assert h["method"] == "parametric" and h["reason"] == "short_window", h
    assert h["holdings"] == [{"ticker": "NEW", "days": 130}] and h["window_days"] == 130, h
    assert st["var"] == st["var_param"], st["var"]
    assert st["var_boot"]["n"] == 130, st["var_boot"]          # still shown, as a comparison


def test_the_year_boundary():
    st251 = _stress(["AAA", "BBB", "CCC", "NEW"], _rets(251))["stress"]
    st252 = _stress(["AAA", "BBB", "CCC", "NEW"], _rets(252))["stress"]
    assert st251["headline"]["method"] == "parametric", st251["headline"]
    assert st252["headline"]["method"] == "bootstrap", st252["headline"]


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix2_r_var_headline PASSED")
