"""tools/fv_model_tests.py: the candidates are the written formulas, the setting comes from the
fit years alone, and the verdict is right on data whose answer is known."""
import contextlib
import io
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._harness import check, run_suite           # noqa: E402
from tools import fv_model_tests as M                 # noqa: E402

KW = dict(revenue=1000.0, margin_now=.30, margin_target=.25, g_high=.20, growth_path=[.20], g_stable=.04,
          sales_to_capital=2.0, tax_now=.2, tax_marginal=.25, wacc=.10, wacc_stable=.09, roic_stable=.09,
          cash=0, debt=0, shares=100, margin_years=5, high_years=5, total_years=10, release_capital=True)


def _r(**k):
    return dict({"cik": 1, "year": 2015, "kw": dict(KW), "hist": [.2, .1, .3, .2, .2], "adj": .01,
                 "roic": [.15, .2, .2, .2, .1], "ind": .10}, **k)


def test_steady_is_the_written_formula():
    kw = M.steady(_r(), .5, .20, 0)                    # median ROIC 20% - 10% = half of 20%
    own = .5 * .30 + .5 * .21
    check(abs(kw["margin_now"] - own) < 1e-12, "half today's margin, half the 5-year median", str(kw["margin_now"]))
    check(abs(kw["margin_target"] - (.10 + .5 * (own - .10))) < 1e-12, "halfway to the industry at k = 0.5")
    check((kw["high_years"], kw["total_years"], kw["roic_stable"]) == (5, 10, .09), "k = 0.5 is today's narrow moat")
    wide, none = M.steady(_r(), 1, .05, 0), M.steady(_r(roic=[.02] * 5), 1, .05, 0)
    check((wide["high_years"], wide["total_years"]) == (7, 12) and abs(wide["roic_stable"] - .108) < 1e-12
          and wide["margin_target"] == .30, "k = 1 is the wide moat")
    check((none["high_years"], none["total_years"]) == (3, 8) and none["margin_target"] == .10, "k = 0 is no moat")
    check(M.steady(_r(roic=[.5] * 3), 1, .05, 0)["high_years"] == 5, "too little history reads as the middle")
    check(M.steady(_r(ind=None), 1, .2, 0)["margin_target"] == .30, "no industry margin: the firm's own")


def test_faded_is_the_written_formula():
    g = M.faded(KW, .05, .8, .5)
    check(len(g) == 9 and abs(g[0] - (.05 + .8 * .15)) < 1e-12 and abs(g[2] - (.05 + .8 * .15 * .25)) < 1e-12,
          "the gap to 5% starts at 80% and halves each year", str(g[:3]))
    check(abs(M.faded(KW, .05, 1, 1)[0] - .20) < 1e-12, "no shrink, no fade: the firm's own rate")


def _world(true_mid, n=300, noise=.01, seed=5):
    """Companies whose later margin is their 5-year median (true_mid) or today's margin."""
    rnd, rows, actual = random.Random(seed), [], {}
    for c in range(n):
        for y in (2015, 2019):
            mid, now = rnd.uniform(.1, .4), 0
            now = mid + rnd.uniform(-.1, .1)
            rows.append(_r(cik=c, year=y, hist=[mid] * 5, adj=0, roic=[.9] * 5,
                           kw=dict(KW, margin_now=now, margin_target=now)))
            for h in M.AHEAD:
                actual[c, y + h] = [100.0, 100.0 * ((mid if true_mid else now) + rnd.gauss(0, noise))]
    return rows, actual


def _judge(rows, actual):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        return M.judge("t", [r for r in rows if r["year"] in M.FIT], [r for r in rows if r["year"] in M.HOLD],
                       lambda r: r["kw"], M.MARGIN_GRID, M.margin_errors,
                       lambda p: (lambda r: M.steady(r, *p)), actual)


def test_the_judge_finds_what_is_true():
    best, ok = _judge(*_world(True))
    check(best[0] == 0 and ok, "later margins are the median: weight 0, and it passes", str(best))
    best, ok = _judge(*_world(False))
    check(best[0] == 1 and not ok, "today's margin is already right: nothing gained, no pass", str((best, ok)))


def test_the_setting_never_sees_the_judged_years():
    rows, actual = _world(True)
    best = _judge(rows, actual)[0]
    for (c, y) in list(actual):
        if y in (2022, 2024):                          # what followed 2019, the judged year
            actual[c, y] = [100.0, -500.0]
    check(_judge(rows, actual)[0] == best, "ruining the judged years leaves the setting as it was")


def test_growth_error():
    rows = [_r()]
    err = M.growth_errors(rows, lambda r: [.1] * 9, {(1, 2018): [1000 * 1.1 ** 3, 0], (1, 2020): [2000.0, 0]})
    check(err[1, 2015, 3] < 1e-12 and abs(err[1, 2015, 5] - abs(math.log(1.1 ** 5 / 2))) < 1e-12, "ln of forecast over fact", str(err))


def _filing(**two):
    unit = {"sh": "shares"}
    tags = {"ni": "NetIncomeLoss", "at": "Assets", "cfo": "NetCashProvidedByUsedInOperatingActivities", "rev": "Revenues",
            "gp": "GrossProfit", "ca": "AssetsCurrent", "cl": "LiabilitiesCurrent", "ltd": "LongTermDebtNoncurrent",
            "sh": "WeightedAverageNumberOfDilutedSharesOutstanding"}
    g = {}
    for k, (new, old) in two.items():
        rows = [{"end": f"{y}-12-31", "val": v, "filed": "2020-02-01", "form": "10-K",
                 **({} if k in ("at", "ca", "cl", "ltd") else {"start": f"{y}-01-01"})} for y, v in ((2019, new), (2018, old))]
        g[tags[k]] = {"units": {unit.get(k, "USD"): rows}}
    return {"facts": {"us-gaap": g}}


def test_f_score():
    good = dict(ni=(10, 5), at=(100, 100), cfo=(12, 4), rev=(200, 150), gp=(100, 60), ca=(50, 40), cl=(20, 20), ltd=(10, 20), sh=(9, 10))
    check(M.f_score(_filing(**good)) == (9, 9), "all nine signs good", str(M.f_score(_filing(**good))))
    bad = dict(ni=(-10, 5), at=(100, 100), cfo=(-12, 4), rev=(100, 150), gp=(30, 60), ca=(30, 40), cl=(20, 20), ltd=(30, 20), sh=(11, 10))
    check(M.f_score(_filing(**bad)) == (0, 9), "all nine signs bad", str(M.f_score(_filing(**bad))))
    check(M.f_score(_filing(ni=(10, 5), at=(100, 100), cfo=(12, 4))) is None, "too few signs: no score")


def test_the_mix_is_ranked_within_the_year():
    rows = [{"cik": i, "year": y, "fv": 10 * (i + 1), "price": 10, "f": (i, 9), "ebit_ev": i, "ret3": 0} for y in (2015, 2016) for i in range(5)]
    got = {(r["year"], r["cik"]): r["mix"] for r in M.combine(rows)}
    check(got[2015, 0] == 0 and got[2015, 4] == 1 and got[2016, 2] == .5, "0 for the worst, 1 for the best of its year", str(got))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fv_model_tests PASSED")
