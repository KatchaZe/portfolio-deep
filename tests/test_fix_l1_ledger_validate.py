"""
test_fix_l1_ledger_validate — review findings A5 and A6 (fix L1).

  1 A WITHDRAW of more than the cash on the ledger is refused, naming the cash, and the
    refusal reaches the API as a 422 with the reason; the store keeps its old cash.
  2 A date more than FUTURE_SLACK_DAYS after today is refused; today + 1 is accepted.
  3 inf / NaN in any numeric field is refused.
  4 A price jump by a split-like ratio with no SPLIT between the trades is listed in
    `warnings` (book and view); a recorded SPLIT, or an ordinary move, lists nothing.
  5 Selling a split-like multiple of the holding names the missing SPLIT in the error.
"""
import datetime as dt
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import store
from domain import ledger as L
from tests._harness import check, run_suite

TODAY = dt.date(2026, 11, 11)


def _refused(fn, *a, **k):
    try:
        fn(*a, **k)
    except L.LedgerError as e:
        return str(e)
    return None


def test_withdraw_beyond_cash_refused():
    print("1 a withdrawal larger than the cash is refused")
    tx = [{"id": 1, "type": "DEPOSIT", "date": "2026-01-02", "amount": 1000.0},
          {"id": 2, "type": "BUY", "date": "2026-01-03", "ticker": "AAA", "shares": 5, "price": 100},
          {"id": 3, "type": "WITHDRAW", "date": "2026-01-04", "amount": 600.0}]
    err = _refused(L.replay, tx, refuse_overdraw=True)
    check(err is not None and "เกินเงินสดในบัญชี $500 " in err, "withdraw 600 with 500 cash -> LedgerError naming the cash", str(err))
    ok = tx[:2] + [{"id": 3, "type": "WITHDRAW", "date": "2026-01-04", "amount": 500.0}]
    check(_refused(L.replay, ok, refuse_overdraw=True) is None and abs(L.replay(ok)["cash"]) < 1e-9, "withdrawing exactly the cash is fine")
    same_day = tx[:2] + [{"id": 3, "type": "SELL", "date": "2026-01-04", "ticker": "AAA", "shares": 5, "price": 100},
                         {"id": 4, "type": "WITHDRAW", "date": "2026-01-04", "amount": 1000.0}]
    check(_refused(L.replay, same_day, refuse_overdraw=True) is None, "a same-day sell funds the withdrawal (withdrawals replay last)")

    old = L.replay(tx)                       # saved before this check: still replays, with a warning
    check([w["kind"] for w in old["warnings"]] == ["overdrawn"], "an overdrawn withdrawal already in the history -> warning, not a crash", str(old["warnings"]))

    import app
    import store_sync
    from sources import gdrive_store
    gdrive_store.enabled = lambda: False
    store_sync.mark_local_edit = lambda: None
    store.today = lambda: TODAY.isoformat()
    with tempfile.TemporaryDirectory() as d:
        config.DATA_DIR, store.PATH = d, os.path.join(d, "portfolio.json")
        store.save(json.loads(json.dumps(store._DEFAULT)))
        body = lambda r: json.loads(r.body) if hasattr(r, "body") else r
        status = lambda r: getattr(r, "status_code", 200)
        r = app.api_ledger_txn(app.Txn(type="DEPOSIT", date="2026-11-10", amount=1000))
        check(body(r)["ledger"]["cash"] == 1000.0, "deposit via API")
        r = app.api_ledger_txn(app.Txn(type="WITHDRAW", date="2026-11-11", amount=5000))
        check(status(r) == 422 and "เกินเงินสดในบัญชี $1,000 " in body(r).get("error", ""),
              "overdrawing withdraw -> 422 with the reason", f"{status(r)} {body(r)}")
        led = app.api_ledger()
        check(led["cash"] == 1000.0 and led["principal_usd"] == 1000.0,
              "the refused withdraw leaves cash and principal as they were", str((led["cash"], led["principal_usd"])))
        r = app.api_ledger_txn(app.Txn(type="DEPOSIT", date="2099-01-01", amount=10))
        check(status(r) == 422 and "อนาคต" in body(r).get("error", ""), "future date -> 422 with the reason", str(status(r)))
        store_sync.wait_push(timeout=5.0)


def test_future_dates_refused():
    print("2 dates after tomorrow are refused")
    dep = lambda day: {"type": "DEPOSIT", "date": day, "amount": 5}
    check(_refused(L.validate, dep("2026-11-11"), today=TODAY) is None, "today accepted")
    check(_refused(L.validate, dep("2026-11-12"), today=TODAY) is None, "tomorrow accepted (Bangkok runs ahead of the server)")
    err = _refused(L.validate, dep("2026-11-13"), today=TODAY)
    check(err is not None and "อนาคต" in err, "two days ahead refused", str(err))
    check(_refused(L.validate, dep("2999-01-01")) is not None, "far future refused with the server's own clock")


def test_non_finite_refused():
    print("3 inf / NaN are refused")
    inf, nan = float("inf"), float("nan")
    buy = {"type": "BUY", "date": "2026-01-01", "ticker": "X", "shares": 1, "price": 1}
    for field, v, t in (("amount", inf, {"type": "DEPOSIT", "date": "2026-01-01", "amount": 1}),
                        ("price", inf, buy), ("fee", inf, buy), ("fee", nan, buy),
                        ("thb", nan, {"type": "DEPOSIT", "date": "2026-01-01", "amount": 5}),
                        ("ratio", inf, {"type": "SPLIT", "date": "2026-01-01", "ticker": "X", "ratio": 2}),
                        ("mkt_price", inf, {"type": "OPEN", "date": "2026-01-01", "ticker": "X", "shares": 1, "price": 1}),
                        ("withheld", nan, {"type": "DIVIDEND", "date": "2026-01-01", "ticker": "X", "amount": 1})):
        err = _refused(L.validate, dict(t, **{field: v}), today=TODAY)
        check(err is not None and "ตัวเลขจริง" in err, f"{t['type']} with {field}={v} refused", str(err))


def test_missing_split_warned():
    print("4 a split-sized price jump with no SPLIT is warned, not refused")
    base = [{"id": 1, "type": "DEPOSIT", "date": "2026-01-02", "amount": 10000.0},
            {"id": 2, "type": "BUY", "date": "2026-01-03", "ticker": "AAA", "shares": 10, "price": 400}]
    jump = base + [{"id": 3, "type": "BUY", "date": "2026-02-01", "ticker": "AAA", "shares": 10, "price": 101}]
    b = L.replay(jump)
    w = b["warnings"]
    check(len(w) == 1 and w[0]["ticker"] == "AAA" and w[0]["ratio"] == 4 and w[0]["date"] == "2026-02-01"
          and "SPLIT" in w[0]["message"], "400 -> 101 warns of a 4-for-1 split", str(w))
    check(L.holdings(b)["AAA"]["shares"] == 20, "a warning refuses nothing")
    v = L.view(b, {"AAA": 100.0}, "2026-07-01")
    check(v["warnings"] == w, "the warning is in the Performance tab's view")
    split = base + [{"id": 4, "type": "SPLIT", "date": "2026-01-20", "ticker": "AAA", "ratio": 4}] + jump[2:]
    check(L.replay(split)["warnings"] == [], "a recorded 4-for-1 SPLIT -> no warning")
    sold_out = base + [{"id": 5, "type": "SELL", "date": "2026-01-10", "ticker": "AAA", "shares": 10, "price": 410},
                       {"id": 6, "type": "SPLIT", "date": "2026-01-20", "ticker": "AAA", "ratio": 4}] + jump[2:]
    check(L.replay(sold_out)["warnings"] == [], "a SPLIT while sold out still moves the reference price")
    move = base + [{"id": 3, "type": "BUY", "date": "2026-06-01", "ticker": "AAA", "shares": 1, "price": 330}]
    check(L.replay(move)["warnings"] == [], "an ordinary 18% move -> no warning")
    rev = base + [{"id": 3, "type": "SELL", "date": "2026-02-01", "ticker": "AAA", "shares": 1, "price": 4000}]
    w = L.replay(rev)["warnings"]
    check(len(w) == 1 and abs(w[0]["ratio"] - 0.1) < 1e-12 and "รวมหุ้น 10:1" in w[0]["message"],
          "400 -> 4000 warns of a 1-for-10 reverse split", str(w))
    opened = [{"id": 1, "type": "OPEN", "date": "2026-01-02", "ticker": "BBB", "shares": 3, "price": 50, "mkt_price": 900},
              {"id": 2, "type": "SELL", "date": "2026-03-01", "ticker": "BBB", "shares": 1, "price": 300}]
    w = L.replay(opened)["warnings"]
    check(len(w) == 1 and w[0]["ratio"] == 3, "an OPEN's market price is the first reference (900 -> 300)", str(w))


def test_oversell_names_missing_split():
    print("5 selling a split multiple of the holding names the SPLIT")
    tx = [{"id": 1, "type": "BUY", "date": "2026-01-03", "ticker": "AAA", "shares": 10, "price": 400},
          {"id": 2, "type": "SELL", "date": "2026-06-01", "ticker": "AAA", "shares": 40, "price": 100}]
    err = _refused(L.replay, tx, refuse_overdraw=True)
    check(err is not None and "เกินที่ถือ (10 หุ้น)" in err and "เพิ่มรายการ SPLIT" in err, "4x the holding -> hint", str(err))
    tx[1]["shares"] = 13
    err = _refused(L.replay, tx, refuse_overdraw=True)
    check(err is not None and "SPLIT" not in err, "an ordinary oversell -> no hint", str(err))


if __name__ == "__main__":
    run_suite(globals(), "ALL L1 LEDGER VALIDATION TESTS PASSED")
