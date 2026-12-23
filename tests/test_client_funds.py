"""Client funds (plan step 5, the full rule Katcha picked on 2026-12-23).

A payments or payroll firm's customer money comes with an equal debt to the customers,
so the part of that debt that restricted cash and segregated customer funds do not
cover is taken out of cash (and cash_prior, and each invested-capital year) on the
same balance-sheet date. MELI's FY2025 10-K: funds payable to customers 13,029M,
restricted cash 9,867M -> 3,162M out of cash and short-term investments.

The MSFT fixture stands in for the filer; the client-funds lines are added to it the way
filers tag them (the liability in the company's own namespace)."""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                   # noqa: E402
from sources import sec_edgar as S              # noqa: E402
from tests._harness import check, run_suite     # noqa: E402

CF = json.load(open(os.path.join(config.FIXTURE_DIR, "MSFT", "sec_companyfacts.json")))
BASE = S.extract(copy.deepcopy(CF))
_cash = CF["facts"]["us-gaap"]["CashAndCashEquivalentsAtCarryingValue"]["units"]["USD"]
LAST = max(_cash, key=lambda e: (e["end"], e.get("filed", "")))
D = LAST["end"]


def _inst(val, end=D):
    return {"end": end, "val": val, "form": LAST.get("form"), "filed": LAST.get("filed"),
            "fy": LAST.get("fy"), "fp": LAST.get("fp"), "accn": LAST.get("accn")}


def _with(liab=None, restricted=None, segregated=None, liab_name="FundsPayableToCustomers"):
    cf = copy.deepcopy(CF)
    own = cf["facts"].setdefault("msft", {})
    if liab is not None:
        own[liab_name] = {"units": {"USD": [_inst(liab)]}}
    if segregated is not None:
        own["FundsHeldForClients"] = {"units": {"USD": [_inst(segregated)]}}
    if restricted is not None:
        cf["facts"]["us-gaap"]["RestrictedCashAndCashEquivalentsAtCarryingValue"] = {
            "units": {"USD": [_inst(restricted)]}}
    return S.extract(cf)


def _flags(out):
    return [f for f in out["xbrl_flags"] if "client funds" in f]


def test_uncovered_customer_money_leaves_cash():
    out = _with(liab=13_029e6, restricted=9_867e6)
    check(abs((BASE["cash"] - out["cash"]) - 3_162e6) < 1, "MELI-like: 3,162M out of cash",
          f"{BASE['cash'] - out['cash']}")
    fl = _flags(out)
    check(len(fl) == 1 and "13,029M" in fl[0] and "3,162M" in fl[0] and "taken out of cash" in fl[0],
          "one flag names what was owed and what was taken", str(fl))
    ic = out.get("ic_components_dated") or {}
    if D in ic:
        check(abs((BASE["ic_components_dated"][D]["cash"] - ic[D]["cash"]) - 3_162e6) < 1,
              "the invested-capital year on that date loses the same amount")


def test_fully_covered_takes_nothing():
    out = _with(liab=9_000e6, restricted=9_867e6)
    check(out["cash"] == BASE["cash"] and not _flags(out), "restricted cash covers it: cash as filed")


def test_segregated_funds_count_as_backing():
    out = _with(liab=30_000e6, segregated=30_000e6, liab_name="ClientFundsObligations")
    check(out["cash"] == BASE["cash"], "payroll-style: funds held for clients cover the obligation",
          str(_flags(out)))


def test_no_backing_line_leaves_cash_and_says_so():
    out = _with(liab=13_029e6)
    fl = _flags(out)
    check(out["cash"] == BASE["cash"], "no restricted or segregated line read: cash as filed")
    check(len(fl) == 1 and "no restricted cash or segregated" in fl[0], "with a warning", str(fl))


def test_big_restricted_cash_without_a_liability_line_is_flagged():
    out = _with(restricted=BASE["cash"])
    fl = _flags(out)
    check(out["cash"] == BASE["cash"] and len(fl) == 1 and "no customer-funds liability line" in fl[0],
          "restricted cash >= half of cash and no liability read: a note, cash unchanged", str(fl))
    out = _with(restricted=1e6)
    check(not _flags(out), "a small restricted balance says nothing")


def test_more_owed_than_cash_floors_at_zero():
    out = _with(liab=BASE["cash"] * 3, restricted=0.0)
    check(out["cash"] == 0 and any("cash read as 0" in f for f in out["xbrl_flags"]),
          "customer money above cash and securities: cash 0, flagged")


def test_generic_names_are_not_customer_money():
    out = _with(liab=13_029e6, restricted=9_867e6, liab_name="AmountsDueToCustomers")
    check(out["cash"] == BASE["cash"], "a contractor's 'amounts due to customers' is not read")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_client_funds PASSED")
