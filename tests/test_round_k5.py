"""test_round_k5: the K4-verify findings V1-V6 (E134-E137). Fixtures tests/fixtures/round_k2, round_k3,
round_k4 and round_k5 (HOG, BIIB, F, LYV, MU: cached companyfacts, nominal P/B 3 price)."""
import copy
import json
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import one_time                                # noqa: E402
from domain.facts import FinancialFacts                   # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests import test_round_k4 as K4                      # noqa: E402

FIX5 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "round_k5")
RANK = E._RECO_RANK


def _raw(t):
    p = os.path.join(FIX5, t + ".json")
    return json.load(open(p)) if os.path.exists(p) else K4._raw(t)


def _facts(t, **over):
    d = _raw(t)
    d.update(over)
    ff = FinancialFacts(**{k: v for k, v in d.items() if k in K4.FIELDS})
    ff.flags = []
    one_time.normalize_operating_income(ff)
    return ff


def _value(t, **over):
    return E.DeepV82Engine().evaluate(_facts(t, **over), rf=0.045)


def _ff(**kw):
    f = FinancialFacts("ZZZ")
    for k, v in kw.items():
        setattr(f, k, v)
    return f


Q8 = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def _adj(f, d):
    return (f.operating_income_quarters[d] + one_time.quarter_addbacks(f).get(d, 0.0)) / f.revenue_quarters[d]


# --- E134 (V1): a quarter's add-back is its share of its trailing year's add-back ---

def test_E134_quarter_takes_its_share_of_the_ttm_addback():
    rq = {d: 100.0 for d in Q8}
    oq = {d: 10.0 for d in Q8}
    oq["2026-06-30"] = -50.0
    f = _ff(revenue_quarters=rq, operating_income_quarters=oq, impairment_quarters={"2026-06-30": 60.0})
    a = one_time.quarter_addbacks(f)
    check(abs(a.get("2026-06-30", 0) - 60.0) < 1e-9,
          "a $60 charge on a $100 quarter is added back in full: the cap is 25% of the trailing year's $400 (K4: $25)", str(a))
    f = _ff(revenue_quarters=rq, operating_income_quarters=oq, impairment_quarters={"2026-06-30": 150.0})
    a = one_time.quarter_addbacks(f)
    check(abs(a.get("2026-06-30", 0) - 100.0) < 1e-9, "the trailing year's add-back stops at 25% of its revenue", str(a))
    f = _ff(revenue_quarters=rq, operating_income_quarters=oq,
            impairment_quarters={"2026-03-31": 90.0, "2026-06-30": 30.0, "2026-09-30": 0.0})
    a = one_time.quarter_addbacks(f)
    w = {d: a.get(d, 0) for d in ("2026-03-31", "2026-06-30", "2026-09-30")}
    check(abs(sum(w.values()) - 100.0) < 1e-9 and abs(w["2026-03-31"] - 75.0) < 1e-9 and abs(w["2026-06-30"] - 25.0) < 1e-9,
          "the capped year is allocated in proportion to each quarter's charge (90:30 of $100)", str(w))


def test_E134_recurring_spike_allocated_to_the_spike_quarter():
    ann = [["2025-12-31", 400.0], ["2024-12-31", 400.0], ["2023-12-31", 400.0], ["2022-12-31", 400.0]]
    rq = {d: 100.0 for d in Q8}
    f = _ff(revenue_quarters=rq, operating_income_quarters={d: 10.0 for d in Q8}, revenue_annuals_dated=ann,
            restructuring_annuals_dated=[[d, 8.0] for d, _ in ann],
            restructuring_quarters={"2025-12-31": 2.0, "2026-03-31": 2.0, "2026-06-30": 60.0, "2026-09-30": 2.0})
    a = one_time.quarter_addbacks(f)
    year = 66.0 - 3 * 0.02 * 400.0                               # the TTM rule on the year: excess over 3x the 2% median
    check(abs(sum(a.get(d, 0) for d in ("2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30")) - year) < 1e-9
          and abs(a.get("2026-06-30", 0) - year) < 1e-9,
          "a recurring series: the year's excess (E126) goes to the quarter that spiked", str(a))


def test_E134_gild_window_sums_to_the_ttm_addback():
    f = _facts("GILD")
    last = max(f.revenue_quarters)
    win = one_time.window_addbacks(f, last)
    check(abs(sum(win.values()) - f.one_time_addback) < 0.01 * f.one_time_addback,
          "GILD: the TTM window's quarter add-backs sum to the TTM add-back ($7.75B)",
          f"{sum(win.values())/1e9:.2f}B vs {f.one_time_addback/1e9:.2f}B")
    check(_adj(f, "2026-06-30") > -0.50, "GILD Q2 2026 no longer reads -108% adjusted", f"{_adj(f, '2026-06-30'):.4f}")


def test_E134_year_ago_quarter_in_its_own_window():
    rq = {d: 100.0 for d in Q8}
    oq = {d: 10.0 for d in Q8}
    oq["2025-09-30"] = -50.0
    f = _ff(revenue_quarters=rq, operating_income_quarters=oq, impairment_quarters={"2025-09-30": 60.0})
    a = one_time.quarter_addbacks(f)
    check(abs(a.get("2025-09-30", 0) - 60.0) < 1e-9, "the year-ago quarter: its share of its own trailing year", str(a))


# --- E135 (V2, V4): a level test beside the trend; the trend's base guarded by the 4 quarters before ---

def _level_case(newest, ttm_m=0.05, norm_m=0.10, prior=0.06, between=(0.05, 0.05, 0.05)):
    rq = {d: 100.0 for d in Q8}
    oq = {"2025-03-31": 5.0, "2025-06-30": 5.0, "2025-09-30": prior * 100, "2025-12-31": between[0] * 100,
          "2026-03-31": between[1] * 100, "2026-06-30": between[2] * 100, "2026-09-30": newest * 100}
    f = _ff(revenue_quarters=rq, operating_income_quarters=oq, revenue=400.0, operating_income=ttm_m * 400.0)
    orig = E.valuation_oi
    E.valuation_oi = lambda f, ctype, oi=None: norm_m * 400.0
    try:
        return E.trend_weight(f, E.CompanyType.STANDARD)
    finally:
        E.valuation_oi = orig


def test_E135_level_weight_formula():
    # E139 (round K6): the level's TTM is the window of the quarters (3 at 5% + the newest), not the TTM field
    for newest in (0.05, 0.06, 0.075, 0.10, 0.12):
        m_win = (0.15 + newest) / 4
        want = min(1.0, max(0.0, (newest - m_win) / (0.10 - m_win)))
        t = _level_case(newest)
        check(abs(t.w_level - want) < 1e-9 and abs(t.w - max(t.w_trend, want)) < 1e-9,
              f"newest {newest:.1%}, window TTM {m_win:.2%}, normal 10%: w_level {want:.3f}, w = max(trend, level)",
              f"{t.w_level} {t.w}")
    t = _level_case(0.10, ttm_m=0.12, norm_m=0.10)
    check(t.level is None and t.w_level == 0.0, "normal <= TTM: no level", str(t.level))
    t = _level_case(-0.01, ttm_m=-0.05, norm_m=0.10, prior=-0.08, between=(-0.06, -0.06, -0.06))
    check(t.w == 0.0, "a loss quarter is never up, even above the TTM", str(t.w))


def test_E135_trend_base_is_guarded_by_the_four_quarters_before():
    t = _level_case(0.05, ttm_m=0.05, norm_m=0.05, prior=-0.70, between=(0.05, 0.05, 0.05))
    check(abs(t.m_base - 0.05) < 1e-12 and t.w == 0.0,
          "a year-ago quarter at -70% (an untagged one-off) gives no lift to a flat 5% quarter (K4: w 1)", f"{t.m_base} {t.w}")
    t = _level_case(0.08, ttm_m=0.08, norm_m=0.08, prior=0.05, between=(0.05, 0.05, 0.05))
    check(abs(t.w_trend - 1.0) < 1e-12, "a real 3 pt rise over the base still gives full lift", str(t.w_trend))


def _next_quarter(f, m):
    """The verifier's projection: the next quarter at year-ago revenue and margin m; the TTM rolls."""
    oq, rq = dict(f.operating_income_quarters), dict(f.revenue_quarters)
    add = one_time.quarter_addbacks(f)
    ds = sorted(d for d in oq if oq.get(d) is not None and rq.get(d))
    base = ds[-4]
    nd = (date.fromisoformat(base) + timedelta(days=365)).isoformat()
    rq[nd], oq[nd] = rq[base], m * rq[base]
    f2 = copy.copy(f)
    f2.operating_income_quarters, f2.revenue_quarters = oq, rq
    f2.revenue = sum(rq[d] for d in ds[-3:]) + rq[nd]
    f2.operating_income = sum(oq[d] + add.get(d, 0) for d in ds[-3:]) + oq[nd]
    return f2, ds


def test_E135_hog_biib_f_no_lift_on_a_flat_next_quarter():
    for t in ("HOG", "BIIB", "F"):
        f = _facts(t)
        ct = E._classified(f)[0]
        ds = sorted(d for d in f.operating_income_quarters if f.revenue_quarters.get(d))
        worst = min(_adj(f, d) for d in ds[-3:])
        f2, _ = _next_quarter(f, worst)
        # E140 (round K6): seasonality is a strength s, so "flat" is the base the blend gives the new quarter
        # (HOG's Q4s run ~16 pt below its other quarters in clean years: a 2% Q4 is above its season)
        flat = E.trend_weight(f2, ct).m_base
        f2, _ = _next_quarter(f, min(worst, flat))
        w = E.trend_weight(f2, ct).w
        check(w < 0.5, f"{t}: the next quarter flat at min(worst 2026 margin {worst:.2%}, its base {flat:.2%}) gets w < 0.5 "
              "(K4: w 1)", f"{w:.2f}")


def test_E135_gild_scored_near_its_normal():
    f = _facts("GILD")
    t = E.trend_weight(f)
    v = _value("GILD")
    check(t.w_level >= 0.99 and t.w >= 0.99, "GILD: newest clean quarter (42%) at or above its 36% normal: w ~1",
          f"{t.w_level:.2f} {t.w:.2f}")
    check(v.key_metrics["roic_scoring_basis"] == "normal", "GILD: Economics scored on the normal", v.key_metrics["roic_scoring_basis"])
    fv0 = K4._with_w(0.0, lambda: _value("GILD").anchor_value)
    check(abs(v.anchor_value - fv0) < 0.01, "GILD: FV does not move with w", f"{v.anchor_value} vs {fv0}")


def test_E135_seasonal_filers_compare_same_quarter():
    # E140 (round K6): seasonality is a strength s in [0, 1] (seasonal_strength), not a switch
    for t, lo, hi in (("ELV", 0.85, 1.0), ("LYV", 0.85, 1.0), ("GILD", 0.0, 0.2), ("UNH", 0.0, 0.2), ("HOG", 0.3, 0.7),
                      ("BIIB", 0.3, 0.7), ("F", 0.3, 0.7)):
        f = _facts(t)
        oq, rq = f.operating_income_quarters, f.revenue_quarters
        ds = sorted(d for d in oq if oq.get(d) is not None and rq.get(d))
        adj = {d: _adj(f, d) for d in ds}
        s = E.seasonal_strength(adj, ds)
        check(lo <= s <= hi, f"{t}: seasonal strength in [{lo}, {hi}]", f"{s:.3f}")
    t = E.trend_weight(_facts("LYV"))
    check(t.season > 0.85 and t.w < 0.1, "LYV: its concert-season Q3 (8.8%) vs a 3.2% TTM is not a recovery (level blended at s)",
          f"{t.season:.2f} {t.w:.2f} level {t.level}")
    t = E.trend_weight(_facts("ELV"))
    check(t.season > 0.85 and t.w < 0.05, "ELV: Q3 2026 below Q3 2025, seasonal: w ~0", f"{t.w:.3f}")


def test_E135_flag_names_level_and_base():
    v = _value("GILD")
    fl = [x for x in v.flags if "w = " in x and "level = " in x and "มัธยฐาน 4 ไตรมาส" in x]
    check(fl, "GILD: the trend flag names the level test", str([x for x in v.flags if "w = " in x][:1]))


# --- E136 (V3): the reverse DCF's margin is shown, not a blend it does not use ---

def test_E136_revdcf_shows_the_margin_it_runs_on():
    for t in ("ELV", "GILD", "UNH", "ABBV", "MELI", "AMCX", "MU", "VTRS"):
        v = _value(t)
        km = v.key_metrics
        f = _facts(t)
        if not km.get("dcf_margin_target_pct") or not f.operating_income or f.operating_income <= 0:
            continue                    # a loss-making TTM: the non-ginzu reverse DCF reads terminal_margin()
        check(abs((km.get("terminal_margin_pct") or 0) - km["dcf_margin_target_pct"]) < 0.051,
              f"{t}: RevDCF terminal margin = the DCF's target margin", f"{km.get('terminal_margin_pct')} vs {km['dcf_margin_target_pct']}")
        check(not any("terminal margin CAPPED" in x or "terminal margin FLOORED" in x for x in v.flags),
              f"{t}: no CAPPED/FLOORED flag on the ginzu path", str([x for x in v.flags if "terminal margin" in x][:1]))
    elv = _value("ELV").key_metrics
    check(abs(elv["terminal_margin_pct"] - elv["dcf_margin_target_pct"]) < 0.051, "ELV shows its DCF target margin",
          f"{elv['terminal_margin_pct']} vs {elv['dcf_margin_target_pct']}")


def test_E136_young_path_keeps_terminal_margin():
    from types import SimpleNamespace as NS
    f = _facts("KTOS")
    want = E.terminal_margin("KTOS", f.operating_income, f.revenue, industry_margin=getattr(f, "industry_margin", None),
                             own_margin=E._normal_margin(f))
    seen = []
    orig = E.young_dcf.evaluate
    E.young_dcf.evaluate = lambda ff, **k: seen.append(k["target_margin"])
    try:
        pi = E._PricedIn(tmargin=0.10, tm_label="ginzu", tm_anchored=True, rdcf={}, young=want)
        cap = NS(wacc=0.09, ic=1e9, debt_eff=0.0, tax=0.21, wacc_term=0.08)
        gr = NS(g_stable=0.03, roic_term=0.1)
        E._young_company_anchor(f, cap, 0.0, gr, 0.0, pi)
    finally:
        E.young_dcf.evaluate = orig
    check(seen and abs(seen[0] - want[0]) < 1e-12 and abs(want[0] - 0.10) > 0.005,
          "the young path values on terminal_margin(), not the ginzu reverse DCF's margin", f"{seen} vs {want[0]}")


# --- E135: a seasonal filer's base is the same quarter in the years before ---

def test_E135_seasonal_base_is_the_median_of_the_same_quarter():
    off = {3: 2.0, 6: 1.0, 9: -1.0, 12: -2.0}
    ds = [f"{y}-{m:02d}-{30 if m in (6, 9) else 31}" for y in range(2022, 2027) for m in (3, 6, 9, 12)][:-1]
    oq = {d: 5.0 + off[int(d[5:7])] for d in ds}
    oq["2025-09-30"] = 5.0 - 2.5                                    # a weak year-ago Q3, inside the seasonal pattern
    f = _ff(revenue_quarters={d: 100.0 for d in ds}, operating_income_quarters=oq, revenue=400.0, operating_income=20.0)
    orig = E.valuation_oi
    E.valuation_oi = lambda f, ctype, oi=None: 20.0
    try:
        t = E.trend_weight(f, E.CompanyType.STANDARD)
    finally:
        E.valuation_oi = orig
    check(t.season > 0.8 and t.m_base > 0.04 * t.season and t.w < 0.1,
          "seasonal: Q3 2026 at its usual 4% vs a weak 2.5% Q3 2025 is not a recovery (base ~ the median of the Q3s)",
          f"{t.season} {t.m_base} {t.w}")


# --- E137 (V5, V6): the quarter-charge extraction, run from raw companyfacts ---

def _e(start, end, val, fp, form="10-Q"):
    return {"start": start, "end": end, "val": val, "fy": int(end[:4]), "fp": fp, "form": form, "filed": end[:8] + "28",
            "accn": "x"}


def _cf():
    q = [("2024-01-01", "2024-03-31", "Q1"), ("2024-04-01", "2024-06-30", "Q2"), ("2024-07-01", "2024-09-30", "Q3"),
         ("2025-01-01", "2025-03-31", "Q1"), ("2025-04-01", "2025-06-30", "Q2"), ("2025-07-01", "2025-09-30", "Q3"),
         ("2026-01-01", "2026-03-31", "Q1"), ("2026-04-01", "2026-06-30", "Q2"), ("2026-07-01", "2026-09-30", "Q3")]
    rev, oi = [], []
    for s, e, fp in q:
        rev.append(_e(s, e, 1000, fp))
        oi.append(_e(s, e, 100, fp))
    for y in (2024, 2025):
        rev.append(_e(f"{y}-01-01", f"{y}-12-31", 4000, "FY", "10-K"))
        oi.append(_e(f"{y}-01-01", f"{y}-12-31", 400, "FY", "10-K"))
    imp = [  # 2026: 6M and 9M only (Q2 = 6M - Q1); 2025: 9M and FY only (V6: no earlier YTD); Q4 2024 = FY - 9M
        _e("2026-01-01", "2026-03-31", 10, "Q1"), _e("2026-01-01", "2026-06-30", 210, "Q2"), _e("2026-01-01", "2026-09-30", 230, "Q3"),
        _e("2025-01-01", "2025-09-30", 300, "Q3"), _e("2025-01-01", "2025-12-31", 300, "FY", "10-K"),
        _e("2024-01-01", "2024-09-30", 0, "Q3"), _e("2024-01-01", "2024-12-31", 50, "FY", "10-K")]
    rst = [_e("2025-01-01", "2025-03-31", 20, "Q1"), _e("2025-01-01", "2025-09-30", 80, "Q3"),     # 9M, Q1 reported, no 6M
           _e("2025-07-01", "2025-09-30", 40, "Q3")]                                             # Q3 reported: Q2 pinned = 20
    usd = lambda xs: {"units": {"USD": xs}}
    return {"cik": 1, "entityName": "Z", "facts": {"us-gaap": {
        "Revenues": usd(rev), "OperatingIncomeLoss": usd(oi),
        "ImpairmentOfIntangibleAssetsExcludingGoodwill": usd(imp), "RestructuringCharges": usd(rst)}}}


def test_E137_quarter_charges_from_raw_companyfacts():
    from pipeline import normalize
    ff = normalize.build("ZZZ", _cf())
    imp, rst = ff.impairment_quarters or {}, ff.restructuring_quarters or {}
    check(abs(imp.get("2026-06-30", 0) - 200) < 1e-6, "Q2 2026 = 6M - Q1 (a YTD-only quarter)", str(imp))
    check(abs(imp.get("2024-12-31", 0) - 50) < 1e-6, "Q4 2024 = FY - 9M", str(imp))
    sp = [imp.get(d, 0) for d in ("2025-03-31", "2025-06-30", "2025-09-30")]
    check(all(abs(x - 100) < 1e-6 for x in sp) and abs(imp.get("2025-12-31", 0)) < 1e-6,
          "a 9M with no earlier YTD (ABBV's $847M) is spread over its unpinned quarters by revenue; FY - 9M Q4 = 0", str(imp))
    check(abs(rst.get("2025-06-30", 0) - 20) < 1e-6 and abs(rst.get("2025-03-31", 0) - 20) < 1e-6
          and abs(rst.get("2025-09-30", 0) - 40) < 1e-6,
          "9M with Q1 and Q3 reported: Q2 is pinned by differencing (80 - 20 - 40)", str(rst))
    t = E.trend_weight(ff)
    check(t.reason == "ok", "the raw fixture runs through the trend test", t.reason)


# --- continuity with the level test: newest margin swept, FV fixed, flips one way ---

def test_continuity_sweep_newest_margin_level():
    for t in ("GILD", "ELV", "UNH", "HOG"):
        f = _facts(t)
        ds = sorted(d for d in f.operating_income_quarters if f.revenue_quarters.get(d))
        last, raw = ds[-1], _raw(t)
        add = one_time.quarter_addbacks(f).get(last, 0.0)
        m0 = _adj(f, last) * 100
        rows = []
        for i in range(25):
            m = m0 - 3 + 0.25 * i
            oq = dict(raw["operating_income_quarters"])
            oq[last] = m / 100 * raw["revenue_quarters"][last] - add
            v = _value(t, operating_income_quarters=oq)
            rows.append((m, v.anchor_value, v.P, v.E_econ, v.recommendation, v.key_metrics["roic_trend_w"]))
        K4._check_smooth(t, "newest -3..+3 pt (level)", rows)


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k5 PASSED")
