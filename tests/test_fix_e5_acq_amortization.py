"""E5 (review R1, remaining part).

Amortization of acquired intangibles (ABBV's Allergan) is a finite-life, non-cash charge.
The FCFF DCF starts at today's reported margin but sets its target margin before that
charge: today's margin and each fiscal year of the 5-year median get that year's
amortization / revenue added back. Read from SEC XBRL (AmortizationOfIntangibleAssets)
as shares of revenue on the same clock, with a data-quality note when not filed."""
import contextlib
import copy
import io
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from domain.company_type import CompanyType       # noqa: E402
from domain.engine import deep_v82 as E           # noqa: E402
from sources import sec_edgar                     # noqa: E402
from tests._harness import check                  # noqa: E402

TTM_FIELD = "acq_amortization_to_revenue"
FY_FIELD = "acq_amortization_to_revenue_annuals_dated"
NOTE = "amortization of acquired intangibles not filed"


def _load(t, n):
    p = os.path.join(config.FIXTURE_DIR, t, n + ".json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def _facts(t):
    from pipeline import normalize, validate
    with contextlib.redirect_stdout(io.StringIO()):
        ff = normalize.build(t, _load(t, "sec_companyfacts"), None, _load(t, "yahoo_quotesummary"))
        validate.validate(ff)
    return ff


def _without(ff):
    g = copy.deepcopy(ff)
    setattr(g, TTM_FIELD, None)
    setattr(g, FY_FIELD, [])
    return g


def _run(ff):
    with contextlib.redirect_stdout(io.StringIO()):
        return E.DeepV82Engine().evaluate(copy.deepcopy(ff), rf=0.045)


def test_sec_reads_amortization_as_a_share_of_revenue():
    abbv = sec_edgar.extract(_load("ABBV", "sec_companyfacts"))
    want = 7_267e6 / abbv["revenue"]          # TTM to 2026-03-31 over TTM revenue
    got = abbv.get(TTM_FIELD)
    check(got is not None and abs(got - want) < 1e-5, "ABBV TTM amortization / TTM revenue",
          f"{got} vs {want:.6f}")
    years = dict(abbv.get(FY_FIELD) or [])
    want_fy = 7_377e6 / 61_160e6              # FY2025 amortization / FY2025 revenue
    got_fy = years.get("2025-12-31")
    check(got_fy is not None and abs(got_fy - want_fy) < 1e-5, "ABBV FY2025 amortization / revenue",
          f"{got_fy} vs {want_fy:.6f}")
    nvo = sec_edgar.extract(_load("NVO", "sec_companyfacts"))
    check(TTM_FIELD in nvo and nvo[TTM_FIELD] is None and nvo.get(FY_FIELD) == [],
          "NVO files no such line: None and [], not 0", f"{nvo.get(TTM_FIELD, '<missing key>')}")


def test_abbv_target_margin_is_set_before_amortization():
    ff = _facts("ABBV")
    a = getattr(ff, TTM_FIELD, None)
    years = dict(getattr(ff, FY_FIELD, None) or [])
    check(a is not None and len(years) >= 5, "ABBV facts carry the amortization ratios",
          f"ttm={a} years={len(years)}")
    if a is None:
        return
    revd = sorted(ff.revenue_annuals_dated or [], reverse=True)
    ex = [m + years[d] for m, (d, _) in zip(E._margin_history(ff), revd)
          if m is not None and d in years][:5]
    m_now = ff.operating_income / ff.revenue
    want = max(m_now + a, statistics.median(ex))
    old = E._margin_plan(_without(ff), CompanyType.STANDARD)
    new = E._margin_plan(ff, CompanyType.STANDARD)
    check(abs(new.start - old.start) < 1e-12 and abs(new.start - m_now) < 1e-12,
          "the DCF still starts at today's reported margin", f"{new.start} vs {old.start}")
    check(abs(new.target - want) < 1e-9, "target = max(today + amortization, median of each year + its amortization)",
          f"{new.target:.4f} vs {want:.4f} (before {old.target:.4f})")
    check("acquired-intangible amortization" in new.label, "the target's label names the add-back",
          new.label)


def test_abbv_fair_value_and_flags():
    ff = _facts("ABBV")
    before, after = _run(_without(ff)), _run(ff)
    print(f"  ABBV target margin {before.key_metrics.get('dcf_margin_target_pct')}% -> "
          f"{after.key_metrics.get('dcf_margin_target_pct')}%, "
          f"FV {before.fv_dcf} -> {after.fv_dcf}")
    check((after.fv_dcf or 0) > (before.fv_dcf or 0), "ABBV: a higher target margin, a higher DCF value",
          f"{before.fv_dcf} -> {after.fv_dcf}")
    check((after.key_metrics.get("dcf_margin_target_pct") or 0)
          > (before.key_metrics.get("dcf_margin_target_pct") or 0),
          "ABBV: the card's DCF target margin rises",
          f"{before.key_metrics.get('dcf_margin_target_pct')} -> {after.key_metrics.get('dcf_margin_target_pct')}")
    flags = [x for x in after.flags if isinstance(x, str)]
    check(any("acquired-intangible amortization" in x for x in flags),
          "ABBV's card says the amortization was added back", "")
    check(not any(NOTE in x for x in flags), "ABBV carries no data-quality note", "")
    check(any(NOTE in x for x in before.flags if isinstance(x, str)),
          "without the line the card carries the data-quality note", "")


def test_missing_line_keeps_the_old_target():
    ff = _facts("ABBV")
    old = E._margin_plan(_without(ff), CompanyType.STANDARD)
    want = E._dcf_target_margin(ff, ff.operating_income / ff.revenue, E._normal_margin(ff))[0]
    check(abs(old.target - want) < 1e-12, "no amortization line: the reported target as before",
          f"{old.target} vs {want}")


def test_too_few_years_add_back_today_only():
    ff = _facts("ABBV")
    a = getattr(ff, TTM_FIELD, None)
    if a is None:
        check(False, "ABBV facts carry the amortization ratios", "")
        return
    ff2 = copy.deepcopy(ff)
    setattr(ff2, FY_FIELD, (getattr(ff, FY_FIELD) or [])[:2])
    plan = E._margin_plan(ff2, CompanyType.STANDARD)
    m_now = ff.operating_income / ff.revenue
    want = max(m_now + a, E._normal_margin(ff))
    check(abs(plan.target - want) < 1e-9,
          "two years filed: the median stays reported, today's margin gets the add-back",
          f"{plan.target:.4f} vs {want:.4f}")
    check("too few years" in plan.label, "the label says the median was not adjusted", plan.label)


def test_contract_declares_the_fields():
    from domain import contracts
    for k in (TTM_FIELD, FY_FIELD):
        check(contracts.UNIT.get(k) == contracts.RATIO, f"{k} is a RATIO (no FX step)",
              str(contracts.UNIT.get(k)))
    check(contracts.CLOCK.get(TTM_FIELD) == contracts.TTM, "the TTM ratio is on the TTM clock",
          str(contracts.CLOCK.get(TTM_FIELD)))
    check(contracts.CLOCK.get(FY_FIELD) == contracts.FY_DATED, "the yearly ratio is FY_DATED",
          str(contracts.CLOCK.get(FY_FIELD)))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "test_fix_e5_acq_amortization OK - amortization of acquired intangibles "
                         "is added back to the DCF's target margin")
