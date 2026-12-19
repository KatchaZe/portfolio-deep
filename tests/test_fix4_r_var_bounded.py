"""Round 4, review W1: no VaR or CVaR of a long-only book shows a loss above 100%.

The parametric VaR scaled a normal sigma linearly (z * sigma * sqrt(T)) and the historical
VaR stretched the daily simple-return percentile by sqrt(252 * T). Any book with an annual
vol of 19.2% or more then showed a 5-year VaR99 above 100% (the recheck's NEW-130 book:
"Parametric VaR 99% (5 ปี) 118.8%", Suitability "-118.8%"; the full book: Parametric 111.3%,
Historical 104.5%). Both are now scaled in log space and converted back:
  parametric  X ~ N(-s^2/2, s^2), s = sigma_log * sqrt(T); VaR = 1 - exp(m - z s),
              CVaR95 = 1 - Phi(-z95 - s) / 0.05 (zero expected return, as the demeaned
              bootstrap; the derivation is in domain/risk/stress.var_cvar)
  historical  loss = 1 - exp(sqrt(252 T) * x) on the daily LOG-return percentile x; CVaR is
              the mean of that loss over the worst 5% of days
Cash is held in all three methods (the portfolio's loss is the invested share x the book's).
The bootstrap already compounds; a demeaned day below -100% now counts as -100%."""
import math
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import risk_report
from tests._harness import check
from tests.test_fix2_r_var_headline import _fx, _provider, _rets
from tests.test_risk_report import _store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOCKS = ("var", "var_param", "var_hist", "var_boot")


def _desk(tickers, rets, years, cash=None):
    s = _store(tickers)
    if cash:
        s["cash"] = {"usd": cash}
    p, _ = risk_report.build(s, "", 0, 250, 20.0, years, False, fetch_returns=_provider(rets),
                             fetch_long=lambda t: {}, fetch_fx=_fx)
    assert p["status"] == "ok", p
    return p


def _figures(p):
    st = p["stress"]
    out = {f"{b}.{k}": st[b].get(k) for b in BLOCKS for k in ("var95_pct", "var99_pct", "cvar95_pct")}
    out["suitability"] = -(p["suitability"]["binding_drawdown_pct"] or 0)
    out["thb.usd"], out["thb.thb"] = p["thb_view"].get("var95_usd_pct"), p["thb_view"].get("var95_thb_pct")
    return {k: v for k, v in out.items() if v is not None}


def test_parametric_never_exceeds_100_at_any_vol_or_horizon():
    worst = max(v for vol in (0.1, 0.2, 0.3, 0.6, 1.0, 2.0) for h in (1, 3, 5, 10)
                for v in riskeng.var_cvar(vol, h).values() if isinstance(v, float))
    check(worst <= 100, "parametric VaR/CVaR at most 100% up to 200% vol and 10 years", str(worst))
    v = riskeng.var_cvar(0.228, 5.0)
    check(v["var99_pct"] < 80 and v["method"] == "parametric-lognormal",
          "NEW-130's vol at 5 years: VaR99 well under 100%", str(v))


def test_parametric_matches_the_log_normal_model():
    """VaR from the closed form; CVaR checked by integrating the log-normal tail numerically."""
    sigma, T = 0.30, 3.0
    s = riskeng.log_sigma(sigma) * math.sqrt(T)
    m = -s * s / 2
    v = riskeng.var_cvar(sigma, T)
    z95, z99 = riskeng.stress.Z95, riskeng.stress.Z99
    check(abs(v["var95_pct"] - round((1 - math.exp(m - z95 * s)) * 100, 1)) < 1e-9, "VaR95 closed form", str(v))
    check(abs(v["var99_pct"] - round((1 - math.exp(m - z99 * s)) * 100, 1)) < 1e-9, "VaR99 closed form", str(v))
    # E[1 - e^X | X <= m - z95 s] by the midpoint rule over the 5% tail of N(m, s^2)
    a, lo, n = m - z95 * s, m - 12 * s, 200000
    h = (a - lo) / n
    num = den = 0.0
    for i in range(n):
        x = lo + (i + 0.5) * h
        pdf = math.exp(-((x - m) / s) ** 2 / 2) / (s * math.sqrt(2 * math.pi))
        num += (1 - math.exp(x)) * pdf * h
        den += pdf * h
    check(abs(den - 0.05) < 1e-4, "the tail holds 5% of the mass", str(den))
    check(abs(v["cvar95_pct"] - num / den * 100) < 0.06, "CVaR95 = mean loss in the 5% tail",
          f"{v['cvar95_pct']} vs {num / den * 100:.3f}")
    # E[e^X] = 1: the drift keeps a zero expected return
    check(abs(math.exp(m + s * s / 2) - 1) < 1e-12, "zero expected return")


def test_small_horizons_keep_the_old_linear_figures():
    v = riskeng.var_cvar(0.20, 1 / 252)
    s = 0.20 * math.sqrt(1 / 252)
    check(abs(v["var95_pct"] - 1.645 * s * 100) <= 0.05 and abs(v["cvar95_pct"] - 2.063 * s * 100) <= 0.05,
          "a 1-day VaR is the linear z * sigma * sqrt(T) to 0.05pp", str(v))
    check(abs(riskeng.log_sigma(0.6) / 0.6 - 1) < 5e-4, "log sigma within 0.05% of the simple sigma")


def test_historical_and_bootstrap_stay_bounded_on_a_violent_book():
    rnd = random.Random(5)
    rets = [rnd.gauss(0.001, 0.05) for _ in range(600)]
    hv = riskeng.historical_var(rets, 5.0)
    check(max(hv["var95_pct"], hv["var99_pct"], hv["cvar95_pct"]) < 100,
          "historical at 5 years, 80% vol: under 100%", str(hv))
    check(hv["cvar95_pct"] >= hv["var95_pct"], "historical CVaR >= VaR", str(hv))
    crash = [0.03] * 300 + [-0.995] + [0.03] * 300          # demeaned, the crash day is below -100%
    bv = riskeng.bootstrap_var(crash, 5.0, sims=400)
    check(bv["var99_pct"] <= 100 and bv["cvar95_pct"] <= 100, "bootstrap with a -99.5% day: at most 100%", str(bv))
    hc = riskeng.historical_var(crash, 1.0)
    check(hc["var99_pct"] <= 100, "historical with a -99.5% day: at most 100%", str(hc))


def test_the_recheck_books_never_show_more_than_100():
    for name, tks, rets in (("NEW-130", ["AAA", "BBB", "CCC", "NEW"], _rets(130)),
                            ("full", ["AAA", "BBB", "CCC"], _rets())):
        for h in (1.0, 3.0, 5.0):
            f = _figures(_desk(tks, rets, h))
            over = {k: v for k, v in f.items() if v >= 100}
            check(not over, f"{name} {h:.0f}y: every VaR/CVaR, Suitability and THB figure < 100%", str(over))
    p = _desk(["AAA", "BBB", "CCC", "NEW"], _rets(130), 5.0)
    st = p["stress"]
    check(st["headline"]["method"] == "parametric", "NEW-130 still leads with the parametric VaR", str(st["headline"]))
    check(p["suitability"]["binding_drawdown_pct"] == -st["var"]["var99_pct"],
          "Suitability binds on the new VaR99 of the headline", str(p["suitability"]))


def test_held_cash_scales_every_method():
    p0 = _desk(["AAA", "BBB", "CCC"], _rets(), 5.0)
    p1 = _desk(["AAA", "BBB", "CCC"], _rets(), 5.0, cash=p0["snapshot"]["total_value"])
    for b in ("var_param", "var_hist", "var_boot"):
        for k in ("var95_pct", "var99_pct", "cvar95_pct"):
            a, c = p0["stress"][b][k], p1["stress"][b][k]
            check(abs(c - a / 2) <= 0.1, f"half cash halves {b}.{k} at 5 years", f"{a} -> {c}")


def test_the_screen_names_the_log_normal_model():
    src = open(os.path.join(ROOT, "static", "js", "risk.js"), encoding="utf-8").read()
    check("สมมุติ normal จาก vol" not in src, "no 'normal' parametric left on the screen")
    check(src.count("สมมุติ log-normal จาก vol") == 5, "every parametric note says log-normal")
    # round 5: the Historical note says the mean scales with the days and the spread with √
    check("และความผันผวนคูณ" in src and "ขยายความผันผวนของ log return" in src,
          "both historical notes say how the log return is stretched")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix4_r_var_bounded PASSED")
