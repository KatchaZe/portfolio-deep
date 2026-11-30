"""test_round_k3: the K2-verify findings F1-F4 (E126-E129). Fixtures tests/fixtures/round_k2
(GILD, ABBV, AXON, COST, AVAV, VTRS) and tests/fixtures/round_k3 (ELV, MELI, UNH holdings from the
store 2026-11-29; AMCX at a nominal P/B 3 price, not a quote); TTM EBIT before the one-time add-back."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import one_time                                # noqa: E402
from domain.facts import FinancialFacts                   # noqa: E402
from domain.engine.deep_v82 import DeepV82Engine          # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests.test_round_k2 import FIX, _facts, _value, _margin   # noqa: E402

RANK = E._RECO_RANK
FIX3 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "round_k3")
FIELDS = set(FinancialFacts.__dataclass_fields__)


def _facts3(t, **over):
    d = json.load(open(os.path.join(FIX3, t + ".json")))
    d.update(over)
    ff = FinancialFacts(**{k: v for k, v in d.items() if k in FIELDS})
    ff.flags = []
    one_time.normalize_operating_income(ff)
    return ff


def _value3(t, **over):
    return DeepV82Engine().evaluate(_facts3(t, **over), rf=0.045)


def _dip(t, m, quarters=True):
    """Fixture t at TTM margin m (clean); quarters=True puts the newest 4 quarters at m too,
    so the TTM and the quarters tell one story."""
    over = _margin(t, m, clean=True)
    if quarters:
        raw = _raw(t)
        oq, rq = dict(raw["operating_income_quarters"]), raw["revenue_quarters"]
        for d in sorted(oq)[-4:]:
            oq[d] = m * rq[d]
        over["operating_income_quarters"] = oq
        # E130: the quarters are clean too (the trend test reads them after the add-back)
        over.update(impairment_quarters={}, restructuring_quarters={}, acquired_iprd_quarters={}, gain_quarters={})
    return _value(t, **over)


def _raw(t):
    return json.load(open(os.path.join(FIX, t + ".json")))


# --- E126 (F1): the spike add-back rises from 0 at 3x and flows into EBIT, NOPAT and IC ---

def _gild_charge(x):
    """GILD with TTM acquired IPR&D x and the EBIT before that charge held fixed."""
    raw = _raw("GILD")
    ex_charge = raw["operating_income"] + raw["acquired_iprd_ttm"]
    over = dict(acquired_iprd_ttm=x, operating_income=ex_charge - x)
    return _facts("GILD", **over), _value("GILD", **over)


def _gild_run():
    f = _facts("GILD")
    return one_time._median_share(f.acquired_iprd_annuals_dated, f.revenue_annuals_dated) * f.revenue


def test_E126_spike_excess_is_the_part_over_3x():
    S = one_time.SPIKE_MULTIPLE
    for v in (2.9, 3.0, 3.01, 3.1, 5.0):
        want = max(0.0, v - S * 1.0)
        got = one_time.spike_excess(v, 100.0, 0.01)
        check(abs(got - want) < 1e-12, f"spike_excess({v}) = max(0, charge - 3 x run-rate)", f"{got} vs {want}")
    f = _facts("GILD")
    check(abs(f.one_time_addback - one_time.MAX_ADDBACK_SHARE * f.revenue) < 1,
          "GILD still binds at the 25% cap", f"{f.one_time_addback/1e9:.3f}B vs {0.25*f.revenue/1e9:.3f}B")


def test_E126_charge_sweep_across_3x_is_continuous():
    run = _gild_run()
    xs = [run * (2.90 + 0.01 * i) for i in range(21)]          # 2.90x .. 3.10x
    rows = []
    for x in xs:
        f, v = _gild_charge(x)
        km = v.key_metrics
        rows.append((x, f.operating_income, v.anchor_value, km["roic_pct"], v.composite, v.recommendation))
    for a, b in zip(rows, rows[1:]):
        dx = b[0] - a[0]
        check(abs(b[1] - a[1]) <= dx + 1.0, f"EBIT moves no more than the charge at {a[0]/run:.2f}x -> {b[0]/run:.2f}x",
              f"{a[1]/1e9:.3f} -> {b[1]/1e9:.3f} (dx {dx/1e9:.3f})")
        check(abs(b[2] / a[2] - 1) < 0.005, f"FV smooth at {a[0]/run:.2f}x -> {b[0]/run:.2f}x", f"{a[2]} -> {b[2]}")
        check(abs(b[3] - a[3]) < 0.2, f"ROIC smooth at {a[0]/run:.2f}x", f"{a[3]} -> {b[3]}")
        check(abs((b[4] or 0) - (a[4] or 0)) < 0.051, f"composite smooth at {a[0]/run:.2f}x", f"{a[4]} -> {b[4]}")
    check(len({r[5] for r in rows}) == 1, "one rating across 2.9x-3.1x", str(sorted({r[5] for r in rows})))


def test_E126_bigger_charge_never_raises_fv_while_dropping_the_rating():
    run = _gild_run()
    raw = _raw("GILD")
    xs = [run * 2.5 + i * (raw["acquired_iprd_ttm"] - run * 2.5) / 24 for i in range(25)]
    rows = []
    for x in xs:
        f, v = _gild_charge(x)
        rows.append((x, v.anchor_value, v.recommendation, v.key_metrics["roic_pct"]))
    bad = [(round(a[0] / 1e9, 2), a[1], b[1], a[2], b[2]) for a, b in zip(rows, rows[1:])
           if b[1] > a[1] * 1.001 and RANK.get(b[2], 9) < RANK.get(a[2], 9)]
    check(not bad, "a larger charge never raises FV and lowers the rating", str(bad[:3]))


def test_E126_roic_capital_carries_the_addback_its_ebit_carries():
    for t in ("GILD", "ABBV"):
        v = _value(t)
        km = v.key_metrics
        f = _facts(t)
        ebit, ic, inside = km.get("roic_ebit"), km.get("roic_ic"), km.get("roic_ic_addback")
        check(ebit is not None and ic is not None, f"{t}: ROIC's EBIT and capital are shown", f"{ebit} {ic}")
        if ebit is None or ic is None:
            continue
        a = f.one_time_addback
        book = (f.total_debt or 0) + (f.operating_leases or 0) + (f.equity or 0) - (f.cash or 0)
        check(abs((ic - inside) - book) < 2, f"{t}: capital = book + the add-back inside the EBIT", f"{ic} {inside} {book}")
        check(-1 <= inside <= a + 1, f"{t}: 0 <= add-back in capital <= the add-back", f"{inside} of {a}")
        if km.get("roic_scoring_basis") == "ttm":
            check(abs(inside - a) < 2 and abs(ebit - f.operating_income) < 2,
                  f"{t}: scored on the TTM, so the capital has the whole add-back", f"{inside} vs {a}")
        check(abs(km["roic_pct"] - ebit * (1 - f.tax_rate) / ic * 100) < 0.01,
              f"{t}: roic_pct = EBIT x (1 - t) / that capital", f"{km['roic_pct']}")


def test_E126_lifted_ebit_brings_no_addback_into_capital():
    f = _facts("GILD")
    ct = E._company_type(f)
    e, inside = E.roic_basis(f, ct, E.valuation_oi)
    check(e > f.operating_income + 1 and abs(inside) < 1.0,
          "GILD: the DCF's normal EBIT does not move with the add-back, so its capital gets none",
          f"EBIT {e/1e9:.2f}B vs TTM {f.operating_income/1e9:.2f}B, add-back in capital {inside/1e9:.2f}B")
    raw = _raw("GILD")
    oq = dict(raw["operating_income_quarters"])
    last = sorted(oq)[-1]
    oq[last] = 0.9 * raw["revenue_quarters"][last]          # newest quarter far up YoY: scored on the normal
    v = _value("GILD", operating_income_quarters=oq)
    km = v.key_metrics
    check(km["roic_scoring_basis"] == "normal" and abs(km["roic_ic_addback"]) < 1.0,
          "GILD scored on its normal: the card's ROIC capital carries no add-back either",
          f"{km['roic_scoring_basis']} {km['roic_ic_addback']}")


# --- E127 (F3): Economics on the normal margin only while the newest quarter is up YoY ---

def test_E127_quarter_trend_test():
    class Q:
        def __init__(self, oq, rq):
            self.operating_income_quarters, self.revenue_quarters = oq, rq
            self.revenue_annuals_dated, self.restructuring_annuals_dated, self.acquired_iprd_annuals_dated = [], [], []
    rq = {"2025-03-31": 100, "2025-06-30": 100, "2025-09-30": 100, "2026-03-31": 100, "2026-06-30": 100, "2026-09-30": 100}
    up = {d: 10 for d in rq}; up["2026-09-30"] = 11
    check(E.trend_weight(Q(up, rq)).w > 0, "11% vs 10% a year earlier: up (E130: w 0.5)")
    flat = {d: 10 for d in rq}
    check(E.trend_weight(Q(flat, rq)).w == 0.0, "equal: not up")
    check(E.trend_weight(Q({"2026-09-30": 11}, {"2026-09-30": 100})).w == 0.0, "no year-ago quarter: not up")


def test_E127_elv_meli_scored_on_the_ttm_unh_keeps_its_rebound():
    for t in ("ELV", "MELI"):
        f = _facts3(t)
        check(E.trend_weight(f).w == 0.0, f"{t}: newest quarter below the same quarter a year earlier")
        v = _value3(t)
        km = v.key_metrics
        check(km["roic_scoring_basis"] == "ttm", f"{t}: Economics on the TTM", km["roic_scoring_basis"])
        check(v.recommendation != "BUY" and v.recommendation != ("HOLD / Accumulate" if t == "ELV" else "BUY"),
              f"{t}: the K2 uplift is gone", v.recommendation)
    v = _value3("ELV")
    check(v.recommendation == "HOLD" and v.key_metrics["spread_pct"] < 0,
          "ELV: HOLD on ROIC < WACC (6.85% vs 7.37%), as at main", f"{v.recommendation} {v.key_metrics['spread_pct']}")
    check(_value3("MELI").recommendation == "HOLD / Accumulate", "MELI back to HOLD / Accumulate")
    u = _value3("UNH")
    # E135 (round K5): UNH's Q3 2026 sits at its TTM and below the 4 quarters before it, so its weight is small
    check(E.trend_weight(_facts3("UNH")).w < 0.5 and u.key_metrics["roic_scoring_basis"] in ("ttm", "blend"),
          "UNH: Q3 2026 at its TTM, scored mostly on the TTM (E135)", u.key_metrics["roic_scoring_basis"])
    a = _value3("AMCX")
    # E139 (round K6): the level reads Q3 2026 (7.0%) against the 5.9% window TTM, normal 16.7%: w ~0.1
    check(a.key_metrics["roic_scoring_basis"] in ("ttm", "blend") and E.trend_weight(_facts3("AMCX")).w < 0.15
          and a.E_econ <= 1.25,
          "AMCX (secular decline): Economics not lifted", f"{a.key_metrics['roic_scoring_basis']} {a.E_econ}")


def test_E127_temporary_dip_keeps_abbv_persistent_dip_does_not():
    live = _value("ABBV")
    v = _dip("ABBV", 0.02, quarters=False)
    check(v.key_metrics["roic_scoring_basis"] == "normal" and v.recommendation == live.recommendation,
          "ABBV TTM +2% with its filed quarters (newest up YoY): normal score, rating kept",
          f"{v.key_metrics['roic_scoring_basis']} {v.recommendation}")
    p = _dip("ABBV", 0.02)
    km = p.key_metrics
    check(km["roic_scoring_basis"] == "ttm" and km["roic_pct"] < 3, "ABBV +2% in every quarter: scored on the TTM",
          f"{km['roic_scoring_basis']} {km['roic_pct']}")
    check(km["kd_coverage_x"] > 5, "coverage reads the DCF's normal, not the scored EBIT (E131 reverts E127's choice)",
          str(km["kd_coverage_x"]))
    c = _dip("COST", -0.02)
    # E131: COST's coverage reads its DCF normal again (131x, SPEC R96: open); its ROIC stays on the TTM
    check(c.key_metrics["roic_pct"] < 0, "COST at -2% in every quarter: no 62.9% ROIC",
          f"{c.key_metrics['kd_coverage_x']} {c.key_metrics['roic_pct']}")


def test_E127_abbv_ladder_has_no_reverse_step():
    rows = [(m / 100, _dip("ABBV", m / 100)) for m in range(-28, 31, 2)]
    for (ma, a), (mb, b) in zip(rows, rows[1:]):
        check(b.anchor_value >= a.anchor_value - 0.01, f"ABBV FV non-decreasing {ma:+.0%} -> {mb:+.0%}",
              f"{a.anchor_value} -> {b.anchor_value}")
        check(RANK.get(b.recommendation, 9) >= RANK.get(a.recommendation, 9),
              f"ABBV rating non-decreasing {ma:+.0%} -> {mb:+.0%}", f"{a.recommendation} -> {b.recommendation}")


def test_E127_roic_measured_is_measured():
    for t in ("AXON", "GILD", "ABBV"):
        v = _value(t)
        km = v.key_metrics
        if km.get("roic_measured_pct") is None:
            continue
        f = _facts(t)
        ic = (f.total_debt or 0) + (f.operating_leases or 0) + (f.equity or 0) - (f.cash or 0) + f.one_time_addback
        rd = E.rd_capitalize(f.rnd_annuals, E.returns_oi(f, f.operating_income, f.revenue), ic, f.tax_rate)
        check(rd is not None and abs(km["roic_measured_pct"] - rd[2] * 100) < 0.01,
              f"{t}: roic_measured_pct = R&D-capitalized TTM ROIC", f"{km['roic_measured_pct']} vs {rd and rd[2]*100}")


# --- E128 (F2): the stage target blends from industry to own across an own median of 3%-7% ---

def _blend(today, own, ind):
    w = min(1.0, max(0.0, ((own if own is not None else 0.0) - 0.03) / 0.04))
    ownp = max(today, own if own is not None else today)
    stage = max(today, min(ind, 0.10)) if ind and ind > 0 else ownp      # no industry: own normal
    return (1 - w) * stage + w * ownp


def _with_own(own, fn):
    orig = E._normal_margin
    E._normal_margin = lambda f: own
    try:
        return fn()
    finally:
        E._normal_margin = orig


def test_E128_target_is_the_linear_blend():
    f = _facts("COST")
    for ind in (None, 0.03, 0.05, 0.07, 0.10, 0.20, 0.40):
        f.industry_margin = ind
        hi = max(E.TERMINAL_MARGIN_CAP, 2 * ind) if ind else 9.9
        for own in (None, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08):
            for today in (-0.05, 0.0, 0.02, 0.05, 0.09, 0.15):
                got = E._dcf_target_margin(f, today, own)[0]
                want = min(hi, _blend(today, own, ind))
                check(abs(got - want) < 1e-12, f"target(today {today:+.0%}, own {own}, ind {ind}) = blend",
                      f"{got:.5f} vs {want:.5f}")
    check(E.stage_weight(0.03) == 0.0 and E.stage_weight(0.07) == 1.0 and abs(E.stage_weight(0.05) - 0.5) < 1e-12
          and E.stage_weight(None) == 0.0, "w = clamp((own - 3%) / 4%, 0, 1)")


OWN_STEP = 0.005          # the fine 0.1pt sweeps are tools: k3_tools/blend_sweep.py


def jumps(vals, tol=0.005):
    """Steps of a sweep that are more than 3x both neighbouring steps (beyond tol x |value|):
    a jump, not a steep slope (AVAV's FV is ~linear in a thin margin, so every step is large)."""
    d = [b - a for a, b in zip(vals, vals[1:])]
    out = []
    for i, x in enumerate(d):
        nb = [abs(d[j]) for j in (i - 1, i + 1) if 0 <= j < len(d)]
        if nb and abs(x) > 3 * max(nb) + tol * max(abs(vals[i]), abs(vals[i + 1]), 1.0):
            out.append((i, vals[i], vals[i + 1]))
    return out


def _sweep(t, xs, over_of, own=None):
    out = []
    for x in xs:
        kw = over_of(x)
        v = (_with_own(own if own is not None else x, lambda: _value(t, **kw)))
        out.append((x, v.anchor_value, v.recommendation, v.company_type))
    return out


def test_E128_fv_continuous_in_the_own_median():
    owns = [0.02 + i * OWN_STEP for i in range(13)]                   # 2% .. 8%
    for t in ("COST", "AVAV"):
        for today in (0.03, 0.06):
            for ind in (0.07, 0.20):
                rows = _sweep(t, owns, lambda own, t=t, today=today, ind=ind: dict(industry_margin=ind, **_margin(t, today, clean=True)))
                fv = [r[1] or 0.0 for r in rows]
                j = jumps(fv)
                check(not j, f"{t} today {today:.0%} industry {ind:.0%}: FV continuous in the own median 2%-8%",
                      str([(round(owns[i], 4), a, b) for i, a, b in j]))


def test_E128_fv_continuous_and_monotone_in_today_and_industry():
    for t in ("COST", "AVAV"):
        own = 0.05
        todays = [-0.05 + i * 0.005 for i in range(41)]               # -5% .. 15%
        rows = _sweep(t, todays, lambda m, t=t: dict(industry_margin=0.10, **_margin(t, m, clean=True)), own=own)
        same = [r for r in rows if r[3] == rows[-1][3]]
        fv = [r[1] or 0.0 for r in same]
        check(not jumps(fv), f"{t} own 5%: FV continuous in today's margin -5%..15%", str(jumps(fv)[:2]))
        down = [(round(a[0], 4), a[1], b[1]) for a, b in zip(same, same[1:]) if (b[1] or 0) < (a[1] or 0) * 0.995]
        check(not down, f"{t} own 5%: FV non-decreasing in today's margin", str(down[:3]))
        inds = [0.03 + i * 0.02 for i in range(19)]                    # 3% .. 39%
        rows = _sweep(t, inds, lambda ind, t=t: dict(industry_margin=ind, **_margin(t, 0.03, clean=True)), own=own)
        fv = [r[1] or 0.0 for r in rows]
        check(not jumps(fv), f"{t} own 5%: FV continuous in the industry margin 3%..39%", str(jumps(fv)[:2]))
        down = [(round(a[0], 4), a[1], b[1]) for a, b in zip(rows, rows[1:]) if (b[1] or 0) < (a[1] or 0) * 0.995]
        check(not down, f"{t} own 5%: FV non-decreasing in the industry margin", str(down[:3]))


# --- E129 (F4): the no-equity fallback holds the industry margin to 10% too ---

def test_E129_fallback_holds_industry_to_10pct():
    f = _facts("VTRS")
    own = E._normal_margin(f)
    check(E._fallback_target(f)[0] == max(own, min(f.industry_margin or 0.0, E.STAGE_MARGIN_END)),
          "_fallback_target = max(own, min(industry, 10%))")
    rows = []
    for i in range(0, 13):
        m = 0.09 + i * 0.0025
        v = _value("AXON", net_income=-1e6, **_margin("AXON", m, clean=True))
        rows.append((m, v.anchor_value, v.anchor_method, v.recommendation))
    for a, b in zip(rows, rows[1:]):
        if a[1] and b[1]:
            check(abs(b[1] - a[1]) < 20, f"AXON EPS<=0: no jump {a[0]:.2%} -> {b[0]:.2%}",
                  f"{a[1]} ({a[2]}) -> {b[1]} ({b[2]})")
    check(not any(r[1] and r[1] > 100 for r in rows), "AXON EPS<=0 at 9-12%: no $107.92 on a 33% industry margin",
          str([(round(r[0], 4), r[1]) for r in rows]))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k3 PASSED")
