"""
test_fix2_l_c13_overdraw — round 2 review finding C13.

Saving or deleting any ledger entry replays the whole history, and is refused when it
leaves cash below zero after any withdrawal by more than before:
  1 a back-dated BUY that overdraws a LATER withdrawal is refused, naming the
    withdrawal's date and the BUY; the store keeps its book, and the ledger NAV and
    the dashboard's cash / NAV agree (before the fix: saved, ledger NAV 600 vs 800)
  2 deleting the deposit a later withdrawal depends on is refused the same way
  3 on a book saved before this check (already overdrawn), an edit that makes no point
    worse (adding the baht to that withdrawal) is accepted; one that deepens it is not
  4 a new withdrawal beyond the cash is still refused, and one within it accepted
"""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import store
import store_sync
from domain import ledger as L
from pipeline import performance
from tests._harness import check, run_suite

TODAY = "2026-03-01"

BASE = [{"type": "DEPOSIT", "date": "2026-01-02", "amount": 1000.0, "thb": 34000},
        {"type": "BUY", "date": "2026-01-05", "ticker": "AAA", "shares": 5, "price": 100.0},
        {"type": "WITHDRAW", "date": "2026-02-01", "amount": 400.0}]


def _store():
    store_sync.mark_local_edit = lambda: None      # no Drive push from a test
    store.today = lambda: TODAY
    s = copy.deepcopy(store._DEFAULT)
    s["momentum"] = {t: {"price": 100.0, "price_date": TODAY} for t in ("AAA", "BBB")}
    for t in BASE:
        store.ledger_save(s, dict(t))
    return s


def _save(s, t):
    try:
        store.ledger_save(s, t)
    except L.LedgerError as e:
        return str(e)
    return None


def _navs(s):
    """(ledger NAV, ledger cash, dashboard NAV, dashboard cash) at the closes on file."""
    lv = performance.ledger_view(s)
    dash_cash = store.cash_usd(s)
    dash_nav = sum(h["shares"] * s["momentum"][t]["price"] for t, h in s["holdings"].items()) + dash_cash
    return lv["nav"], lv["cash"], round(dash_nav, 2), dash_cash


def test_back_dated_buy_refused():
    print("1 a back-dated BUY that overdraws a later withdrawal is refused")
    s = _store()
    before = json.dumps(s["ledger"], sort_keys=True)
    e = _save(s, {"type": "BUY", "date": "2026-01-20", "ticker": "BBB", "shares": 3, "price": 100.0})
    check(e is not None and "2026-02-01" in e and "BUY BBB วันที่ 2026-01-20" in e and "ถอน $400" in e
          and "$200" in e, "refused, naming the withdrawal's date, the BUY and the cash", str(e))
    check(json.dumps(s["ledger"], sort_keys=True) == before, "the ledger is as it was")
    nav, cash, dnav, dcash = _navs(s)
    print(f"     ledger NAV {nav} cash {cash} | dashboard NAV {dnav} cash {dcash}")
    check((nav, cash) == (dnav, dcash) == (600.0, 100.0), "ledger and dashboard agree (NAV 600, cash 100)",
          str((nav, cash, dnav, dcash)))
    check(_save(s, {"type": "BUY", "date": "2026-01-20", "ticker": "BBB", "shares": 1, "price": 100.0}) is None,
          "a back-dated BUY the cash can still cover is saved")
    nav, cash, dnav, dcash = _navs(s)
    check((nav, cash) == (dnav, dcash) == (600.0, 0.0), "and both still agree (NAV 600, cash 0)",
          str((nav, cash, dnav, dcash)))


def test_delete_deposit_refused():
    print("2 deleting the deposit a later withdrawal needs is refused")
    s = _store()
    s["ledger"]["txns"].insert(0, {"id": 9, "type": "DEPOSIT", "date": "2026-01-02", "amount": 300.0})
    s["ledger"]["next_id"] = 10
    store._apply_ledger(s)
    store.ledger_save(s, {"type": "WITHDRAW", "date": "2026-02-10", "amount": 350.0})
    try:
        store.ledger_delete(s, 9)
        e = None
    except L.LedgerError as x:
        e = str(x)
    check(e is not None and e.startswith("ลบไม่ได้") and "2026-02-10" in e and "#9" in e,
          "refused, naming the withdrawal it would overdraw and the deposit", str(e))
    check(any(x["id"] == 9 for x in s["ledger"]["txns"]), "the deposit is still there")


def test_legacy_overdrawn_edit():
    print("3 a book already overdrawn: an edit that makes nothing worse is accepted")
    s = _store()
    s["ledger"]["txns"].append({"id": 7, "type": "BUY", "date": "2026-01-20", "ticker": "BBB", "shares": 3, "price": 100.0})
    s["ledger"]["next_id"] = 8
    store._apply_ledger(s)                      # saved before this check: the withdrawal is now short 200
    w = next(x for x in s["ledger"]["txns"] if x["type"] == "WITHDRAW")
    check(_save(s, dict(w, thb=13600)) is None, "adding the baht amount to the overdrawn withdrawal is accepted")
    check(next(x for x in s["ledger"]["txns"] if x["id"] == w["id"]).get("thb") == 13600, "and kept")
    e = _save(s, dict(w, amount=450.0))
    check(e is not None and "ถอน $450" in e, "deepening it is refused", str(e))
    check(_save(s, dict(w, amount=150.0)) is None, "reducing it is accepted")


def test_new_withdrawal():
    print("4 a new withdrawal beyond the cash is refused; one within it saved")
    s = _store()
    e = _save(s, {"type": "WITHDRAW", "date": "2026-02-15", "amount": 200.0})
    check(e is not None and "ถอน $200 วันที่ 2026-02-15" in e and "$100" in e, "refused, naming the cash", str(e))
    check(_save(s, {"type": "WITHDRAW", "date": "2026-02-15", "amount": 100.0}) is None, "exactly the cash is saved")
    e = _save(s, {"type": "WITHDRAW", "date": "2026-01-10", "amount": 100.0})
    check(e is not None and "2026-02-15" in e, "an earlier withdrawal that overdraws a later one is refused", str(e))


if __name__ == "__main__":
    run_suite(globals(), "ALL FIX2 L C13 OVERDRAW TESTS PASSED")
