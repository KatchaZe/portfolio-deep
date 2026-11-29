"""test_round_k: first-peak cyclical on its TTM (E110), BUY needs MoS >= 0 (E111), a TTM
loss alone is not a young company (E112), Kd on peak-line EBIT (E113), the young path of a
cyclical held to the peak line (E114) and the consensus margin hold scaled by the peak
weight (E115). Fixtures in tests/fixtures/cyclical: VSY (synthetic Machinery firm, normal
8.5%, a -22% FY2023 drop and a loss year, TTM 24%), VSYC (VSY + consensus), VFP (VSY whose
recovery shows only in the TTM: FY 5% / 7% after the drop)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import company_type as CT                      # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests.test_cyclical_round4 import _raw, _value, _line, RANK   # noqa: E402

NON_INCREASING_TOL = 1e-6


def _non_increasing(xs):
    return all(b <= a + NON_INCREASING_TOL for a, b in zip(xs, xs[1:]) if a is not None and b is not None)


def test_E110_first_peak_is_cyclical_on_its_ttm():
    v = _value("VFP")
    check(v.company_type == "cyclical", "VFP: recovery in the TTM only, still cyclical", v.company_type)
    check(v.anchor_value < 10, "VFP is valued from its peak line, not its 24% TTM ($34.33 as standard)",
          str(v.anchor_value))
    oi = _raw("VFP")["operating_income"]
    fv = [_value("VFP", operating_income=oi * x).anchor_value for x in (0.5, 0.75, 1.0, 1.5, 2.0)]
    check(_non_increasing(fv) and max(fv) - min(fv) < 0.01, "VFP: a bigger first peak buys no value", str(fv))


def test_E110_class_change_at_the_normal_is_continuous():
    rev = _raw("VFP")["revenue"]
    norm = E.cycle_of(__import__("tests.test_cyclical_round4", fromlist=["_facts"])._facts("VFP")).normal_margin
    lo = _value("VFP", operating_income=(norm - 1e-6) * rev)
    hi = _value("VFP", operating_income=(norm + 1e-6) * rev)
    check((lo.company_type, hi.company_type) == ("standard", "cyclical"), "the TTM at the normal is the edge",
          f"{lo.company_type} {hi.company_type}")
    check(abs(hi.anchor_value / lo.anchor_value - 1) < 0.02, "FV continuous across the class change",
          f"{lo.anchor_value} -> {hi.anchor_value}")


def test_E110_rule_c_reads_the_ttm_only_as_a_recovery():
    revd = [(f"{y}-12-31", r) for y, r in zip(range(2025, 2019, -1), (5.0, 4.6, 3.6, 4.6, 4.4, 4.1))]
    mh = [0.07, 0.05, -0.03, 0.09, 0.08, 0.06]
    check(CT.firm_cycle_test(revd, mh, 0.24, 0.075)[0], "TTM above normal after the drop: cyclical")
    check(not CT.firm_cycle_test(revd, mh, 0.07, 0.075)[0], "TTM below normal and no FY back: not cyclical")
    check(not CT.firm_cycle_test(revd[:3] + [(d, 3.0) for d, _ in revd[3:]], mh, 0.24, 0.075)[0],
          "no revenue drop (rule a): the TTM does not make a grower cyclical")


def test_E111_buy_needs_a_non_negative_mos():
    check(E.MOS_CAP_BUY == 0.0, "named 0% step")
    for mos, want in ((-0.001, "HOLD / Accumulate"), (0.0, "BUY"), (0.001, "BUY")):
        check(E.recommendation(4.5, mos=mos) == want, f"composite 4.5 at MoS {mos:+.1%} -> {want}",
              E.recommendation(4.5, mos=mos))
    check(E.recommendation(3.5, mos=-0.001) == "HOLD / Accumulate", "a cap never lifts a rating")
    lines = [line for line, _ in E.MOS_CAPS]
    tops = [E._RECO_RANK[top] for _, top in E.MOS_CAPS]
    check(lines == sorted(lines) and len(set(lines)) == len(lines) and tops == sorted(tops),
          "MOS_CAPS: lines rise and ceilings never fall (a lower MoS never caps higher)", str(E.MOS_CAPS))
    prev = 9
    for i in range(-80, 21):
        r = E._RECO_RANK[E.recommendation(4.5, mos=i / 100)]
        check(r >= prev or i == -80, f"rating non-decreasing in MoS at {i}%")
        prev = r
    v = _value("MUC")
    mos = (v.anchor_value - _raw("MUC")["price"]) / v.anchor_value
    check(mos < 0 and v.recommendation != "BUY", "MUC above its FV is not BUY", f"{mos:.3f} {v.recommendation}")
    # since E124 (year-1 consensus at a peak) MUC's composite itself reads below BUY;
    # the cap flag is due only when the composite alone would have said BUY
    check(E.recommendation(v.composite) != "BUY"
          or any(E.mos_cap_flag(E.MOS_CAP_BUY, "HOLD / Accumulate") in f for f in v.flags),
          "MUC carries the MoS-negative cap flag whenever the cap binds")


def test_E112_ttm_loss_with_a_profitable_newest_year_is_standard():
    hist = [0.365, 0.21, 0.30, 0.37, 0.36, 0.16, 0.23, 0.41]
    ct, why, _ = CT.classify("Drugs (Biotechnology)", -0.08e9, 31e9, hist)
    check(ct is CT.CompanyType.STANDARD, "GILD shape: TTM -0.2%, newest FY 36.5% -> standard", why)
    ct, _, _ = CT.classify("Drugs (Biotechnology)", -0.08e9, 31e9, [-0.05] + hist[1:])
    check(ct is CT.CompanyType.YOUNG, "TTM loss and a newest-FY loss -> young")
    ct, _, _ = CT.classify("Drugs (Biotechnology)", -0.08e9, 31e9, [])
    check(ct is CT.CompanyType.YOUNG, "TTM loss and no fiscal year -> young")
    ct, _, _ = CT.classify("Healthcare Products", -0.08e9, 2e9, [0.04, 0.04, -0.03, -0.13, -0.42])
    check(ct is CT.CompanyType.YOUNG, "HIMS shape: newest FY 4% but a -3% 5-year median: young")
    rev = _raw("NVDA")["revenue"]
    v = _value("NVDA", operating_income=-0.002 * rev)
    check(v.company_type == "standard" and v.anchor_method == "FCFF DCF",
          "NVDA facts with a -0.2% TTM: FCFF DCF on its own history, not the young model",
          f"{v.company_type} {v.anchor_method}")
    target = (v.dcf or {}).get("inputs", {}).get("margin_target")
    check(target and target > 0.2, "the DCF reverts to the firm's own normal margin", str(target))


def test_E112_negative_equity_dcf_does_not_crash_the_standard_model():
    v = _value("NVDA", total_debt=_raw("NVDA")["total_debt"] * 400)
    check(not any("unavailable (TypeError)" in f for f in v.flags),
          "a wide-moat DCF with no equity value reports it, it does not raise", str(v.flags[:3]))


def test_E113_kd_reads_the_peak_line_ebit():
    oi = _raw("APPS_approx")["operating_income"]
    w = [(_value("APPS_approx", operating_income=oi * x).key_metrics or {}).get("wacc_pct")
         for x in (1.0, 1.5, 2.0, 3.0)]
    check(len(set(w)) == 1, "APPS above its line: one WACC (coverage on capped EBIT)", str(w))


def test_E114_young_path_of_a_cyclical_holds_its_margins_to_the_line():
    r = _raw("SYN")
    rows = []
    for x in (0.6, 1.0, 1.5, 2.0):
        v = _value("SYN", total_debt=r["total_debt"] * 50, operating_income=r["operating_income"] * x)
        y = (v.young_dcf or {}).get("inputs") or {}
        rows.append((x, v.anchor_method, v.anchor_value, y.get("target_margin_pct"),
                     y.get("current_margin_pct"), ((v.scenarios or {}).get("story_mc") or {}).get("p50"),
                     RANK[v.recommendation]))
    check(all(r_[1].startswith("Young-Company") for r_ in rows), "SYN with 50x debt reaches the young path",
          str(rows))
    line = round(_line("SYN") * 100, 1)
    check(all(r_[3] <= line + 0.05 and r_[4] <= line + 0.05 for r_ in rows),
          f"young margins held to the {line}% line", str(rows))
    for i in (2, 5, 6):
        check(_non_increasing([r_[i] for r_ in rows]), f"young value column {i} non-increasing in the peak",
              str(rows))


def test_E115_margin_hold_scales_with_the_peak_weight():
    oi = _raw("MUC")["operating_income"]
    rev = _raw("MUC")["revenue"]
    norm = E.cycle_of(__import__("tests.test_cyclical_round4", fromlist=["_facts"])._facts("MUC")).normal_margin
    fv, hold = [], []
    for k in (1.0, 1.1, 1.2, 1.3, 1.4, 1.5):
        v = _value("MUC", operating_income=norm * k * rev)
        c = v.dcf["sources"]["cycle"]
        fv.append(v.anchor_value)
        hold.append(c["margin_hold_years"])
        check(abs(c["margin_hold_years"] - c["peak_weight"] * 2) < 0.01,
              f"hold = peak weight x 2 consensus years at {k}x normal", str(c))
    check(hold[0] == 0 and hold[-1] == 2, "nothing held at the normal, two years at the line", str(hold))
    # E124: at the normal the full consensus path, at the line one consensus year. MUC's
    # out-years (15/8/6/5%) are worth more than its margin gain up to the line, so FV
    # dips 2.1% across the band (611.12 -> 598.50 -> 600.17), P and rating unchanged.
    # Bounded here; the rise into the band is still smooth (no step over 1%).
    check(all(b >= a * 0.99 for a, b in zip(fv, fv[1:])) and min(fv) >= fv[0] * 0.97,
          "FV moves smoothly to the line (no step down > 1%, at most 3% under the normal)", str(fv))
    check(abs(fv[1] - fv[0]) < 0.03 * fv[0], "no jump just above the normal", str(fv))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k PASSED")
