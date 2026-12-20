"""Round 9 (plan step 3, S-04): the scout's O1 one-off gains live in a dated data file.

ONE_OFF_GAINS = {"NVST": ...} sat in domain/scout.py with no end date, so the NVST flag
would have stayed after the gain left TTM operating income. The entries are now in
data/one_off_gains.json, each with an 'until' day, and an entry past it stops counting."""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import scout
from pipeline import scout_job
from tests._harness import check, run_suite

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_shipped_file_reads():
    with open(os.path.join(ROOT, "data", scout.ONE_OFF_FILE), encoding="utf-8") as fh:
        doc = json.load(fh)
    for t, e in doc["entries"].items():
        dt.date.fromisoformat(e["until"])
        check(bool(e.get("note")), f"{t} has its evidence note", e)
    got = scout_job.one_offs(dt.date(2026, 12, 21))
    check("NVST" in got and "CTA" in got["NVST"], "NVST counts while the gain is in TTM", got)


def test_an_entry_past_its_day_stops_counting():
    doc = {"entries": {"AAA": {"note": "x", "until": "2027-01-31"},
                       "BBB": {"note": "y", "until": "2026-12-01"},
                       "CCC": {"note": "z", "until": "not a date"}}}
    got = scout.one_off_gains(doc, dt.date(2026, 12, 21))
    check(got == {"AAA": "x"}, "only entries still in force; a bad date never counts", got)
    check(scout.one_off_gains(doc, dt.date(2027, 2, 1)) == {}, "all gone after the last day")


def test_the_flag_comes_from_the_map_given():
    oo = scout.oneoff_status("NVST", 1e9, 2e8, 2e8, 0, None, [], {"NVST": "evidence"})
    check(oo["v2"] == ["O1 evidence"], "O1 from the map", oo)
    oo = scout.oneoff_status("NVST", 1e9, 2e8, 2e8, 0, None, [])
    check(oo["v2"] == [], "no map, no O1 (no ticker data left in the code)", oo)
    check(not hasattr(scout, "ONE_OFF_GAINS"), "the hard-coded dict is gone")


def test_a_missing_file_is_empty_not_an_error():
    check(scout_job.one_offs(path="/nonexistent/one_off_gains.json") == {}, "missing file: no O1 entries")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fix9_one_off_file PASSED")
