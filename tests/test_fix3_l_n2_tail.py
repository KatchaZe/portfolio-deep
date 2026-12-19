"""
test_fix3_l_n2_tail — round 3, review N2: the newest NAV entries without a SPY
total-return level (today's adjusted fetch failed or fell back to Stooq).

  1 the recheck's case (spy_lastday.py): one newest entry without a level keeps the
    total-return chain up to the last covered day; only the newest period is price
    return; the payload says "mixed", the last covered date and how many newest days
    lack a level, and the note counts them right (before: the whole log flipped to price
    return and the note read "5 จาก 5 วัน" with 4 levels on file)
  2 with an ex-dividend day in the covered span, SPY's number no longer flips from one
    day to the next: 1.87% -> 2.88% (missing) -> 2.88% (healed) (before: 2.0% while missing)
  3 an old log (head before the fetch) with a missing newest level: both parts are price
    return, the covered middle total return, both notes shown
  4 a log with no run of two levels: price return, and the note counts the entries that
    really lack a level
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import performance
from tests._harness import check
from tests.test_fix2_l_c6_c7_benchmark import _day, _old_log_store, _store

DAYS = ("2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15")


def _covered(spys, adjs):
    s, adj = _store(), {}
    for d, spy, a in zip(DAYS, spys, adjs):
        adj[d] = a
        _day(s, d, 10.0, spy, dict(adj))
    return s, adj


def test_one_newest_entry_without_a_level():
    print("1 the newest entry has no level: only the newest period is price return")
    s, adj = _covered((100.0, 101.0, 102.0, 103.0), (100.0, 101.0, 102.0, 103.0))
    _day(s, "2026-12-16", 10.0, 104.0, None)                 # today's adjusted fetch failed
    v = performance.view(s)
    check(v["benchmark"] == "mixed", "mixed, not price return for the whole log", str(v.get("benchmark")))
    check(v.get("benchmark_tr_from") == "2026-12-10" and v.get("benchmark_tr_to") == "2026-12-15"
          and v.get("benchmark_tail") == 1, "covered 2026-12-10..15, one newest day without a level",
          str({k: v.get(k) for k in ("benchmark_tr_from", "benchmark_tr_to", "benchmark_tail")}))
    check(v.get("benchmark_tr_share") == 0.833, "the covered run is 5 of the 6 calendar days", str(v.get("benchmark_tr_share")))
    n = v.get("benchmark_note") or ""
    check(n.startswith("1 วันล่าสุด (หลัง 2026-12-15)") and "จาก" not in n, "the note counts 1 newest day", n)
    check(v["spy_pct"] == 4.0, "SPY 100 -> 104 (no dividend here, so the same either way)", str(v["spy_pct"]))


def test_no_flip_with_a_dividend():
    print("2 an ex-dividend day in the covered span: SPY's number is stable while the level is missing")
    # SPY 100 -> 99 on an ex-date that paid $1 (adjusted 100 -> 100), then 100, 101
    s, adj = _covered((100.0, 99.0, 100.0, 101.0), (100.0, 100.0, 101.0101, 102.0202))
    before = performance.view(s)["spy_pct"]
    _day(s, "2026-12-16", 10.0, 102.0, None)
    missing = performance.view(s)
    adj["2026-12-16"] = 103.0303
    _day(s, "2026-12-16", 10.0, 102.0, dict(adj))            # the same day, re-run with the fetch
    healed = performance.view(s)
    check(before == 1.87 and missing["spy_pct"] == 2.88 and healed["spy_pct"] == 2.88,
          "1.87% -> 2.88% missing -> 2.88% healed (the dividend is not dropped for a day)",
          str((before, missing["spy_pct"], healed["spy_pct"])))
    check(missing.get("dividend_gap_pp") == 0.87, "the dividend share is still measured over the covered run",
          str(missing.get("dividend_gap_pp")))
    check(healed["benchmark"] == "total_return" and "benchmark_note" not in healed, "healed: total return, no note")


def test_old_log_and_missing_newest():
    print("3 a log older than the fetch and a newest entry without a level")
    s = _old_log_store()                                     # 2024-01-02, then covered 2026-12-15..17
    _day(s, "2026-12-18", 20.402, 103.0, None)
    v = performance.view(s)
    check(v["benchmark"] == "mixed" and v.get("benchmark_tr_from") == "2026-12-15"
          and v.get("benchmark_tr_to") == "2026-12-17" and v.get("benchmark_tail") == 1,
          "mixed, covered 2026-12-15..17, one newest day", str(v))
    n = v.get("benchmark_note") or ""
    check("ย้อนได้ถึง 2026-12-15" in n and "1 วันล่าสุด (หลัง 2026-12-17)" in n, "both parts are noted", n)
    check(v["spy_pct"] == 106.0, "50 -> 100 price, +2.01% TR, 102.01 -> 103 price = +106.00%", str(v["spy_pct"]))


def test_no_run_counts_right():
    print("4 no run of two levels: the note counts the entries without one")
    s = _store()
    _day(s, "2026-11-02", 10.0, 100.0)                       # the first entry starts the level
    _day(s, "2026-11-03", 10.0, 99.0)
    _day(s, "2026-11-04", 10.0, 98.0)
    v = performance.view(s)
    check(v["benchmark"] == "price_return", "price return", v["benchmark"])
    check(v.get("benchmark_note") == "2 จาก 3 วัน ยังไม่มีระดับ total return ของ SPY",
          "2 of 3 entries lack a level (the first has one)", v.get("benchmark_note"))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL FIX3 L N2 TAIL TESTS PASSED")
