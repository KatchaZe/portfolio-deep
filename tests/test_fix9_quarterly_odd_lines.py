"""Round 9 (plan step 3): a negative or jumped quarter of interest expense or D&A is not
summed into the TTM.

NVO's quarterly import (Bigdata.com, 2026-12-17) had D&A of DKK 10.3B in Q2 2026 against
about 3.6B around it, interest of -8.37 in Q4 2025 and D&A of -5.36 in Q4 2024. A TTM
summed over such a quarter is a booking artefact. The line now takes the filed
fiscal-year figure, and a QUARTERLY note names the quarter."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import quarterly
from tests._harness import check, run_suite
from tests.test_quarterly_base import run


def test_odd_quarter_rules():
    w = ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31"]
    q = lambda vals: {e: {"k": v} for e, v in zip(w, vals)}          # noqa: E731
    check(quarterly.odd_quarter(q([3.5, 10.3, 3.6, 3.7]), w, "k")[0] == "2026-06-30", "a 2.9x quarter is odd")
    check(quarterly.odd_quarter(q([3.5, 3.4, 3.6, -8.37]), w, "k")[0] == "2025-12-31", "a negative quarter is odd")
    check(quarterly.odd_quarter(q([3.5, 4.4, 3.6, 3.7]), w, "k") is None, "1.2x is ordinary growth")
    check(quarterly.odd_quarter(q([None, 3.4, 3.6, 3.7]), w, "k") is None, "a blank quarter is not odd")


def test_nvo_real_quarters_trip_on_the_odd_interest_quarter():
    """The NVO fixture is the live answer: its Q4 2025 interest is 2.5x the other quarters'."""
    ff, alt, notes, ok = run("NVO")
    prov = (ff.provenance or {}).get("interest_expense", "")
    check(ok and "odd" in prov and "2025-12-31" in prov and (ff.interest_expense or 0) > 0,
          "interest stands on the filed year, not a TTM with a negative quarter", str((ok, ff.interest_expense, prov)))
    check(any("odd quarter" in n and "interest_expense 2025-12-31" in n for n in notes),
          "a note names the line and the quarter", str(notes))


def test_a_clean_filer_is_untouched():
    ff, alt, notes, ok = run("ASML")
    check(ok and not any("odd quarter" in n for n in notes), "ASML sums its quarters as before", str(notes))
    check("odd" not in (ff.provenance or {}).get("interest_expense", ""), "no fallback on a clean line")


def test_an_injected_jump_is_caught():
    def jump(ff, inc, bs, yq):
        for i, e in enumerate(sorted(inc, reverse=True)[:4]):
            inc[e]["interestExpense"] = 1e9 if i == 0 else 1e8
    ff, alt, notes, ok = run("ASML", jump)
    check(ok and any("odd quarter" in n and "interest_expense" in n and "x the other quarters" in n for n in notes),
          "a 10x quarter falls back to the filed year", str(notes))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fix9_quarterly_odd_lines PASSED")
