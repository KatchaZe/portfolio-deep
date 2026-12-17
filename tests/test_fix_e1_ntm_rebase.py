"""E1 (review A8): ntm_rebase must say so when it cannot re-cut consensus growth.

Without a dated annual report the TTM offset is unmeasurable, and the consensus rows go
through as reported. Before the fix that happened silently, so a card could carry year-1
growth that double-counts what TTM already holds with nothing telling the reader."""
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from domain.engine import deep_v82 as E           # noqa: E402
from domain.facts import FinancialFacts           # noqa: E402
from tests._harness import check                  # noqa: E402

ROWS = [[0.10, 20], [0.08, 18]]


def _abbv():
    from pipeline import normalize, validate

    def load(n):
        p = os.path.join(config.FIXTURE_DIR, "ABBV", n + ".json")
        return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None
    with contextlib.redirect_stdout(io.StringIO()):
        ff = normalize.build("ABBV", load("sec_companyfacts"), None, load("yahoo_quotesummary"))
        validate.validate(ff)
    return ff


def _has_note(flags):
    return any("not re-cut to the TTM clock" in n for n in flags or [])


def test_missing_annual_report_is_flagged():
    f = FinancialFacts("T", revenue=110e9, fiscal_year="2026-06-30")
    out = E.ntm_rebase(f, [list(r) for r in ROWS])
    check(out == ROWS, "rows pass through unchanged when no annual report", str(out))
    check(_has_note(f.flags), "missing annual report writes the data-quality note", str(f.flags))


def test_unparseable_period_end_is_flagged():
    f = FinancialFacts("T", revenue=110e9, fiscal_year="FY2026",
                       revenue_annuals_dated=[["2025-12-31", 100e9]])
    E.ntm_rebase(f, [list(r) for r in ROWS])
    check(_has_note(f.flags), "an unreadable period end is unmeasured, not aligned", str(f.flags))


def test_ttm_on_fiscal_year_end_is_not_flagged():
    f = FinancialFacts("T", revenue=100e9, fiscal_year="2025-12-31",
                       revenue_annuals_dated=[["2025-12-31", 100e9]])
    out = E.ntm_rebase(f, [list(r) for r in ROWS])
    check(out == ROWS, "TTM = fiscal year: rows unchanged", str(out))
    check(not _has_note(f.flags), "TTM = fiscal year is aligned, so no note", str(f.flags))


def test_note_reaches_the_card_on_a_real_fixture():
    ok = E.DeepV82Engine().evaluate(_abbv(), rf=0.045)
    check(not _has_note(ok.flags), "ABBV with its annual report: no note", str(ok.flags))
    bare = _abbv()
    bare.revenue_annuals_dated = None
    v = E.DeepV82Engine().evaluate(bare, rf=0.045)
    check(_has_note(v.flags), "ABBV without a dated annual report: the card carries the note",
          str(v.flags))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "E1 NTM REBASE FLAG OK")
