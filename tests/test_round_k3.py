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


# --- E127 (F3): Economics on the normal margin only while the newest quarter is up YoY ---

def test_E127_quarter_trend_test():
    class Q:
        def __init__(self, oq, rq):
            self.operating_income_quarters, self.revenue_quarters = oq, rq
    rq = {"2025-03-31": 100, "2025-06-30": 100, "2025-09-30": 100, "2026-03-31": 100, "2026-06-30": 100, "2026-09-30": 100}
    up = {d: 10 for d in rq}; up["2026-09-30"] = 11
    check(E.quarter_margin_up(Q(up, rq)), "11% vs 10% a year earlier: up")
    flat = {d: 10 for d in rq}
    check(not E.quarter_margin_up(Q(flat, rq)), "equal: not up")
    check(not E.quarter_margin_up(Q({"2026-09-30": 11}, {"2026-09-30": 100})), "no year-ago quarter: not up")


def test_E127_elv_meli_scored_on_the_ttm_unh_keeps_its_rebound():
    for t in ("ELV", "MELI"):
        f = _facts3(t)
        check(not E.quarter_margin_up(f), f"{t}: newest quarter below the same quarter a year earlier")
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
    check(E.quarter_margin_up(_facts3("UNH")) and u.key_metrics["roic_scoring_basis"] == "normal",
          "UNH: Q3 2026 above Q3 2025, so it keeps the normal-margin score", u.key_metrics["roic_scoring_basis"])
    a = _value3("AMCX")
    check(a.key_metrics["roic_scoring_basis"] == "ttm" and a.E_econ <= 1.25,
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
    check(km["kd_coverage_x"] < 1, "coverage follows the scored EBIT (E127, COVERAGE_ON)", str(km["kd_coverage_x"]))
    c = _dip("COST", -0.02)
    check(c.key_metrics["kd_coverage_x"] < 0 and c.key_metrics["roic_pct"] < 0,
          "COST at -2% in every quarter: no 142x coverage, no 62.9% ROIC",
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


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k3 PASSED")
