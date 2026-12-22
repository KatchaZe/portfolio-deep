"""Value-driver sources (plan step 4): POST /api/override/driver, the watchlist plumbing,
and the FV-tracking explanation of a pick.

Offline; the store is an isolated temp copy (tests._harness.isolate_store)."""
import copy
import inspect
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._harness import check, cut_network, isolate_store, run_suite   # noqa: E402

cut_network()
STORE_PATH = isolate_store()
logging.disable(logging.WARNING)

import store                                                    # noqa: E402
from domain import fv_track                                     # noqa: E402


def test_endpoint_sets_and_clears_a_pick():
    from fastapi.testclient import TestClient
    import app as app_mod
    with store.transaction() as s:
        for k, v in copy.deepcopy(store._DEFAULT).items():
            s[k] = v
        store.set_holding(s, "MSFT", 1, 300.0)
    c = TestClient(app_mod.app)
    for q in ("driver=growth&source=12%25", "driver=growth&source=industry",
              "driver=wacc&source=rule", "driver=roic&source=RULE"):
        r = c.post("/api/override/driver?ticker=MSFT&" + q)
        check(r.status_code == 422, f"{q}: refused", f"{r.status_code} {r.text}")
    r = c.post("/api/override/driver?ticker=%24%24&driver=roic&source=wacc")
    check(r.status_code == 422, "an invalid ticker is refused", r.text)
    r = c.post("/api/override/driver?ticker=msft&driver=roic&source=wacc&reason=no%20moat%20forever")
    b = r.json()
    check(r.status_code == 200 and b["override"]["value"] == "wacc" and b["ticker"] == "MSFT"
          and "Run Fundamental Refresh" in b["note"], "a pick is saved; the note says when it applies", r.text)
    ov = store.overrides_of(store.load(), "MSFT")
    check(ov.get("driver_roic", {}).get("reason") == "no moat forever", "kept with its reason", str(ov))
    r = c.post("/api/override/driver?ticker=MSFT&driver=roic&source=")
    check(r.status_code == 200 and r.json()["override"] is None
          and "driver_roic" not in store.overrides_of(store.load(), "MSFT"), "an empty source clears it")


def test_watchlist_values_with_the_same_picks():
    from pipeline import watchlist
    check("overrides" in inspect.signature(watchlist.fetch_watchlist).parameters
          and "overrides" in inspect.signature(watchlist.analyze_row).parameters,
          "the watchlist run takes the store's overrides")
    src = inspect.getsource(watchlist.analyze_row)
    check('"overrides": overrides' in src, "and hands them to fundamentals.analyze")
    import app as app_mod
    check("overrides=s0.get(\"overrides\")" in inspect.getsource(app_mod.api_watch_run),
          "/api/watchlist/run passes them")


def test_fv_track_explains_a_pick():
    dcf = {"sources": {"drivers": {"roic": {"default": "rule", "used": "wacc"},
                                   "growth": {"default": "consensus", "used": "consensus"}}}}
    check(fv_track.driver_picks(dcf) == {"roic": "wacc"}, "only picks away from the default are kept")
    a = {"date": "2026-12-20", "fv": 490.0, "method": "FCFF DCF", "inputs": {}, "picks": {}}
    b = {"date": "2026-12-22", "fv": 378.0, "method": "FCFF DCF", "inputs": {}, "picks": {"roic": "wacc"}}
    ex = fv_track.explain(a, b)
    check(not ex["unexplained"] and any("terminal ROIC" in d and "wacc" in d for d in ex["drivers"]),
          "a 23% drop from a pick is explained by it", str(ex))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_value_drivers_api PASSED")
