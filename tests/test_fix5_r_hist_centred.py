"""Round 5, review Q1 / X1: the historical VaR/CVaR is centred like the parametric and the
bootstrap (a zero expected simple return).

Round 4 scaled the raw daily log percentile by sqrt(252 x years): the -s^2/2 log drift of a
zero-mean day entered as sqrt(N) instead of N, and the window's own drift was kept, so on
the same data the Historical row read 3-5 points below Parametric and Bootstrap at 3-5 years
and the Ref's "Historical much higher than Parametric = fat tails" was cancelled by a bias.
Now the daily simple returns are demeaned, taken to logs y = ln(1 + r - mean), and each day
is stretched as X = N mean(y) + sqrt(N) (y - mean(y)); loss = 1 - exp(X)."""
import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.risk import stress as S
from tests._harness import check


def _normal_days(seed, n=750, vol=0.228):
    rnd = random.Random(seed)
    sd = vol / math.sqrt(252)
    rs = [rnd.gauss(0, sd) for _ in range(n)]
    m = statistics.mean(rs)
    return [r - m for r in rs]


def _t_days(seed, df=4, n=750, vol=0.228):
    rnd = random.Random(seed)
    raw = []
    for _ in range(n):
        z = rnd.gauss(0, 1)
        c = sum(rnd.gauss(0, 1) ** 2 for _ in range(df))
        raw.append(z / math.sqrt(c / df))
    k = vol / math.sqrt(252) / statistics.stdev(raw)
    rs = [r * k for r in raw]
    m = statistics.mean(rs)
    return [r - m for r in rs]


def test_on_iid_normal_days_historical_lands_beside_parametric_and_bootstrap():
    for seed in (1, 2, 3):
        rs = _normal_days(seed)
        vol = statistics.stdev(rs) * math.sqrt(252)
        for h in (1, 3, 5):
            p, hv = S.var_cvar(vol, h), S.historical_var(rs, h)
            b = S.bootstrap_var(rs, h, sims=2000)
            for k in ("var95_pct", "var99_pct"):
                check(abs(hv[k] - p[k]) <= 2.5, f"seed {seed} {h}y {k}: historical beside parametric",
                      f"hist {hv[k]} param {p[k]} boot {b[k]}")
            # round 4 read 3.1-5.2 below parametric at 3-5 years on these seeds
            check(hv["var95_pct"] - p["var95_pct"] > -2.0 or h == 1,
                  f"seed {seed} {h}y: no systematic gap below parametric",
                  f"hist {hv['var95_pct']} param {p['var95_pct']}")


def test_the_mean_of_the_stretched_horizon_growth_is_about_one():
    rs = _normal_days(4)
    xs = S.stretch_to_horizon(S.centred_log_returns(rs), 1260)
    m = sum(math.exp(x) for x in xs) / len(xs)
    check(abs(m - 1) < 0.12, "E[e^X] about 1 at 5 years (zero expected return)", f"{m:.3f}")
    med = sorted(xs)[len(xs) // 2]
    s = statistics.pstdev(xs)
    check(abs(med + s * s / 2) < 0.08, "the horizon median is -s^2/2, as in the parametric", f"{med:.3f} vs {-s*s/2:.3f}")


def test_the_window_drift_is_taken_out():
    rs = _normal_days(5)
    up = [r + 0.0012 for r in rs]          # a bull window: +35% a year of drift
    a, b = S.historical_var(rs, 3.0), S.historical_var(up, 3.0)
    check(abs(a["var95_pct"] - b["var95_pct"]) <= 0.3, "the window's own drift does not move the VaR",
          f"{a['var95_pct']} vs {b['var95_pct']}")


def test_on_fat_tailed_days_historical_var99_reads_above_parametric():
    for seed in (1, 2, 3):
        rs = _t_days(seed)
        vol = statistics.stdev(rs) * math.sqrt(252)
        for h in (1, 3, 5):
            p, hv = S.var_cvar(vol, h), S.historical_var(rs, h)
            check(hv["var99_pct"] > p["var99_pct"], f"t4 seed {seed} {h}y: fat tail shows in VaR 99%",
                  f"hist {hv['var99_pct']} param {p['var99_pct']}")


def test_cvar_uses_the_same_transform_and_stays_bounded():
    rs = _normal_days(6)
    for h in (1, 5):
        hv = S.historical_var(rs, h)
        check(hv["var95_pct"] <= hv["cvar95_pct"] < 100, f"{h}y: VaR95 <= CVaR95 < 100", str(hv))
        xs = sorted(S.stretch_to_horizon(S.centred_log_returns(rs), S.horizon_days(h)))
        tail = xs[:int(0.05 * len(xs))]
        want = round(sum(1 - math.exp(x) for x in tail) / len(tail) * 100, 1)
        check(hv["cvar95_pct"] == want, f"{h}y: CVaR = mean loss over the worst 5% of stretched days",
              f"{hv['cvar95_pct']} vs {want}")
    crash = [0.0] * 99 + [-1.5]
    check(S.historical_var(crash, 5.0)["var99_pct"] <= 100.0, "a day below -100% is still at most 100%")


def test_held_cash_still_scales_the_loss():
    rs = _normal_days(7)
    a, b = S.historical_var(rs, 5.0), S.historical_var(rs, 5.0, invested=0.5)
    for k in ("var95_pct", "var99_pct", "cvar95_pct"):
        check(abs(b[k] - a[k] / 2) <= 0.1, f"half invested halves {k}", f"{a[k]} -> {b[k]}")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix5_r_hist_centred PASSED")
