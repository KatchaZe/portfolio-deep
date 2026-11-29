"""test_round_k4: the K3-verify findings N1-N4 (E130-E133). Fixtures tests/fixtures/round_k2,
round_k3 (with the E130 quarter-charge fields) and round_k4 (NVO, a 20-F filer with no quarters)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import one_time                                # noqa: E402
from domain.facts import FinancialFacts                   # noqa: E402
from domain.engine.deep_v82 import DeepV82Engine          # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests.test_round_k2 import FIX, _margin               # noqa: E402
from tests.test_round_k3 import FIX3                       # noqa: E402

RANK = E._RECO_RANK
FIX4 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "round_k4")
FIELDS = set(FinancialFacts.__dataclass_fields__)
QCH = ("impairment_quarters", "restructuring_quarters", "acquired_iprd_quarters", "gain_quarters")


def _raw(t):
    for d in (FIX, FIX3, FIX4):
        p = os.path.join(d, t + ".json")
        if os.path.exists(p):
            return json.load(open(p))
    raise FileNotFoundError(t)


def _facts(t, **over):
    d = _raw(t)
    d.update(over)
    ff = FinancialFacts(**{k: v for k, v in d.items() if k in FIELDS})
    ff.flags = []
    one_time.normalize_operating_income(ff)
    return ff


def _value(t, **over):
    return DeepV82Engine().evaluate(_facts(t, **over), rf=0.045)


def _adj(f, d):
    """Independent read of a quarter's one-time-adjusted margin (E130), for the checks."""
    return (f.operating_income_quarters[d] + one_time.quarter_addbacks(f).get(d, 0.0)) / f.revenue_quarters[d]


def _pair(f):
    t = E.trend_weight(f)
    return t.last, t.prior


def _with_w(w, fn):
    orig = E.trend_weight
    E.trend_weight = lambda f, *a, **k: orig(f, *a, **k)._replace(w=w)
    try:
        return fn()
    finally:
        E.trend_weight = orig


# --- E130 (N1): the trend test reads one-time-adjusted quarters, as a continuous weight ---

def _ff(**kw):
    f = FinancialFacts("ZZZ")
    for k, v in kw.items():
        setattr(f, k, v)
    return f


def test_E130_quarter_addbacks_follow_the_ttm_rule():
    rq = {"2025-09-30": 100.0, "2026-09-30": 100.0}
    f = _ff(revenue_quarters=rq, operating_income_quarters={"2025-09-30": 5.0, "2026-09-30": 6.0},
            impairment_quarters={"2025-09-30": 3.0})
    a = one_time.quarter_addbacks(f)
    check(abs(a.get("2025-09-30", 0) - 3.0) < 1e-9 and not a.get("2026-09-30"), "an impairment is always added back", str(a))
    ann = [["2025-12-31", 400.0], ["2024-12-31", 400.0], ["2023-12-31", 400.0], ["2022-12-31", 400.0]]
    rs = [[d, 8.0] for d, _ in ann]                                 # 2% of revenue every year: recurs
    f = _ff(revenue_quarters=rq, operating_income_quarters={"2025-09-30": 5.0, "2026-09-30": 6.0},
            revenue_annuals_dated=ann, restructuring_annuals_dated=rs,
            restructuring_quarters={"2025-09-30": 10.0, "2026-09-30": 1.0})
    a = one_time.quarter_addbacks(f)
    check(abs(a.get("2025-09-30", 0) - (10.0 - 3 * 0.02 * 100.0)) < 1e-9 and not a.get("2026-09-30"),
          "a recurring charge adds back only its excess over 3x the 4-year median share (E126)", str(a))
    f = _ff(revenue_quarters=rq, operating_income_quarters={"2025-09-30": -50.0, "2026-09-30": 6.0},
            impairment_quarters={"2025-09-30": 60.0})
    a = one_time.quarter_addbacks(f)
    check(abs(a["2025-09-30"] - 25.0) < 1e-9, "the quarter's add-back stops at 25% of its revenue", str(a))
    f = _ff(revenue_quarters=rq, operating_income_quarters={"2025-09-30": 5.0, "2026-09-30": 6.0},
            gain_ttm=4.0, gain_quarters={"2026-09-30": 4.0})
    a = one_time.quarter_addbacks(f)
    check(abs(a.get("2026-09-30", 0) + 4.0) < 1e-9, "a one-time gain inside EBIT comes out (E79)", str(a))


def test_E130_charge_quarters_from_ytd_and_fy():
    """sec_edgar: a charge filed only as 6M/9M YTD (GILD 2026) gets its quarters, and a fiscal Q4 is FY - 9M."""
    from sources import sec_edgar as S

    def e(start, end, val, fp="Q2", form="10-Q"):
        return {"start": start, "end": end, "val": val, "fy": int(end[:4]), "fp": fp, "form": form, "filed": end[:8] + "28"}
    tag = S.ACQUIRED_IPRD_TAGS[-1]
    es = [e("2025-01-01", "2025-03-31", 253, "Q1"), e("2025-01-01", "2025-06-30", 315), e("2025-04-01", "2025-06-30", 61),
          e("2025-01-01", "2025-09-30", 485, "Q3"), e("2025-07-01", "2025-09-30", 170, "Q3"),
          e("2025-01-01", "2025-12-31", 1024, "FY", "10-K"),
          e("2026-01-01", "2026-03-31", 107, "Q1"), e("2026-01-01", "2026-06-30", 12150), e("2026-01-01", "2026-09-30", 12168, "Q3")]
    x = S._Xbrl({"us-gaap": {tag: {"units": {"USD": es}}}})
    q = S._ytd_quarters(x, tag, S.USD)
    want = {"2026-09-30": 18, "2026-06-30": 12043, "2026-03-31": 107, "2025-12-31": 539, "2025-09-30": 170,
            "2025-06-30": 61, "2025-03-31": 253}
    check(all(q.get(d) == v for d, v in want.items()), "YTD-only quarters and FY - 9M Q4 derived", str(q))


def _q(last_m, prior_m, last="2026-09-30", prior="2025-09-30", **kw):
    rq = {prior: 100.0, "2026-03-31": 100.0, "2026-06-30": 100.0, last: 100.0}
    oq = {prior: prior_m, "2026-03-31": 5.0, "2026-06-30": 5.0, last: last_m}
    return _ff(revenue_quarters=rq, operating_income_quarters=oq, **kw)


def test_E130_trend_weight_formula():
    for last, prior, want in ((5.0, 4.0, 0.5), (7.0, 4.0, 1.0), (4.5, 5.0, 0.0), (4.0, 4.0, 0.0),
                              (0.5, -3.5, 0.5), (-8.0, -8.55, 0.0), (1.0, -5.0, 1.0), (0.25, 0.0, 0.03125)):
        t = E.trend_weight(_q(last, prior))
        check(abs(t.w - want) < 1e-12, f"w(last {last}%, year-ago {prior}%) = clamp(d/2) x clamp(m/1pt)",
              f"{t.w} vs {want}")
        check(abs(t.d_pts - (last - prior)) < 1e-9, f"d = {last - prior:+.2f} pt", str(t.d_pts))
    t = E.trend_weight(_q(5.0, 1.0, impairment_quarters={"2025-09-30": 3.0}))
    check(abs(t.d_pts - 1.0) < 1e-9 and abs(t.w - 0.5) < 1e-12,
          "the year-ago quarter's impairment is stripped before the comparison", f"{t.d_pts} {t.w}")
    t = E.trend_weight(_ff())
    check(t.w == 0.0 and t.reason == "no_quarters", "no quarters: w 0, reason no_quarters", str(t))
    t = E.trend_weight(_ff(revenue_quarters={"2026-09-30": 100.0}, operating_income_quarters={"2026-09-30": 9.0}))
    check(t.w == 0.0 and t.reason == "no_year_ago", "no year-ago quarter: w 0, reason no_year_ago", str(t))


def test_E130_scoring_oi_is_the_weighted_blend():
    for t in ("ELV", "UNH", "GILD", "AMCX"):
        f = _facts(t)
        ct = E._company_type(f)
        ttm = E.returns_oi(f, f.operating_income, f.revenue)
        norm = E.valuation_oi(f, ct)
        for w in (0.0, 0.3, 0.75, 1.0):
            got = _with_w(w, lambda: E.scoring_oi(f, ct))
            want = ttm + w * (norm - ttm)
            check(abs(got - want) < 1.0, f"{t}: scoring EBIT = TTM + {w} x (normal - TTM)", f"{got} vs {want}")


def _newest(t, m_pts):
    """Fixture t with its newest quarter's operating income set so its adjusted margin is m_pts."""
    raw = _raw(t)
    f = _facts(t)
    last = max(d for d in raw["operating_income_quarters"] if raw["revenue_quarters"].get(d))
    oq = dict(raw["operating_income_quarters"])
    add = one_time.quarter_addbacks(f).get(last, 0.0)
    oq[last] = m_pts / 100 * raw["revenue_quarters"][last] - add
    return oq


def test_E130_elv_does_not_flip_on_a_tenth_of_a_point():
    f = _facts("ELV")
    last, prior = _pair(f)
    base = _adj(f, prior) * 100
    lo, hi = _value("ELV", operating_income_quarters=_newest("ELV", base - 0.09)), \
        _value("ELV", operating_income_quarters=_newest("ELV", base + 0.09))
    check(lo.recommendation == hi.recommendation, "ELV +-0.09 pt around its year-ago quarter: one rating",
          f"{lo.recommendation} / {hi.recommendation}")
    check(abs((hi.composite or 0) - (lo.composite or 0)) <= 0.1 and abs((hi.E_econ or 0) - (lo.E_econ or 0)) <= 0.25,
          "ELV +-0.09 pt: composite and Economics barely move", f"{lo.composite}/{hi.composite} {lo.E_econ}/{hi.E_econ}")
    # E135: ELV is seasonal, so its base is the median of its Q3s (3.2%), not Q3 2025 alone: w 0 both sides (K4: 0.045)
    check(hi.key_metrics["roic_trend_w"] <= 0.05, "ELV +0.09 pt: w <= 0.05", str(hi.key_metrics["roic_trend_w"]))


def test_E130_amcx_loss_quarter_gets_no_uplift():
    raw = _raw("AMCX")
    oq, rq = dict(raw["operating_income_quarters"]), dict(raw["revenue_quarters"])
    rq["2026-12-31"] = rq["2025-12-31"]
    oq["2026-12-31"] = -0.080 * rq["2026-12-31"]
    now = _value("AMCX")
    v = _value("AMCX", operating_income_quarters=oq, revenue_quarters=rq)
    km = v.key_metrics
    check(km["roic_trend_w"] == 0.0, "AMCX next quarter at -8.0%: w = 0 (a loss is never up)", str(km["roic_trend_w"]))
    check(v.E_econ == now.E_econ and abs(v.anchor_value - now.anchor_value) < 0.01,
          "AMCX: Economics and FV unchanged by the loss quarter", f"{now.E_econ}->{v.E_econ} {now.anchor_value}->{v.anchor_value}")


def test_E130_abbv_up_is_not_last_years_iprd():
    """E134: the year-ago quarter takes its share of its own trailing year's add-back. ABBV's 2025 IPR&D is
    within 3x its median for that year (run-rate under the TTM rule), so the guard (E135) carries the case:
    the base is the median of the 4 quarters before, above the year-ago quarter's 12-14%."""
    f = _facts("ABBV")
    last, prior = _pair(f)
    check(abs(one_time.quarter_addbacks(f).get(prior, 0.0) - one_time.window_addbacks(f, prior).get(prior, 0.0)) < 1.0,
          "ABBV's year-ago quarter is adjusted on its own trailing year", prior)
    t = E.trend_weight(f)
    filed = f.operating_income_quarters[prior] / f.revenue_quarters[prior]
    filed_d = (f.operating_income_quarters[last] / f.revenue_quarters[last] - filed) * 100
    check(t.m_base > t.m_prior + 0.05 and t.d_pts < filed_d - 2.0,
          "ABBV: d is read on the guarded base, not the depressed Q3 2025", f"{t.d_pts:.2f} vs filed {filed_d:.2f}")


def test_E130_gild_compares_clean_quarters():
    f = _facts("GILD")
    last, prior = _pair(f)
    t = E.trend_weight(f)
    check(0.40 < _adj(f, last) < 0.45 and 0.40 < _adj(f, prior) < 0.45,
          "GILD: Q3 2026 and Q3 2025 both read at their clean ~42% margin", f"{_adj(f, last):.4f} {_adj(f, prior):.4f}")
    q2 = "2026-06-30"
    check(_adj(f, q2) > f.operating_income_quarters[q2] / f.revenue_quarters[q2] + 0.2,
          "GILD Q2 2026 (filed only as 6M YTD) gets its IPR&D add-back", f"{_adj(f, q2):.4f}")
    check(t.w_trend == 0.0 and t.w_level >= 0.99 and _value("GILD").key_metrics["roic_scoring_basis"] == "normal",
          "GILD: clean Q3 2026 below clean Q3 2025 (no trend), but above its normal (E135 level): scored on the normal",
          f"{t.d_pts:.2f} {t.w_trend} {t.w_level}")


def test_E130_unh_keeps_its_uplift():
    """E135: UNH's Q3 2026 (5.8%) is above Q3 2025 but below the median of the 4 quarters before it (the
    H1 2026 rebound, 8.1% and 7.1%) and at its TTM: neither test sees a climb to its 8.3% normal."""
    t = E.trend_weight(_facts("UNH"))
    check(abs(t.w - max(t.w_trend, t.w_level)) < 1e-12 and t.w < 0.5 and t.m_base > t.m_prior,
          "UNH: w = max(trend, level) on the guarded base, below 0.5", f"{t.d_pts:.2f} {t.w:.3f} base {t.m_base:.4f}")


def test_E130_flag_names_w_and_d_in_thai():
    v = _value("ELV")
    fl = [x for x in v.flags if "w = " in x and "d = " in x]
    check(fl and any("ไตรมาส" in x for x in fl), "ELV: the trend flag (Thai) names w and d", str(fl or v.flags[:3]))


# --- E133 (N4): no quarterly data reads as such ---

def test_E133_no_quarters_flag():
    v = _value("NVO")
    check(any("ไม่มีข้อมูลรายไตรมาส ให้คะแนนจาก TTM" in x for x in v.flags), "NVO (20-F): no-quarters flag",
          str([x for x in v.flags if "ROIC" in x or "ไตรมาส" in x][:3]))
    check(not any("not above the same quarter" in x or "ไม่สูงกว่าไตรมาสเดียวกัน" in x for x in v.flags),
          "NVO: no 'newest quarter is not above' text")
    check(v.key_metrics["roic_trend_w"] == 0.0, "NVO: w 0")
    raw = _raw("NVO")
    hi = _value("NVO", operating_income=0.60 * raw["revenue"])      # TTM above its normal (ASML/TSM case)
    check(any("ไม่มีข้อมูลรายไตรมาส ให้คะแนนจาก TTM" in x for x in hi.flags),
          "a no-quarters filer whose TTM is its normal still says so", str([x for x in hi.flags if "ROIC" in x][:2]))


# --- E131 (N2): coverage, Kd and WACC read the DCF's margin, not the trend weight ---

def _dip_quarters(t, m):
    """t at TTM margin m with its newest 4 quarters at m and no quarter charges."""
    raw = _raw(t)
    over = _margin(t, m, clean=True)
    oq, rq = dict(raw["operating_income_quarters"]), raw["revenue_quarters"]
    for d in sorted(oq)[-4:]:
        oq[d] = m * rq[d]
    over["operating_income_quarters"] = oq
    over.update({k: {} for k in QCH})
    return over


def test_E131_fv_and_wacc_do_not_move_with_the_trend_weight():
    cases = [("ABBV", _dip_quarters("ABBV", 0.02)), ("AMCX", {}), ("ELV", {}), ("GILD", {}), ("UNH", {})]
    for t, over in cases:
        a = _with_w(0.0, lambda: _value(t, **over))
        b = _with_w(1.0, lambda: _value(t, **over))
        check(abs(a.anchor_value - b.anchor_value) < 0.01, f"{t}: FV the same at w 0 and w 1",
              f"{a.anchor_value} vs {b.anchor_value}")
        check(a.key_metrics["wacc_pct"] == b.key_metrics["wacc_pct"] and a.key_metrics["kd_coverage_x"] == b.key_metrics["kd_coverage_x"],
              f"{t}: WACC and coverage the same at w 0 and w 1",
              f"{a.key_metrics['wacc_pct']}/{b.key_metrics['wacc_pct']} {a.key_metrics['kd_coverage_x']}/{b.key_metrics['kd_coverage_x']}")


def test_E131_coverage_reads_the_dcf_normal():
    v = _value("ABBV", **_dip_quarters("ABBV", 0.02))
    f = _facts("ABBV", **_dip_quarters("ABBV", 0.02))
    want = E.valuation_oi(f, E._company_type(f)) / f.interest_expense
    check(abs(v.key_metrics["kd_coverage_x"] - want) < 0.02 and v.key_metrics["kd_coverage_x"] > 5,
          "ABBV +2% every quarter: coverage on the DCF's normal (6.9x), not 0.44x",
          f"{v.key_metrics['kd_coverage_x']} vs {want:.2f}")


# --- E132 (N3): the reverse DCF's terminal margin is the E128 blend ---

def _blend(today, own, ind):
    w = min(1.0, max(0.0, ((own if own is not None else 0.0) - 0.03) / 0.04))
    ownp = max(today, own if own is not None else today)
    stage = max(today, min(ind, 0.10)) if ind and ind > 0 else ownp
    return (1 - w) * stage + w * ownp


def test_E132_reverse_dcf_terminal_margin_is_the_blend():
    for ind in (None, 0.03, 0.05, 0.07, 0.10, 0.25, 0.40):
        ceil = max(E.TERMINAL_MARGIN_CAP, 2 * ind) if ind else E.TERMINAL_MARGIN_CAP
        for own in (None, 0.02, 0.04, 0.0522, 0.06, 0.08, 0.30):
            for cur in (0.01, 0.0299, 0.0301, 0.045, 0.09, 0.2, 0.45, 0.7):
                got = E.terminal_margin("X", cur * 100.0, 100.0, industry_margin=ind, own_margin=own)[0]
                want = max(E.TERMINAL_MARGIN_FLOOR, min(ceil, _blend(cur, own, ind)))
                check(abs(got - want) < 1e-12, f"RevDCF terminal margin(cur {cur}, own {own}, ind {ind}) = clamped blend",
                      f"{got:.5f} vs {want:.5f}")


def test_E132_no_jump_where_the_industry_is_below_5pct():
    rows = [E.terminal_margin("X", c / 10000 * 100.0, 100.0, industry_margin=0.03, own_margin=own)[0]
            for own in (0.0522, 0.02) for c in range(280, 321)]
    steps = [abs(b - a) for a, b in zip(rows, rows[1:])]
    check(max(steps) < 0.0005, "ind 3%: terminal margin moves <= 0.05 pt per 0.01 pt of today's margin",
          f"max step {max(steps)*100:.3f} pt")


# --- continuity: the trend weight and the latest margin, swept ---

def _sweep_rows(t, pts, of):
    rows = []
    for x in pts:
        v = _value(t, operating_income_quarters=of(x))
        rows.append((x, v.anchor_value, v.composite, v.E_econ, v.recommendation, v.key_metrics["roic_trend_w"]))
    return rows


def _check_smooth(t, label, rows):
    fv = {round(r[1], 2) for r in rows}
    check(len(fv) == 1, f"{t} {label}: FV does not move with the trend", str(sorted(fv)[:4]))
    for a, b in zip(rows, rows[1:]):
        check(abs((b[2] or 0) - (a[2] or 0)) <= 0.31, f"{t} {label} {a[0]:+.2f}->{b[0]:+.2f}: composite moves <= one band",
              f"{a[2]} -> {b[2]}")
        check(b[5] >= a[5] - 1e-12, f"{t} {label}: w non-decreasing", f"{a[5]} -> {b[5]}")
        check((b[2] or 0) >= (a[2] or 0) - 1e-9 and RANK.get(b[4], 9) >= RANK.get(a[4], 9),
              f"{t} {label} {a[0]:+.2f}->{b[0]:+.2f}: composite and rating never fall as the quarter improves",
              f"{a[2]} {a[4]} -> {b[2]} {b[4]}")


def test_continuity_sweep_d():
    for t in ("ELV", "ABBV", "GILD", "AMCX"):
        f = _facts(t)
        last, prior = _pair(f)
        base = _adj(f, prior) * 100
        if base < 1.0:          # AMCX: a loss year-ago quarter; sweep d above a 1% floor instead
            base = 1.0 - (-3.0)
        rows = _sweep_rows(t, [-3 + 0.25 * i for i in range(25)], lambda d, t=t, base=base: _newest(t, base + d))
        _check_smooth(t, "d -3..+3 pt", rows)


def test_continuity_sweep_latest_margin():
    for t in ("ELV", "ABBV", "GILD", "AMCX"):
        raw = _raw(t)
        f = _facts(t)
        last, prior = _pair(f)
        def of(m, t=t, raw=raw, prior=prior):
            oq = _newest(t, m)
            oq[prior] = (m - 3.0) / 100 * raw["revenue_quarters"][prior] - one_time.quarter_addbacks(f).get(prior, 0.0)
            return oq
        rows = _sweep_rows(t, [-2 + 0.25 * i for i in range(21)], of)
        _check_smooth(t, "latest -2..+3%", rows)


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k4 PASSED")
