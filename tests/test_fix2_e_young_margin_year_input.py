"""Round 2, review C17: the young DCF's margin-target year reaches the engine from its input.

young_dcf.evaluate(margin_year=...) existed, but the engine never passed it, so the value
was always 10. The young DCF's other inputs (industry margin, growth path, dilution) come
from the facts; the year now does too: FinancialFacts.young_margin_year, 10 when absent."""
import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import contracts                                   # noqa: E402
from domain.engine.deep_v82 import DeepV82Engine               # noqa: E402
from domain.facts import FinancialFacts                        # noqa: E402
from tests._harness import check, cut_network                  # noqa: E402
from tests.test_young_dcf import PREPROFIT                     # noqa: E402

cut_network()


def _young(**over):
    kw = dict(PREPROFIT)
    try:
        f = FinancialFacts("YOUNGCO", **kw, **over)
    except TypeError as e:
        check(False, "FinancialFacts takes young_margin_year", str(e))
        return None, None
    with contextlib.redirect_stdout(io.StringIO()):
        v = DeepV82Engine().evaluate(f, rf=0.045)
    return v.young_dcf, v


def test_margin_year_reaches_the_model():
    y5, _ = _young(young_margin_year=5)
    y10, _ = _young()
    if y5 is None or y10 is None:
        return
    check(y5["inputs"]["margin_year"] == 5, "facts year 5 -> the model runs year 5",
          str(y5["inputs"].get("margin_year")))
    check(y10["inputs"]["margin_year"] == 10, "absent -> year 10, as before")
    check(y5["sensitivity"]["base_year"] == 5, "the sensitivity table's current column is year 5",
          str(y5["sensitivity"]["base_year"]))
    check(y5["failure_adjusted_per_share"] > y10["failure_adjusted_per_share"],
          "reaching the target margin by year 5 is worth more than by year 10",
          f"{y5['failure_adjusted_per_share']} vs {y10['failure_adjusted_per_share']}")
    t = y5["sensitivity"]
    base_row = next(r for r in t["rows"] if r["base"])
    cell = base_row["values"][t["margin_years"].index(5)]
    check(cell == y5["failure_adjusted_per_share"], "the year-5 base cell is the card's value",
          f"{cell} vs {y5['failure_adjusted_per_share']}")


def test_unusable_year_falls_back_to_ten():
    y, v = _young(young_margin_year=15)
    if y is None:
        return
    check(y["inputs"]["margin_year"] == 10, "year 15 is not a year 1-10: 10 used",
          str(y["inputs"].get("margin_year")))
    check(any("margin-target year 15" in n for n in v.flags), "the card says so",
          str([n for n in v.flags if "margin-target" in n]))


def test_field_is_declared():
    check(contracts.clock_of("young_margin_year") is not None and contracts.unit_of("young_margin_year") is not None,
          "young_margin_year has a clock and a unit in domain/contracts.py")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX2 E C17 YOUNG MARGIN YEAR INPUT OK")
