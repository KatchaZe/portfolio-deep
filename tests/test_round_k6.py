"""test_round_k6: the K5-verify findings N1-N7 and the negative-ROIC decision (E138-E144). Fixtures
tests/fixtures/round_k2..round_k6 (round_k6: PEP, ACHC, CMCSA, DRS, HIMS: cached companyfacts, nominal P/B 3 price)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import one_time                                # noqa: E402
from domain.facts import FinancialFacts                   # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests import test_round_k4 as K4                      # noqa: E402
from tests import test_round_k5 as K5                      # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FIX6 = os.path.join(HERE, "fixtures", "round_k6")
FIXDIRS = [os.path.join(HERE, "fixtures", d) for d in ("round_k2", "round_k3", "round_k4", "round_k5", "round_k6")]
RANK = E._RECO_RANK
_STRENGTH = E.seasonal_strength          # the strength as shipped (audit2 A31 X3 patches the module's)


def _raw(t):
    p = os.path.join(FIX6, t + ".json")
    return json.load(open(p)) if os.path.exists(p) else K5._raw(t)


def _facts(t, **over):
    d = _raw(t)
    d.update(over)
    ff = FinancialFacts(**{k: v for k, v in d.items() if k in K4.FIELDS})
    ff.flags = []
    one_time.normalize_operating_income(ff)
    return ff


def _value(t, **over):
    return E.DeepV82Engine().evaluate(_facts(t, **over), rf=0.045)


_e = K5._e
_usd = lambda xs: {"units": {"USD": xs}}
QS = [("-01-01", "-03-31", "Q1"), ("-04-01", "-06-30", "Q2"), ("-07-01", "-09-30", "Q3")]


def _cf(charges, years=(2024, 2025, 2026)):
    """Raw companyfacts: revenue 1000 / OI 100 a quarter (Q4 = FY - 9M), and `charges` {tag: [entries]}."""
    rev, oi = [], []
    for y in years:
        for s, e, fp in QS:
            rev.append(_e(f"{y}{s}", f"{y}{e}", 1000, fp))
            oi.append(_e(f"{y}{s}", f"{y}{e}", 100, fp))
        if y < years[-1]:
            rev.append(_e(f"{y}-01-01", f"{y}-12-31", 4000, "FY", "10-K"))
            oi.append(_e(f"{y}-01-01", f"{y}-12-31", 400, "FY", "10-K"))
    g = {"Revenues": _usd(rev), "OperatingIncomeLoss": _usd(oi)}
    g.update({t: _usd(es) for t, es in charges.items()})
    return {"cik": 1, "entityName": "Z", "facts": {"us-gaap": g}}


def _imp(charges):
    from pipeline import normalize
    return normalize.build("ZZZ", _cf(charges)).impairment_quarters or {}


def _fy_sum(q, y):
    return sum(max(0.0, v) for d, v in q.items() if d.startswith(str(y)))


# --- E138 (N1): a YTD or FY residual is taken against the GROUP's known quarters ---

def test_E138_sibling_tag_pins_the_quarters_no_phantom():
    # PEP 2025: one tag files Q2 and Q3 (1900, 100); a sibling files only 9M and Q3 (1993, 133), FY 1993 on a third
    imp = _imp({
        "AssetImpairmentCharges": [_e("2025-04-01", "2025-06-30", 1900, "Q2"), _e("2025-07-01", "2025-09-30", 100, "Q3"),
                                   _e("2025-01-01", "2025-09-30", 1900, "Q3")],
        "ImpairmentOfIntangibleAssetsIndefinitelivedExcludingGoodwill": [
            _e("2025-01-01", "2025-09-30", 1993, "Q3"), _e("2025-07-01", "2025-09-30", 133, "Q3")],
        "ImpairmentOfIntangibleAssetsExcludingGoodwill": [_e("2025-01-01", "2025-12-31", 1993, "FY", "10-K")]})
    check(abs(imp.get("2025-03-31", 0)) < 1e-6, "PEP pattern: no phantom Q1 from a 9M-only sibling", str(imp))
    check(_fy_sum(imp, 2025) <= 1993 * 1.01, "PEP pattern: 2025 quarters do not exceed the FY group figure",
          f"{_fy_sum(imp, 2025):.0f}")


def test_E138_fy_only_sibling_with_q4_pinned():
    # ACHC 2025: AssetImpairmentCharges 9M 1.5 and FY 1007.9 (Q4 = 1006.4); GoodwillImpairmentLoss FY-only 996.2
    imp = _imp({
        "AssetImpairmentCharges": [_e("2025-04-01", "2025-06-30", 1.5, "Q2"), _e("2025-01-01", "2025-06-30", 1.5, "Q2"),
                                   _e("2025-01-01", "2025-09-30", 1.5, "Q3"), _e("2025-01-01", "2025-12-31", 1007.9, "FY", "10-K")],
        "GoodwillImpairmentLoss": [_e("2025-01-01", "2025-12-31", 996.2, "FY", "10-K")]})
    q123 = sum(imp.get(d, 0) for d in ("2025-03-31", "2025-06-30", "2025-09-30"))
    check(q123 < 2 and abs(imp.get("2025-12-31", 0) - 1006.4) < 1e-6,
          "ACHC pattern: an FY-only sibling adds nothing to Q1-Q3 when the group already places the charge in Q4", str(imp))


def test_E138_fy_only_with_no_9m_goes_to_q4():
    # F 2025: $9.4B filed for the full year only; no 10-Q of the year carries the group
    imp = _imp({"AssetImpairmentCharges": [_e("2025-01-01", "2025-12-31", 9435, "FY", "10-K")]})
    check(abs(imp.get("2025-12-31", 0) - 9435) < 1e-6 and not any(imp.get(d) for d in ("2025-03-31", "2025-06-30", "2025-09-30")),
          "FY-only with the 9M absent: the whole charge in Q4 (FY - 9M, 9M = 0)", str(imp))
    imp = _imp({"GoodwillImpairmentLoss": [_e("2025-01-01", "2025-09-30", 0, "Q3")],
                "AssetImpairmentCharges": [_e("2025-01-01", "2025-12-31", 500, "FY", "10-K")]})
    check(abs(imp.get("2025-12-31", 0) - 500) < 1e-6 and not any(imp.get(d) for d in ("2025-03-31", "2025-06-30", "2025-09-30")),
          "FY-only with the group's 9M filed as 0: Q4", str(imp))


def test_E138_restated_quarter_capped_to_its_fy():
    # INTC 2025: a Q1 10-Q filed $2.8B of goodwill impairment; the 10-K's FY on the same tag is 0
    imp = _imp({"GoodwillImpairmentLoss": [_e("2025-01-01", "2025-03-31", 2800, "Q1"), _e("2025-01-01", "2025-12-31", 0, "FY", "10-K")],
                "AssetImpairmentCharges": [_e("2025-04-01", "2025-06-30", 400, "Q2"), _e("2025-01-01", "2025-06-30", 403, "Q2"),
                                           _e("2025-01-01", "2025-12-31", 522, "FY", "10-K")]})
    check(_fy_sum(imp, 2025) <= 522 * 1.01 and imp.get("2025-03-31", 0) < 10,
          "a quarter its own tag's FY restates away is not kept", str(imp))


def test_E138_9m_without_earlier_ytd_still_spread():
    # ABBV 2025 ($847M, 9M and FY only): no quarter pins it, so it stays on the revenue calendar (E137)
    imp = _imp({"ImpairmentOfIntangibleAssetsExcludingGoodwill": [
        _e("2025-01-01", "2025-09-30", 300, "Q3"), _e("2025-01-01", "2025-12-31", 300, "FY", "10-K")]})
    sp = [imp.get(d, 0) for d in ("2025-03-31", "2025-06-30", "2025-09-30")]
    check(all(abs(x - 100) < 1e-6 for x in sp) and abs(imp.get("2025-12-31", 0)) < 1e-6, "9M with no earlier YTD: spread", str(imp))


def _fy_violations(f):
    """[(group, FY end, FY figure, quarters' sum)] where a fixture's quarters inside a fiscal year sum to more than 1%
    above the FY group figure (impairment: the max over the group's tags, the field itself)."""
    out = []
    q = getattr(f, "impairment_quarters", None) or {}
    for end, v in getattr(f, "impairment_annuals_dated", None) or []:
        if v is None:
            continue
        s = sum(max(0.0, x) for d, x in q.items() if 0 <= (E._qdate(end) - E._qdate(d)).days <= 300)
        if s > max(v, 0.0) * 1.01 + 1e6:
            out.append(("impairment", end, v, s))
    return out


def test_E138_fixture_quarters_never_exceed_their_fy():
    bad = []
    for d in FIXDIRS:
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if n.endswith(".json"):
                f = FinancialFacts(**{k: v for k, v in json.load(open(os.path.join(d, n))).items() if k in K4.FIELDS})
                bad += [(n[:-5],) + x for x in _fy_violations(f)]
    check(not bad, "every fixture: quarters inside a fiscal year <= its FY group figure (1%)", str(bad[:4]))


def test_E138_real_filers_pep_achc_f():
    pep = _facts("PEP").impairment_quarters
    check(not pep.get("2025-03-22"), "PEP Q1 2025: no phantom $820M", str(pep.get("2025-03-22")))
    check(_fy_sum({d: v for d, v in pep.items() if "2024-12-29" <= d <= "2025-12-31"}, "") <= 1.993e9 * 1.01,
          "PEP 2025 quarters <= the FY's $1.993B", str({d: v for d, v in pep.items() if d.startswith("2025")}))
    a = _facts("ACHC")
    check(abs(K5._adj(a, "2025-09-30") * 100 - 4.70) < 0.05, "ACHC year-ago Q3 2025 reads 4.70% adjusted (K5: 34.77%)",
          f"{K5._adj(a, '2025-09-30') * 100:.2f}")
    f = _facts("F")
    check(abs(K5._adj(f, "2025-09-30") * 100 - 3.08) < 0.05 and abs(f.impairment_quarters.get("2025-12-31", 0) - 9.435e9) < 1e6,
          "F: the FY-only $9.4B impairment sits in Q4 2025; Q3 2025 reads 3.08% (K5: 8.12%)", f"{K5._adj(f, '2025-09-30') * 100:.2f}")



# --- E139 (N2): one base: the trend test's TTM is the TTM window of the quarters it scores ---

def _window_margin(f):
    rq, oq = f.revenue_quarters, f.operating_income_quarters
    ds = sorted(d for d in oq if oq.get(d) is not None and rq.get(d))
    win = one_time._window(ds, ds[-1])
    add = one_time.quarter_addbacks(f)
    R = sum(rq[d] for d in win)
    return E.returns_oi(f, sum(oq[d] + add.get(d, 0.0) for d in win), R) / R


def _fixtures():
    for d in FIXDIRS:
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if n.endswith(".json"):
                yield n[:-5]


def test_E139_trend_ttm_is_the_window_of_its_quarters():
    bad = []
    for t in _fixtures():
        f = _facts(t)
        tr = E.trend_weight(f)
        if tr.m_ttm is None or not f.operating_income_quarters:
            continue
        if abs(tr.m_ttm - _window_margin(f)) > 1e-9:
            bad.append((t, round(tr.m_ttm * 100, 3), round(_window_margin(f) * 100, 3)))
    check(not bad, "every fixture: the level test's TTM = the window sum of the quarters m_last is read from", str(bad[:4]))


def test_E139_stale_ttm_charge_does_not_lift_the_level():
    # the TTM add-back carries a $30 charge from before the window (a tag whose last figure is the prior FY)
    ds = K5.Q8 + ["2026-12-31"]
    rq = {d: 100.0 for d in ds}
    oq = {d: 10.0 for d in ds}
    oq["2026-12-31"] = 10.5
    f = K5._ff(revenue_quarters=rq, operating_income_quarters=oq, revenue=400.0, operating_income=40.0 + 30.0,
               operating_income_gaap=40.0)
    orig = E.valuation_oi
    E.valuation_oi = lambda f, ctype, oi=None: 80.0          # a normal of 20%
    try:
        t = E.trend_weight(f, E.CompanyType.STANDARD)
    finally:
        E.valuation_oi = orig
    m = (30.0 + 10.5) / 400
    check(abs(t.m_ttm - m) < 1e-12 and t.level is not None and abs(t.level - (0.105 - m) / (0.20 - m)) < 1e-9,
          "level reads the window TTM (10.1%), not a TTM lifted by a charge outside the window (17.5%)", f"{t.m_ttm} {t.level}")


def test_E139_pfe_unh_fv_invariant_in_w():
    for t in ("PFE", "UNH", "PEP", "ACHC"):
        fv = {round(K4._with_w(w, lambda: _value(t).anchor_value), 4) for w in (0.0, 0.5, 1.0)}
        check(len(fv) == 1, f"{t}: FV does not move with w", str(fv))



# --- E140 (N3): seasonality is a strength s in [0, 1], and the bases blend by it ---

def _adj_series(f):
    oq, rq = f.operating_income_quarters, f.revenue_quarters
    ds = sorted(d for d in oq if oq.get(d) is not None and rq.get(d))
    add = one_time.quarter_addbacks(f)
    return {d: (oq[d] + add.get(d, 0.0)) / rq[d] for d in ds}, ds


QQ = [f"{y}-{m:02d}-{30 if m in (6, 9) else 31}" for y in range(2022, 2027) for m in (3, 6, 9, 12)][:-1]


def test_E140_strength_is_continuous_and_bounded():
    off = {3: 0.02, 6: 0.01, 9: -0.01, 12: -0.02}
    adj = {d: 0.05 + off[int(d[5:7])] for d in QQ}
    s1 = E.seasonal_strength(adj, QQ)
    check(s1 > 0.9, "a pattern that repeats every year: s near 1", f"{s1:.3f}")
    trend = {d: 0.05 + 0.01 * i for i, d in enumerate(QQ)}
    check(E.seasonal_strength(trend, QQ) < 0.05, "a steadily rising margin is not seasonal (offsets cancel across slots)",
          f"{E.seasonal_strength(trend, QQ):.3f}")
    flat = {d: 0.05 for d in QQ}
    check(E.seasonal_strength(flat, QQ) == 0.0, "flat: s 0", str(E.seasonal_strength(flat, QQ)))
    noisy = dict(adj)
    noisy[QQ[5]] += 0.0025
    check(abs(E.seasonal_strength(noisy, QQ) - s1) < 0.05, "one quarter 0.25 pt off moves s a little",
          f"{s1:.3f} -> {E.seasonal_strength(noisy, QQ):.3f}")


def test_E140_bases_blend_by_strength():
    off = {3: 2.0, 6: 1.0, 9: -1.0, 12: -2.0}
    oq = {d: 5.0 + off[int(d[5:7])] for d in QQ}
    oq["2025-09-30"] = 5.0 - 2.5
    f = K5._ff(revenue_quarters={d: 100.0 for d in QQ}, operating_income_quarters=oq, revenue=400.0, operating_income=20.0)
    orig = E.valuation_oi
    E.valuation_oi = lambda f, ctype, oi=None: 20.0
    try:
        t = E.trend_weight(f, E.CompanyType.STANDARD)
    finally:
        E.valuation_oi = orig
    adj = {d: oq[d] / 100 for d in QQ}
    s = _STRENGTH(adj, QQ)
    import statistics
    same = max(0.025, statistics.median([0.04, 0.04, 0.04]))
    ns = max(0.025, statistics.median([adj[d] for d in QQ[-5:-1]]))
    check(abs(t.season - s) < 1e-12 and abs(t.m_base - (s * same + (1 - s) * ns)) < 1e-12,
          "base = s x same-quarter base + (1 - s) x max(year-ago, median of 4)", f"{t.season} {t.m_base}")


def _cliff(t, step=0.25):
    """Largest |w change| from shifting one historical quarter (not the newest 5) by +/- step pt."""
    f = _facts(t)
    ct = E._classified(f)[0]
    w0 = E.trend_weight(f, ct).w
    oq, rq = f.operating_income_quarters, f.revenue_quarters
    ds = sorted(d for d in oq if oq.get(d) is not None and rq.get(d))
    worst = (0.0, None)
    for q in ds[-E.SEASON_QUARTERS:-5]:
        for sg in (1, -1):
            o2 = dict(oq)
            o2[q] = oq[q] + sg * step / 100 * rq[q]
            f.operating_income_quarters = o2
            try:
                w = E.trend_weight(f, ct).w
            finally:
                f.operating_income_quarters = oq
            if abs(w - w0) > worst[0]:
                worst = (abs(w - w0), (q, sg * step))
    return w0, worst


def test_E140_no_seasonality_cliff():
    for t in ("CMCSA", "LYV", "PEP", "DRS"):
        w0, (dw, at) = _cliff(t)
        check(dw <= 0.1, f"{t}: a 0.25 pt shift in an old quarter moves w by <= 0.1 (K5: up to 1)", f"w {w0:.2f}, |dw| {dw:.3f} at {at}")



# --- E142: a negative ROIC lags a positive industry ROC (Economics monotone in the margin) ---

def test_E142_economics_monotone_on_the_abbv_ladder():
    from tests import test_round_k2 as K2
    raw = json.load(open(os.path.join(HERE, "fixtures", "round_k2", "ABBV.json")))
    prev, bad, seen = None, [], []
    for i in range(-10, 11):
        m = i / 100
        over = K2._margin("ABBV", m, clean=True)
        oq, rq = dict(raw["operating_income_quarters"]), raw["revenue_quarters"]
        for d in sorted(oq)[-4:]:
            oq[d] = m * rq[d]
        over["operating_income_quarters"] = oq
        for k in K4.QCH:
            over[k] = {}
        v = K2._value("ABBV", **over)
        seen.append((m, v.E_econ, v.key_metrics.get("roic_pct")))
        if prev is not None and v.E_econ is not None and prev[1] is not None and v.E_econ < prev[1] - 1e-9:
            bad.append((prev, seen[-1]))
        prev = seen[-1]
    check(not bad, "ABBV ladder -10..+10% margin: Economics never falls as the margin rises (K5: 0.5 at ROIC -1.6%, 0.0 above)",
          str(bad[:2]))



# --- E141 (N5): the trend base's guard is the median of the FOUR quarters before the newest ---

def test_E141_guard_is_the_median_of_four():
    ds = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
    m = {"2025-09-30": 1.0, "2025-12-31": 2.0, "2026-03-31": 8.0, "2026-06-30": 9.0, "2026-09-30": 7.0}
    f = K5._ff(revenue_quarters={d: 100.0 for d in ds}, operating_income_quarters=m, revenue=400.0, operating_income=26.0)
    orig = E.valuation_oi
    E.valuation_oi = lambda f, ctype, oi=None: 26.0                  # normal = TTM: no level
    try:
        t = E.trend_weight(f, E.CompanyType.STANDARD)
    finally:
        E.valuation_oi = orig
    check(t.season == 0.0 and abs(t.m_base - 0.05) < 1e-12 and t.w == 1.0,
          "base = max(year-ago 1%, median(1, 2, 8, 9) = 5%) = 5%: a 7% quarter is up 2 pt (the last two alone: 8.5%, w 0)",
          f"s {t.season} base {t.m_base} w {t.w}")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k6 PASSED")
