"""
test_fix3_l_chain_restart — round 3, found while fixing review N2 (stream L).

When the adjusted fetch does not cover the entry that holds the last SPY level, the
chain restarts at the first entry the fetch covers, at that entry's own close. The
level before the restart belongs to another chain: the ratio across the two is SPY's
price move, so that period is price return and must not be labelled total return.
The reviewer's own payload (/tmp/review-ui2 gen2.py "perf_price_run1") showed it:
first entry 100 (its own close), the next day's fetch covers only that day (99) ->
before: "total_return" and the strip said "vs SPY รวมปันผล" for a price-only period.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import performance
from tests._harness import check
from tests.test_fix2_l_c6_c7_benchmark import _day, _store


def test_restarted_chain_is_not_total_return():
    print("1 a restarted chain: the period across the restart is price return")
    s = _store()
    _day(s, "2026-11-02", 10.0, 100.0)
    _day(s, "2026-11-03", 10.0, 99.0, {"2026-11-03": 100.0})    # the fetch misses 2026-11-02
    v = performance.view(s)
    check(v["benchmark"] == "price_return" and v.get("benchmark_tr_from") == "2026-11-03",
          "price return; the level starts at 2026-11-03", str({k: v.get(k) for k in ("benchmark", "benchmark_tr_from", "benchmark_note")}))
    _day(s, "2026-11-04", 10.0, 100.0, {"2026-11-03": 100.0, "2026-11-04": 101.0101})
    v = performance.view(s)
    check(v["benchmark"] == "mixed" and v.get("benchmark_tr_from") == "2026-11-03" and v.get("benchmark_tail") == 0,
          "the next day: total return from the restart on, price return before it", str(v))


def test_same_day_rerun_keeps_it():
    print("2 a re-run of the same day keeps the restart (idempotent)")
    s = _store()
    _day(s, "2026-11-02", 10.0, 100.0)
    fetch = {"2026-11-03": 100.0}
    _day(s, "2026-11-03", 10.0, 99.0, fetch)
    _day(s, "2026-11-03", 10.0, 99.0, fetch)
    nav = s["performance"]["nav"]
    check([e.get("spy_tr") for e in nav] == [100.0, 99.0] and nav[1].get("spy_tr_start") is True,
          "levels and the restart mark unchanged", str(nav))
    check(performance.view(s)["benchmark"] == "price_return", "still price return")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL FIX3 L CHAIN RESTART TESTS PASSED")
