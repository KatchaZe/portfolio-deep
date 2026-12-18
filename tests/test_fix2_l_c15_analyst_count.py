"""
test_fix2_l_c15_analyst_count — round 2 review finding C15.

The consensus growth label names the analyst count of each year it actually used:
  1 year 1 below the minimum (dropped), year 2 used -> year 2's count, not year 1's
  2 both years used with different counts -> both counts, in the order of the figures
  3 both years with the same count -> the count once
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.facts import FinancialFacts
from pipeline import finish
from tests._harness import check, run_suite


def _ff(n1, n2, y1=0.12, near=0.08):
    f = FinancialFacts("T")
    f.set("growth_lt", 0.30, finish.HISTORICAL_GROWTH)
    f.set("fwd_growth_y1", y1, "fmp/estimates")
    f.set("n_analysts", n1, "fmp/estimates")
    f.set("fwd_growth_near", near, "fmp/estimates")
    f.set("n_analysts_y2", n2, "fmp/estimates")
    finish.resolve_growth(f)
    return f


def test_only_year_two_used():
    print("1 year 1 has 2 analysts (dropped), year 2 has 20: the label says 20")
    f = _ff(2, 20)
    label = f.provenance["growth_lt"]
    check(abs(f.growth_lt - 0.08) < 1e-9, "growth is year 2's alone", str(f.growth_lt))
    check(label == "consensus revenue path (fmp, +8.0%, 20 analysts)", "label shows year 2's count", label)


def test_both_years_different_counts():
    print("2 both years used, 25 and 22 analysts: both counts shown")
    label = _ff(25, 22).provenance["growth_lt"]
    check(label == "consensus revenue path (fmp, +12.0% / +8.0%, 25 / 22 analysts)", "label shows each year's count", label)


def test_both_years_same_count():
    print("3 both years used, 20 analysts each: the count once")
    label = _ff(20, 20).provenance["growth_lt"]
    check(label.endswith("+12.0% / +8.0%, 20 analysts)"), "one count when they agree", label)


if __name__ == "__main__":
    run_suite(globals(), "ALL FIX2 L C15 ANALYST COUNT TESTS PASSED")
