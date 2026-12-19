"""R6 (review B10): the headline VaR is the block bootstrap of real days, compounded over
the horizon; the parametric-normal VaR stays beside it as the comparison, and is the
headline only while the history is too short to bootstrap."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import risk_report
from tests.test_alloc_corr import _provider, _store

SPEC = {"AA": dict(sector="Technology", beta=1.2), "BB": dict(sector="Healthcare", beta=0.8)}
# round 2 (C2): the bootstrap leads only on >= 252 shared days; the provider's default is 250
_R = __import__("random").Random(11)
YEAR = {t: [_R.gauss(0.0004, 0.015) for _ in range(300)] for t in SPEC}


def _build(series=None, cash=None):
    s = _store(SPEC)
    if cash is not None:
        s["cash"] = {"usd": cash}
    p, _ = risk_report.build(s, "", 0, 250, 20.0, 1.0, False, fetch_returns=_provider(series or YEAR),
                             fetch_long=lambda t: {})
    assert p["status"] == "ok"
    return p


def test_headline_is_the_bootstrap_and_parametric_is_kept():
    p = _build()
    st = p["stress"]
    assert st["var"]["method"].startswith("block bootstrap"), st["var"]
    assert st["var_param"]["method"] == "parametric-lognormal", st
    # log-normal since round 4 (review W1): 1 - exp(-s^2/2 - z95 s), s = sigma (1y)
    s = p["snapshot"]["port_vol_pct"] / 100
    assert abs(st["var_param"]["var95_pct"] - (1 - math.exp(-s * s / 2 - 1.645 * s)) * 100) < 0.15, st
    assert p["suitability"]["binding_drawdown_pct"] <= -st["var"]["var99_pct"], p["suitability"]


def test_held_cash_scales_the_bootstrap_loss():
    p0 = _build()
    p1 = _build(cash=p0["snapshot"]["total_value"])           # half the book in cash
    v0, v1 = p0["stress"]["var"], p1["stress"]["var"]
    for k in ("var95_pct", "var99_pct", "cvar95_pct"):
        assert abs(v1[k] - v0[k] / 2) <= 0.1, (k, v0[k], v1[k])


def test_short_history_falls_back_to_parametric():
    import random
    rnd = random.Random(3)
    short = {t: [rnd.gauss(0, 0.01) for _ in range(90)] for t in ("AA", "BB")}
    st = _build(short)["stress"]
    assert st["var"]["method"] == "parametric-lognormal" and st["var"] == st["var_param"], st["var"]


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix_r6_bootstrap_headline PASSED")
