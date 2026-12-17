"""
test_fix_l2_no_regression_fixture — review finding A7, test part (fix L2).

test_no_regression checks the endpoints on the pinned fixture tests/fixtures/
no_regression/portfolio.json, whatever the user's own store holds: a stand-in user
store that has traded into another name is put where the harness looks for
data/portfolio.json, and the suite still runs on the fixture's three names.
"""
import hashlib
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import _harness
from tests._harness import check, run_suite

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "no_regression", "portfolio.json")


def _sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _stand_in_user_store():
    """A user's store after a trade: a name the fixture does not hold. store.load()
    fills the keys left out."""
    s = {"holdings": {"USERX": {"shares": 7, "avg_cost": 10.0, "added": "2026-12-01"}},
         "facts": {"USERX": {"price": 12.0, "sector": "Energy", "currency": "USD"}}}
    path = os.path.join(tempfile.mkdtemp(prefix="user_store_"), "portfolio.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(s, fh)
    return path


# Where the harness looks for data/portfolio.json, before anything imports the suite.
_harness.REAL_STORE = _stand_in_user_store()


def test_suite_reads_the_fixture_not_the_user_store():
    print("1 test_no_regression runs on the pinned fixture, not the user's store")
    import store
    import tests.test_no_regression as T
    check(_sha(store.PATH) == _sha(FIXTURE), "the suite's store starts as the pinned fixture",
          f"store.PATH={store.PATH}")
    rows = json.loads(T.app.api_portfolio().body)["rows"]
    tickers = sorted(r["ticker"] for r in rows)
    check(tickers == ["FIXA", "FIXB", "FIXC"], "the portfolio endpoint shows the fixture's names", str(tickers))
    for name in ("test_existing_endpoint_contracts", "test_risk_does_not_modify_portfolio_json",
                 "test_risk_payload_shape"):
        try:
            getattr(T, name)()
            check(True, f"{name} passes on the fixture")
        except AssertionError as e:
            check(False, f"{name} passes on the fixture", str(e)[:200])
    risk = json.loads(T.app.api_risk(enrich="free").body)
    check(risk["status"] == "ok", "the risk payload is built (the fixture's names are priced), not skipped",
          str(risk.get("status")))


if __name__ == "__main__":
    run_suite(globals(), "ALL L2 NO-REGRESSION FIXTURE TESTS PASSED")
