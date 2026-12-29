"""Round 3, review C17 (+ N11): the young DCF's margin-target year survives a refresh and the
user can set it.

Round 2 let the engine read FinancialFacts.young_margin_year, but nothing set it, and a
refresh rebuilds the facts from the sources, so any value put there was lost. Now the store
keeps per-ticker overrides (store["overrides"][TICKER]["young_margin_year"] = {value,
set_on, reason}), every refresh puts them on the facts before the engine runs, the card
shows the year in use and its source, and POST /api/override/young_margin_year sets or
clears it. N11: NaN / inf used to remove the young DCF instead of falling back to 10.

Offline; the store is an isolated temp copy (tests._harness.isolate_store)."""
import contextlib
import copy
import io
import json
import logging
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._harness import check, cut_network, isolate_store, need_node   # noqa: E402

cut_network()
STORE_PATH = isolate_store()
logging.disable(logging.WARNING)     # the offline source fallbacks log every refused fetch

import store                                                    # noqa: E402
from domain import facts as facts_mod                           # noqa: E402
from domain.facts import FinancialFacts                         # noqa: E402
from domain.engine.deep_v82 import DeepV82Engine                # noqa: E402
from tests.test_young_dcf import PREPROFIT                      # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRY = {"value": 5, "set_on": "2026-12-19", "reason": "ramp like peers"}


def _young(ff):
    with contextlib.redirect_stdout(io.StringIO()):
        v = DeepV82Engine().evaluate(ff, rf=0.045)
    return v.young_dcf, v


def test_override_value_rules():
    ok = [facts_mod.override_value("young_margin_year", v) for v in (5, "5", 5.0, 1, 10)]
    check(ok == [5, 5, 5, 1, 10], "a whole year 1-10, as a number or text, is kept as an int", str(ok))
    for bad in (0, 11, 5.5, "x", None, True, float("nan"), float("inf"), "nan"):
        try:
            facts_mod.override_value("young_margin_year", bad)
            check(False, f"{bad!r} is refused")
        except ValueError:
            check(True, f"{bad!r} is refused")
    try:
        facts_mod.override_value("wacc", 0.08)
        check(False, "a field not in OVERRIDE_FIELDS cannot be overridden")
    except ValueError:
        check(True, "a field not in OVERRIDE_FIELDS cannot be overridden")


def test_apply_overrides_and_card_source():
    ff = facts_mod.apply_overrides(FinancialFacts("YOUNGCO", **PREPROFIT),
                                   {"young_margin_year": dict(ENTRY)})
    check(ff.young_margin_year == 5 and ff.overrides.get("young_margin_year", {}).get("set_on") == "2026-12-19",
          "the override is put on the facts, with its entry", str((ff.young_margin_year, ff.overrides)))
    check(ff.provenance.get("young_margin_year") == "override (set 2026-12-19)",
          "provenance says it is the user's override", str(ff.provenance.get("young_margin_year")))
    y, _ = _young(ff)
    src = (y or {}).get("inputs", {}).get("margin_year_src")
    check(y and y["inputs"]["margin_year"] == 5, "the young DCF runs year 5", str(y and y["inputs"]))
    check(src == {"kind": "override", "set_on": "2026-12-19", "reason": "ramp like peers"},
          "the card gets the source: override, its date and reason", str(src))
    y10, _ = _young(FinancialFacts("YOUNGCO", **PREPROFIT))
    check(y10["inputs"]["margin_year_src"] == {"kind": "default"} and y10["inputs"]["margin_year"] == 10,
          "no override: year 10, source default", str(y10["inputs"].get("margin_year_src")))
    bad = facts_mod.apply_overrides(FinancialFacts("YOUNGCO", **PREPROFIT),
                                    {"young_margin_year": {"value": 42, "set_on": "2026-12-19"}})
    check(bad.young_margin_year is None and any("not used" in f for f in bad.flags),
          "a stored value that no longer validates is not used, and the card says so", str(bad.flags))


def test_nan_and_inf_fall_back_to_ten():
    for raw in (float("nan"), float("inf")):
        y, v = _young(FinancialFacts("YOUNGCO", **PREPROFIT, young_margin_year=raw))
        check(y is not None and y["inputs"]["margin_year"] == 10,
              f"{raw!r}: the young DCF still runs, on year 10 (review N11)",
              str([f for f in v.flags if "young" in f]))
        check(y is not None and y["inputs"]["margin_year_src"].get("kind") == "default"
              and "refused" in y["inputs"]["margin_year_src"],
              f"{raw!r}: the source says the value was refused", str(y and y["inputs"].get("margin_year_src")))


def test_store_set_and_clear():
    s = copy.deepcopy(store._DEFAULT)
    e = store.set_override(s, " youngco ", "young_margin_year", "7", "x" * 300)
    check(s["overrides"]["YOUNGCO"]["young_margin_year"] is e and e["value"] == 7
          and e["set_on"] == store.today() and len(e["reason"]) == store.OVERRIDE_REASON_MAX,
          "set_override stores {value, set_on today, reason (capped)} under the clean ticker", str(e))
    for args in (("YOUNGCO", "young_margin_year", 11), ("$$", "young_margin_year", 5),
                 ("YOUNGCO", "growth", 5)):
        try:
            store.set_override(s, *args)
            check(False, f"set_override{args} is refused")
        except ValueError:
            check(True, f"set_override{args} is refused")
    store.set_holding(s, "YOUNGCO", 10, 5.0)
    store.remove_holding(s, "YOUNGCO")
    check(store.overrides_of(s, "YOUNGCO").get("young_margin_year", {}).get("value") == 7,
          "removing the holding keeps the user's setting (like a revenue mix)")
    store.clear_override(s, "YOUNGCO", "young_margin_year")
    check("YOUNGCO" not in s["overrides"], "clearing the last override removes the ticker's entry",
          str(s["overrides"]))


def test_refresh_keeps_the_override():
    """API set -> refresh -> the card's row: the fake analyze stands in for the network,
    and does what analyze does at its end (apply the overrides it is given, then value)."""
    from fastapi.testclient import TestClient
    import app as app_mod
    from pipeline import fundamentals
    with store.transaction() as s:
        for k, v in copy.deepcopy(store._DEFAULT).items():
            s[k] = v
        store.set_holding(s, "YOUNGCO", 10, 5.0)
    client = TestClient(app_mod.app)
    for q, want in (("year=11", 422), ("year=abc", 422), ("year=nan", 422), ("year=5.5", 422)):
        r = client.post("/api/override/young_margin_year?ticker=YOUNGCO&" + q)
        check(r.status_code == want and "1–10" in r.json().get("error", ""),
              f"{q}: refused with the Thai message", f"{r.status_code} {r.text}")
    r = client.post("/api/override/young_margin_year?ticker=%24%24&year=5")
    check(r.status_code == 422, "an invalid ticker is refused", r.text)
    r = client.post("/api/override/young_margin_year?ticker=youngco&year=5&reason=ramp")
    body = r.json()
    check(r.status_code == 200 and body["override"]["value"] == 5 and body["ticker"] == "YOUNGCO"
          and "Run Fundamental Refresh" in body["note"], "year 5 is saved; the note says when it applies",
          r.text)
    row = next(x for x in client.get("/api/portfolio").json()["rows"] if x["ticker"] == "YOUNGCO")
    check(row.get("overrides", {}).get("young_margin_year", {}).get("value") == 5,
          "the portfolio row carries the waiting setting for the card", str(row.get("overrides")))

    seen = {}

    def fake_analyze(t, rf, fmp_key="", rf_live=True, roc_table=None, quota_left=None, prev=None,
                     overrides=None):
        seen[t] = overrides
        ff = facts_mod.apply_overrides(FinancialFacts(t, **PREPROFIT), overrides)
        with contextlib.redirect_stdout(io.StringIO()):
            return ff, DeepV82Engine().evaluate(ff, rf=rf), 0

    saved = (fundamentals.analyze, fundamentals.yahoo.fetch_treasury_10y,
             fundamentals.damodaran.fetch_roc_table, fundamentals.refresh_implied_erp,
             app_mod.daily_mod.fetch_daily)
    fundamentals.analyze = fake_analyze
    fundamentals.yahoo.fetch_treasury_10y = lambda **k: (0.045, True)
    fundamentals.damodaran.fetch_roc_table = lambda **k: {}
    fundamentals.refresh_implied_erp = lambda: None
    app_mod.daily_mod.fetch_daily = lambda *a, **k: {}
    try:
        for n in (1, 2):
            r = client.post("/api/refresh")
            check(r.status_code == 200, f"refresh {n} runs", r.text[-300:])
            check((seen.get("YOUNGCO") or {}).get("young_margin_year", {}).get("value") == 5,
                  f"refresh {n}: the stored override reaches analyze", str(seen.get("YOUNGCO")))
            row = next(x for x in r.json()["view"]["rows"] if x["ticker"] == "YOUNGCO")
            inp = (row.get("young_dcf") or {}).get("inputs") or {}
            check(inp.get("margin_year") == 5 and (inp.get("margin_year_src") or {}).get("kind") == "override",
                  f"refresh {n}: the card's young DCF used year 5, from the override", str(inp.get("margin_year_src")))
        r = client.post("/api/override/young_margin_year?ticker=YOUNGCO&year=")
        check(r.status_code == 200 and r.json()["override"] is None, "an empty year clears it", r.text)
        r = client.post("/api/refresh")
        row = next(x for x in r.json()["view"]["rows"] if x["ticker"] == "YOUNGCO")
        inp = (row.get("young_dcf") or {}).get("inputs") or {}
        check(inp.get("margin_year") == 10 and inp.get("margin_year_src") == {"kind": "default"},
              "after clearing, the next refresh is back on year 10 (default)", str(inp))
    finally:
        (fundamentals.analyze, fundamentals.yahoo.fetch_treasury_10y,
         fundamentals.damodaran.fetch_roc_table, fundamentals.refresh_implied_erp,
         app_mod.daily_mod.fetch_daily) = saved
    check(store.PATH == STORE_PATH and os.path.dirname(STORE_PATH) != os.path.join(ROOT, "data"),
          "the suite wrote only its isolated store")


def test_analyze_applies_overrides_offline():
    """The real analyze (all sources unreachable offline) puts the override on the facts."""
    from pipeline import fundamentals
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        ff, _v, _c = fundamentals.analyze("ZZYOUNG", 0.045, overrides={"young_margin_year": dict(ENTRY)})
    check(ff.young_margin_year == 5 and ff.overrides.get("young_margin_year", {}).get("value") == 5,
          "analyze applies the overrides it is given before the engine runs",
          str((ff.young_margin_year, ff.overrides)))


def _render(row):
    need_node()
    js = ""
    for f in ("format.js", "card_value.js"):
        with open(os.path.join(ROOT, "static", "js", f), encoding="utf-8") as fh:
            js += fh.read() + "\n"
    js = ("const document={getElementById:()=>null,addEventListener:()=>{}};const window={};"
          "const localStorage={getItem:()=>null,setItem:()=>{}};\n" + js
          + "\nconsole.log(JSON.stringify(youngYearControl(%s)));\n" % json.dumps(row))
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
    return r.returncode, (json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else r.stderr[-600:])


def test_card_control():
    y, _ = _young(facts_mod.apply_overrides(FinancialFacts("YOUNGCO", **PREPROFIT),
                                            {"young_margin_year": dict(ENTRY)}))
    y = json.loads(json.dumps(y))
    rc, html = _render({"ticker": "YOUNGCO", "young_dcf": y, "overrides": {"young_margin_year": ENTRY}})
    check(rc == 0, "the control renders under node", str(html))
    if rc:
        return
    check("ปีที่ margin ถึงเป้า: <b>ปี 5 · ตั้งเองเมื่อ 2026-12-19 — ramp like peers</b>" in html,
          "it shows the year in use and its source (override, date, reason)", html)
    check('<option value="5" selected>ปี 5</option>' in html and 'ค่าเริ่ม (ปี 10)' in html,
          "the select offers default and years 1-10, on the stored year", html)
    check("saveYoungYear('YOUNGCO','YOUNGCO')" in html and 'for="ymys-YOUNGCO"' in html
          and 'role="status"' in html, "the button saves; the select is labelled; the note is a live status", html)
    check("มีผลเมื่อกด" not in html, "nothing is waiting when the refresh already used the setting", html)
    later = dict(ENTRY, value=3, set_on="2026-12-20")
    rc, html = _render({"ticker": "YOUNGCO", "young_dcf": y, "overrides": {"young_margin_year": later}})
    check("ตั้งไว้ปี 3 (2026-12-20) · มีผลเมื่อกด Run Fundamental Refresh ครั้งถัดไป" in html,
          "a setting saved since the refresh is shown as waiting", html)
    y10, _ = _young(FinancialFacts("YOUNGCO", **PREPROFIT))
    rc, html = _render({"ticker": "YOUNGCO", "young_dcf": json.loads(json.dumps(y10)), "overrides": {}})
    check("<b>ปี 10 · ค่าเริ่ม</b>" in html and '<option value="" selected>' in html,
          "no override: year 10 (default), the default option selected", html)
    rc, html = _render({"ticker": "YOUNGCO", "young_dcf": y})
    check("<select" not in html and "ปีที่ margin ถึงเป้า: ปี 5" in html,
          "a watchlist row (no overrides from the server) shows the year without the control", html)


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX3 E C17 YOUNG YEAR OVERRIDE OK")
