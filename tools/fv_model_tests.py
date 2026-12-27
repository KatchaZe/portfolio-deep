"""Three ways to improve the fair-value model, each judged once by a rule fixed beforehand
(project doc backtest-2026-12-27-model-improvement-rules).

    1  a steadier earnings base (TTM and 5-year median margin mixed) and a moat measured on
       a scale instead of in three classes
    2  growth that fades as fast as growth has faded
    4  fair value read together with quality (Piotroski's F-score) and EBIT / EV

1 and 2 are judged on whether the BUSINESS was forecast better 3 and 5 years on: fitted on
2013-2017, scored once on 2018-2021, never on returns. 4 is judged on 3-year returns that
have been seen before, so a pass there is a reason to track it, not to trade on it.

    python -m tools.fv_model_tests run companyfacts.zip data/cache/fv_backtest

Uses the companies and prices tools.fv_backtest left in the folder (and fetches them if they
are not there). `inputs.jsonl` holds all that the scoring reads.
"""
import argparse
import copy
import json
import math
import os
import random
import statistics
import zipfile

from tools import fv_backtest as B

FIT, HOLD = range(2013, 2018), range(2018, 2022)
AHEAD = (3, 5)
LAST = 2026
MIN_GAIN, MIN_CALMER = 0.05, 0.10
MARGIN_GRID = [(w, s, k) for w in (0, .25, .5, .75, 1) for s in (.05, .10, .15, .20, .30) for k in (0, .25, .5)]
GROWTH_GRID = [(c, s, d) for c in (.02, .03, .04, .05, .06) for s in (.4, .6, .8, 1) for d in (.5, .6, .7, .8, .9, 1)]
WIDE_EXCESS = 0.018
FSCORE_MIN = 6


# --- collect ----------------------------------------------------------------------------
def _annual(gaap, tags, unit="USD"):
    """{fiscal year end: value} of the first tag filed for each year, the newest filing's figure."""
    out = {}
    for tag in tags:
        got = {}
        for e in sorted(((gaap.get(tag) or {}).get("units") or {}).get(unit, []), key=lambda e: e.get("filed") or ""):
            if (e.get("form") or "").startswith("10-K") and (
                    not e.get("start") or 340 <= B._days(e["start"], e["end"]) <= 380):
                got[e["end"]] = e["val"]
        for d, v in got.items():
            out.setdefault(d, v)
    return out


def f_score(cf):
    """Piotroski's nine signs of the newest fiscal year against the one before, as
    (points out of 9, signs that could be read); None below FSCORE_MIN signs."""
    g = (cf.get("facts") or {}).get("us-gaap") or {}
    ni = _annual(g, ("NetIncomeLoss", "ProfitLoss"))
    at = _annual(g, ("Assets",))
    cfo = _annual(g, ("NetCashProvidedByUsedInOperatingActivities",
                      "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"))
    rev = _annual(g, B.REVENUE_TAGS)
    cost = _annual(g, ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"))
    gp = _annual(g, ("GrossProfit",))
    ca, cl = _annual(g, ("AssetsCurrent",)), _annual(g, ("LiabilitiesCurrent",))
    ltd = _annual(g, ("LongTermDebtNoncurrent", "LongTermDebt"))
    sh = _annual(g, ("WeightedAverageNumberOfDilutedSharesOutstanding",), "shares")
    years = sorted((d for d in ni if at.get(d)), reverse=True)
    if len(years) < 2 or not 340 <= B._days(years[1], years[0]) <= 390:
        return None
    a, b = years[:2]

    def ratio(top, bottom, d):
        return top[d] / bottom[d] if top.get(d) is not None and bottom.get(d) else None

    def gross(d):
        g_ = gp.get(d) if gp.get(d) is not None else (
            rev[d] - cost[d] if rev.get(d) is not None and cost.get(d) is not None else None)
        return g_ / rev[d] if g_ is not None and rev.get(d) else None

    def more(x, y):
        return None if x is None or y is None else x > y
    signs = [ni[a] > 0, None if cfo.get(a) is None else cfo[a] > 0,
             more(ratio(ni, at, a), ratio(ni, at, b)), more(cfo.get(a), ni[a]),
             more(ratio(ltd, at, b), ratio(ltd, at, a)) if (ltd.get(a) or ltd.get(b)) else None,
             more(ratio(ca, cl, a), ratio(ca, cl, b)),
             None if not (sh.get(a) and sh.get(b)) else sh[a] <= sh[b],
             more(gross(a), gross(b)), more(ratio(rev, at, a), ratio(rev, at, b))]
    seen = [s for s in signs if s is not None]
    return (9 * sum(seen) / len(seen), len(seen)) if len(seen) >= FSCORE_MIN else None


def _collect_one(task):
    """For each year the company was large enough: the engine's DCF inputs and value, the
    margin and ROIC history behind them, the F-score; and what the business was 3 and 5 years on."""
    import domain.engine.deep_v82 as E
    from domain import one_time
    path, c, ticker, chart, country = task
    try:
        with zipfile.ZipFile(path) as z:
            cf = json.loads(z.read(c["file"]))
    except Exception as e:
        return None, f"{c['file']}: {type(e).__name__}: {e}"
    seen, inner, rows = {}, E._dcf_inputs, []

    def spy(f, cap, gr, ctype, rf):
        got = inner(f, cap, gr, ctype, rf)
        if got and not seen:
            hist = [m for m in E._margin_history(f)[:5] if m is not None]
            win = sorted(cap.roic_map or {}, reverse=True)[:5]
            seen.update(kw=dict(got[0]), hist=hist, adj=E._lease_ebit_addback(f, cap, rf) / f.revenue,
                        roic=[cap.roic_map[d]["roic"] / 100 for d in win], ind=getattr(f, "industry_margin", None))
        return got
    E._dcf_inputs = spy
    try:
        for y in sorted(set(c["years"]) | {y + h for y in c["years"] for h in AHEAD if y + h <= LAST}):
            r = {"cik": c["cik"], "t": ticker, "year": y}
            try:
                ff = facts_ok(B.facts_on(cf, ticker, y, chart["splits"]), y)
                if ff:
                    # one-time items out, as in the value; on a copy, since the engine's own
                    # path takes them out of `ff` itself
                    plain = copy.deepcopy(ff)
                    one_time.normalize_operating_income(plain)
                    r["now"] = [plain.revenue, plain.operating_income]
                now = chart["june"].get(str(y))
                if ff and now and y in c["years"]:
                    seen.clear()
                    r.update(B.value_on(cf, ticker, y, now[0], chart["splits"], B._W["rf"][y], B._W["roc"], country, ff=ff))
                    if "why" not in r and seen:
                        r.update(json.loads(json.dumps(seen)))
                        r["f"] = f_score(B.as_of(cf, B.june(y)))
                        for h in B.HORIZONS:
                            then = chart["june"].get(str(y + h))
                            r[f"ret{h}"] = then[1] / now[1] - 1 if then else None
            except Exception as e:
                r["why"] = f"error {type(e).__name__}: {str(e)[:80]}"
            rows.append(r)
    finally:
        E._dcf_inputs = inner
    return rows, None


def facts_ok(ff, year):
    """The facts when they are this year's, in dollars, with a revenue and an operating profit."""
    fresh = ff.fiscal_year and B._days(ff.fiscal_year, B.june(year)) <= B.MAX_PERIOD_AGE
    return ff if fresh and ff.currency == "USD" and ff.revenue and ff.operating_income is not None else None


# --- the two candidates -----------------------------------------------------------------
def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def base_forecast(r):
    """[(growth, margin)] by year, today's model."""
    from domain.engine import fcff_dcf
    return [(p["growth"], p["margin"]) for p in fcff_dcf.value(**r["kw"])["path"]]


def steady(r, w, s, kmin):
    """The DCF inputs of candidate 1."""
    kw, adj = dict(r["kw"]), r["adj"]
    mid = statistics.median(r["hist"]) + adj if r["hist"] else kw["margin_now"]
    own = w * kw["margin_now"] + (1 - w) * mid
    k = .5 if len(r["roic"]) < 4 else _clamp((statistics.median(r["roic"]) - kw["wacc"]) / s, kmin, 1)
    ind = r["ind"] if r["ind"] and r["ind"] > 0 else own
    kw.update(margin_now=own, margin_target=ind + k * (own - ind), high_years=round(3 + 4 * k),
              total_years=round(8 + 4 * k), roic_stable=kw["wacc_stable"] + WIDE_EXCESS * max(0, 2 * k - 1))
    return kw


def faded(kw, c, s, d):
    """The growth path of candidate 2, for all but the last year (the last is the stable rate)."""
    g0, g_end, n = kw["growth_path"][0], kw["g_stable"], kw["total_years"]
    out = []
    for t in range(1, n):
        a = c if t <= 5 else c + (g_end - c) * (t - 5) / (n - 5)
        out.append(a + s * (g0 - a) * d ** (t - 1))
    return out


# --- scoring ----------------------------------------------------------------------------

def margin_errors(rows, inputs, actual):
    """{(cik, year, h): |margin forecast - margin earned|}."""
    out = {}
    for r in rows:
        kw = inputs(r)
        for h in AHEAD:
            now = actual.get((r["cik"], r["year"] + h))
            if now:
                m = kw["margin_now"] + (kw["margin_target"] - kw["margin_now"]) * min(1, h / kw["margin_years"])
                out[r["cik"], r["year"], h] = abs(m - r["adj"] - now[1] / now[0])
    return out


def growth_errors(rows, path, actual):
    """{(cik, year, h): |ln(revenue forecast / revenue earned)|}."""
    out = {}
    for r in rows:
        g = path(r)
        for h in AHEAD:
            now = actual.get((r["cik"], r["year"] + h))
            if now:
                out[r["cik"], r["year"], h] = abs(math.log(r["kw"]["revenue"] * math.prod(1 + x for x in g[:h]) / now[0]))
    return out


def typical(errors):
    """The mean over the horizons of the median error."""
    by = [[e for (_, _, h), e in errors.items() if h == a] for a in AHEAD]
    return statistics.mean(statistics.median(x) for x in by if x) if any(by) else None


def gain_interval(old, new, draws=1000, seed=11):
    """90% interval of typical(new) - typical(old), resampling whole companies."""
    by = {}
    for k in old:
        by.setdefault(k[0], []).append(k)
    ciks, rnd, out = sorted(by), random.Random(seed), []
    for _ in range(draws):
        a, b = {h: [] for h in AHEAD}, {h: [] for h in AHEAD}
        for c in rnd.choices(ciks, k=len(ciks)):
            for k in by[c]:
                a[k[2]].append(old[k])
                b[k[2]].append(new[k])
        out.append(statistics.mean(statistics.median(b[h]) - statistics.median(a[h]) for h in AHEAD if a[h]))
    out.sort()
    return out[int(.05 * draws)], out[int(.95 * draws) - 1]


def swing(rows, inputs):
    """The median change of a company's equity value from one year to the next, as a ratio - 1."""
    from domain.engine import fcff_dcf
    val = {}
    for r in rows:
        v = fcff_dcf.value(**inputs(r))
        if v and v["equity_value"] > 0:
            val[r["cik"], r["year"]] = v["equity_value"]
    moves = [abs(math.log(val[c, y + 1] / v)) for (c, y), v in val.items() if (c, y + 1) in val]
    return math.exp(statistics.median(moves)) - 1 if moves else None


def judge(name, fit_rows, hold_rows, base, grid, errors, make, actual):
    """Pick the setting with the least error on the fit years; score it once on the others."""
    fits = [(typical(errors(fit_rows, make(p), actual)), p) for p in grid]
    best = min(fits, key=lambda x: x[0])[1]
    old, new = errors(hold_rows, base, actual), errors(hold_rows, make(best), actual)
    a, b, ci = typical(old), typical(new), gain_interval(old, new)
    ok = b <= a * (1 - MIN_GAIN) and ci[1] < 0
    print(f"\n{name}\n  setting from {FIT[0]}-{FIT[-1]}: {best} (error there {typical(errors(fit_rows, base, actual)):.4f}"
          f" -> {min(f[0] for f in fits):.4f})")
    print(f"  {HOLD[0]}-{HOLD[-1]}: error {a:.4f} -> {b:.4f} ({b / a - 1:+.1%}), 90% of the change {ci[0]:+.4f} to {ci[1]:+.4f}, "
          f"n {len(old)}")
    for h in AHEAD:
        x = [statistics.median(e for k, e in z.items() if k[2] == h) for z in (old, new)]
        print(f"    {h} years on: {x[0]:.4f} -> {x[1]:.4f}")
    return best, ok


def percent_ranks(vals):
    k = B.ranks(vals)
    return [x / (len(vals) - 1) if len(vals) > 1 else .5 for x in k]


def combine(rows):
    """Adds `mix`, the mean of the year's percentile ranks of FV / price, F-score and EBIT / EV."""
    rows = [r for r in rows if r.get("f") and r.get("ebit_ev") is not None]
    for y in {r["year"] for r in rows}:
        yr = [r for r in rows if r["year"] == y]
        three = [percent_ranks([sig(r) for r in yr]) for sig in (B.fv_signal, lambda r: r["f"][0], B.cheap_signal)]
        for r, *p in zip(yr, *three):
            r["mix"], r["all_high"] = statistics.mean(p), min(p) >= .5
    return rows


def score(all_rows):
    actual = {(r["cik"], r["year"]): r["now"] for r in all_rows if r.get("now")}
    valued = [r for r in all_rows if r.get("kw")]
    std = [r for r in valued if r["kw"].get("release_capital") and len(r["kw"]["growth_path"]) == 1]
    fit, hold = [r for r in std if r["year"] in FIT], [r for r in std if r["year"] in HOLD]
    print(f"\nrows: {len(valued)} valued, {len(fit)} to fit on, {len(hold)} to judge on")
    ok = {}

    now = lambda r: r["kw"]                                                  # noqa: E731
    one = lambda p: (lambda r: steady(r, *p))                                # noqa: E731
    best1, ok1 = judge("1. steadier margin, moat on a scale (error in margin points)", fit, hold, now,
                       MARGIN_GRID, margin_errors, one, actual)
    a, b = swing(hold, now), swing(hold, one(best1))
    calmer = bool(a and b) and b <= a * (1 - MIN_CALMER)
    print(f"  fair value's move from year to year: {a:.1%} -> {b:.1%}")
    ok["1"] = ok1 and calmer

    base2 = lambda r: [g for g, _ in base_forecast(r)]                       # noqa: E731
    two = lambda p: (lambda r: faded(r["kw"], *p))                           # noqa: E731
    best2, ok["2"] = judge("2. growth fades as it has faded (error in ln revenue)", fit, hold, base2,
                           GROWTH_GRID, growth_errors, two, actual)

    rows = combine(valued)
    mix = B.by_year(rows, lambda r: r["mix"], B.MAIN)
    ic = lambda sig, h=B.MAIN: statistics.mean(v[0] for v in B.by_year(rows, sig, h).values())   # noqa: E731
    if mix:
        ics = [v[0] for v in mix.values()]
        mean, ci, spread = statistics.mean(ics), B.interval(ics), statistics.mean(v[1] for v in mix.values())
        fv = ic(B.fv_signal)
        ok["4"] = mean > 0 and bool(ci) and ci[0] > 0 and spread > 0 and mean >= fv
        print(f"\n4. FV / price + F-score + EBIT / EV against 3-year returns, n {len(rows)}")
        print(f"  rank correlation {mean:+.3f} (90% {ci[0]:+.3f} to {ci[1]:+.3f}), best fifth minus worst {spread:+.1%}")
        print("  by year: " + ", ".join(f"{y} {v[0]:+.3f}" for y, v in mix.items()))
        print(f"  alone, same rows: FV / price {fv:+.3f}, F-score {ic(lambda r: r['f'][0]):+.3f}, "
              f"EBIT / EV {ic(B.cheap_signal):+.3f}; all three over 1 year {ic(lambda r: r['mix'], 1):+.3f}")
        ex = []
        for y in mix:
            yr = [r for r in rows if r["year"] == y and r.get("ret3") is not None]
            top = [r["ret3"] for r in yr if r["all_high"]]
            if top:
                ex.append(statistics.mean(top) - statistics.mean(r["ret3"] for r in yr))
        print(f"  all three in the upper half: {statistics.mean(ex):+.1%} over 3 years against the year's mean" if ex else "")
    print("\nRESULT: " + ", ".join(f"{k} {'PASS' if v else 'FAIL'}" for k, v in ok.items()))
    print("settings:", {"margin": best1, "growth": best2})
    whys = {}
    for r in all_rows:
        if "why" in r:
            whys[r["why"]] = whys.get(r["why"], 0) + 1
    print("not valued:", dict(sorted(whys.items(), key=lambda kv: -kv[1])[:8]))
    return ok


def run(zip_path, folder):
    os.makedirs(folder, exist_ok=True)
    print("1/3 companies and prices", flush=True)
    companies = B.scan(zip_path, folder)
    rf, charts = B.risk_free(folder), B.prices(companies, folder)
    print("2/3 the engine's inputs and what followed", flush=True)
    rows = B.value(zip_path, companies, charts, rf, folder, _collect_one, "inputs.jsonl")
    print("3/3 score")
    return score(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["run"])
    ap.add_argument("zip")
    ap.add_argument("folder")
    a = ap.parse_args(argv)
    run(a.zip, a.folder)


if __name__ == "__main__":
    main()
