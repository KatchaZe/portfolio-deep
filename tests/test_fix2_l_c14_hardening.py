"""
test_fix2_l_c14_hardening — round 2 review finding C14.

  1 a finite but absurd figure (above MAX_MAGNITUDE = 1e12) is refused before it can
    overflow: BUY 1e200 shares at 1e200 used to pass and turn cash into NaN; the same
    entry posted through the store is refused and the ledger stays finite
  2 the split warning needs the two priced entries close together: NVDA $49 (Jan 2024)
    -> $147 (Jan 2025) no longer reads as a 1:3 split; a real 2:1 a week apart still warns
  3 an OPEN's acquired date is checked like the entry's own date (future / malformed)
"""
import copy
import datetime as dt
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import ledger as L
from tests._harness import check, run_suite

TODAY = dt.date(2026, 12, 18)


def _refusal(t):
    try:
        L.validate(t, today=TODAY)
    except L.LedgerError as e:
        return str(e)
    return None


def test_absurd_magnitudes_refused():
    print("1 figures above 1e12 are refused before cash turns NaN")
    huge = {"type": "BUY", "date": "2026-01-03", "ticker": "X", "shares": 1e200, "price": 1e200}
    e = _refusal(huge)
    check(e is not None and "ใหญ่เกินจริง" in e, "BUY 1e200 x 1e200 refused", str(e))
    for k, t in (("amount", {"type": "DEPOSIT", "date": "2026-01-03", "amount": 2e12}),
                 ("thb", {"type": "DEPOSIT", "date": "2026-01-03", "amount": 5, "thb": 1e13}),
                 ("ratio", {"type": "SPLIT", "date": "2026-01-03", "ticker": "X", "ratio": 1e15}),
                 ("fee", {"type": "BUY", "date": "2026-01-03", "ticker": "X", "shares": 1, "price": 1, "fee": 5e12})):
        check(_refusal(t) is not None, f"{k} above 1e12 refused")
    check(_refusal({"type": "DEPOSIT", "date": "2026-01-03", "amount": 1e12}) is None, "exactly 1e12 still accepted")
    check(_refusal({"type": "BUY", "date": "2026-01-03", "ticker": "X", "shares": 1234.5, "price": 987.65}) is None,
          "an ordinary buy accepted")
    # the store path: strings are converted, then refused, and nothing is kept
    import store
    import store_sync
    store_sync.mark_local_edit = lambda: None
    store.today = lambda: TODAY.isoformat()
    s = copy.deepcopy(store._DEFAULT)
    store.ledger_save(s, {"type": "DEPOSIT", "date": "2026-12-01", "amount": 1000})
    try:
        store.ledger_save(s, {"type": "BUY", "date": "2026-12-02", "ticker": "X", "shares": "1e200", "price": "1e200"})
        refused = False
    except L.LedgerError:
        refused = True
    book = L.replay(s["ledger"]["txns"], 0.15)
    check(refused and len(s["ledger"]["txns"]) == 1 and math.isfinite(book["cash"]) and book["cash"] == 1000.0,
          "via the store: refused, ledger unchanged, cash finite", f"{refused} {book['cash']}")


def test_split_warning_needs_a_short_gap():
    print("2 a long-gap rise is not a split; a real 2:1 a week apart still warns")
    nvda = [{"id": 1, "type": "DEPOSIT", "date": "2024-01-02", "amount": 1e5},
            {"id": 2, "type": "BUY", "date": "2024-01-05", "ticker": "NVDA", "shares": 10, "price": 49.0},
            {"id": 3, "type": "BUY", "date": "2025-01-06", "ticker": "NVDA", "shares": 10, "price": 147.0},
            {"id": 4, "type": "BUY", "date": "2025-04-07", "ticker": "NVDA", "shares": 10, "price": 97.0}]
    w = L.replay(nvda)["warnings"]
    check(w == [], "NVDA $49 -> $147 over a year (3x) -> no split warning", str([x["message"] for x in w]))
    real = [{"id": 1, "type": "DEPOSIT", "date": "2026-01-02", "amount": 1e5},
            {"id": 2, "type": "BUY", "date": "2026-06-03", "ticker": "AAA", "shares": 10, "price": 180.0},
            {"id": 3, "type": "BUY", "date": "2026-06-10", "ticker": "AAA", "shares": 10, "price": 90.5}]
    w = L.replay(real)["warnings"]
    check(len(w) == 1 and w[0]["kind"] == "split?" and w[0]["ratio"] == 2, "$180 -> $90.50 a week apart -> 2:1 warning", str(w))
    edge = copy.deepcopy(real)
    edge[2]["date"] = (dt.date(2026, 6, 3) + dt.timedelta(days=L.SPLIT_MAX_GAP_DAYS)).isoformat()
    check(len(L.replay(edge)["warnings"]) == 1, f"still warned {L.SPLIT_MAX_GAP_DAYS} days apart")
    edge[2]["date"] = (dt.date(2026, 6, 3) + dt.timedelta(days=L.SPLIT_MAX_GAP_DAYS + 1)).isoformat()
    check(L.replay(edge)["warnings"] == [], f"not warned {L.SPLIT_MAX_GAP_DAYS + 1} days apart")


def test_open_acquired_date_checked():
    print("3 an OPEN's acquired date is checked")
    op = {"type": "OPEN", "date": "2026-12-01", "ticker": "X", "shares": 1, "price": 10}
    e = _refusal(dict(op, acquired="2031-01-01"))
    check(e is not None and "2031-01-01" in e and "อนาคต" in e, "acquired 2031-01-01 refused", str(e))
    check(_refusal(dict(op, acquired="2026-13-01")) is not None, "a malformed acquired date refused")
    check(_refusal(dict(op, acquired="2019-05-20")) is None, "a past acquired date accepted")
    check(_refusal(dict(op, acquired="2026-12-19")) is None, "tomorrow (Bangkok) accepted, as for the date itself")


if __name__ == "__main__":
    run_suite(globals(), "ALL FIX2 L C14 HARDENING TESTS PASSED")
