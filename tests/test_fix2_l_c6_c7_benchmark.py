"""
test_fix2_l_c6_c7_benchmark — round 2 review findings C6 (= U4) and C7.

  1 C6: a NAV log that starts before the SPY fetch window gets total-return levels
    from the first date the fetch covers, chained from there; earlier periods stay
    price return; the payload says "mixed" and from which date (before: no level ever,
    the whole log price return)
  2 C7: SPY's dividends are reinvested net of config.DIVIDEND_WITHHOLDING (the rate the
    ledger books the owner's US dividends at), read at view time
  3 C7: when the NAV holds no recorded dividends for the span (no ledger, a ledger
    started later, no DIVIDEND entry) a note says the comparison favours SPY and by how
    much; a DIVIDEND entry in the span removes it
  4 U4: the strip tile and the ledger tab say which SPY return it is, with the notes
"""
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import store
import store_sync
from pipeline import performance
from tests._harness import check, run_suite
from tests.test_fix2_l_u6_thai_messages import run_js



def _store():
    store_sync.mark_local_edit = lambda: None      # no Drive push from a test
    s = copy.deepcopy(store._DEFAULT)
    s["holdings"] = {"A": {"shares": 10.0, "avg_cost": 10.0, "added": "2024-01-02"}}
    s["momentum"] = {"A": {"price": 10.0, "price_date": "2024-01-02"}}
    return s


def _day(s, day, nav_px, spy, adj=None):
    """One daily commit: A at `nav_px`, SPY closing `spy`, the fetch `adj` {date: close}."""
    s["momentum"]["A"].update(price=nav_px, price_date=day)
    s["market"] = {"spy_close": spy, "as_of": day}
    fetch = ({"dates": sorted(adj), "closes": [adj[d] for d in sorted(adj)], "dividend_adjusted": True}
             if adj else None)
    return performance.record(s, spy_adj=fetch)


def _old_log_store():
    """Log from 2024-01-02 (SPY 50), then 2026-12-15..17 with a fetch that starts 2026-12-15."""
    s = _store()
    _day(s, "2024-01-02", 10.0, 50.0)
    del s["performance"]["nav"][0]["spy_tr"]          # logged before B8
    adj = {"2026-12-15": 100.0}
    _day(s, "2026-12-15", 20.0, 100.0)                 # a run whose fetch failed: no level
    adj.update({"2026-12-16": 101.0})
    _day(s, "2026-12-16", 20.2, 101.0, adj)
    adj.update({"2026-12-17": 102.01})
    _day(s, "2026-12-17", 20.402, 102.01, adj)
    return s


def test_old_log_gets_total_return_from_the_fetch_start():
    print("1 a log older than the fetch: total return from the first covered date")
    s = _old_log_store()
    tr = [e.get("spy_tr") for e in s["performance"]["nav"]]
    check(tr[0] is None and tr[1:] == [100.0, 101.0, 102.01], "levels from 2026-12-15 on, none before", str(tr))
    v = performance.view(s)
    check(v["benchmark"] == "mixed" and v["benchmark_tr_from"] == "2026-12-15", "payload: mixed, from 2026-12-15",
          str({k: v.get(k) for k in ("benchmark", "benchmark_tr_from", "benchmark_note")}))
    # price 50 -> 100 (+100%), then +1% and +1% total return (no dividend in the fetch)
    check(v["spy_pct"] == 104.02 and v["twr_pct"] == 104.02, "SPY +100% price then +2.01% TR = +104.02%", str(v))
    check("2026-12-15" in v["benchmark_note"] and "ราคาอย่างเดียว" in v["benchmark_note"],
          "the note says from which date and that before it is price return", v.get("benchmark_note"))
    # a later run chains from the last level as before
    _day(s, "2026-12-18", 20.402, 103.0, {"2026-12-15": 100.0, "2026-12-16": 101.0, "2026-12-17": 102.01,
                                         "2026-12-18": 103.0})
    check(s["performance"]["nav"][-1]["spy_tr"] == 103.0 and performance.view(s)["benchmark"] == "mixed",
          "the next day gets its level too")


def _exdiv_store():
    """SPY 100 -> 99 on an ex-date that paid $1 (adjusted 100 -> 100): gross TR 0%."""
    s = _store()
    _day(s, "2026-11-02", 10.0, 100.0)
    _day(s, "2026-11-03", 10.0, 99.0, {"2026-11-02": 100.0, "2026-11-03": 100.0})
    return s


def test_spy_dividends_net_of_withholding():
    print("2 SPY's dividends reinvested net of the app's withholding rate")
    s = _exdiv_store()
    v = performance.view(s)
    check(v["benchmark"] == "total_return" and v["spy_pct"] == -0.15 and v["benchmark_withholding"] == 0.15,
          "15%: SPY keeps $0.85 of $1 -> -0.15%", str(v))
    old = config.DIVIDEND_WITHHOLDING
    try:
        config.DIVIDEND_WITHHOLDING = 0.30
        v = performance.view(s)
        check(v["spy_pct"] == -0.3 and v["benchmark_withholding"] == 0.3, "the rate is read from config (30% -> -0.30%)", str(v))
    finally:
        config.DIVIDEND_WITHHOLDING = old


def test_dividend_note():
    print("3 the note when the NAV has no recorded dividends")
    s = _exdiv_store()
    v = performance.view(s)
    n = v.get("dividend_note") or ""
    check(v.get("dividend_gap_pp") == 0.85 and "ยังไม่ได้เริ่ม ledger" in n and "0.85%" in n and "เอียงข้าง SPY" in n,
          "no ledger: favours SPY by 0.85%", str((v.get("dividend_gap_pp"), n)))
    store.today = lambda: "2026-11-01"
    s2 = copy.deepcopy(s)
    s2["holdings"], s2["cash"] = {}, {}
    store.ledger_save(s2, {"type": "DEPOSIT", "date": "2026-11-01", "amount": 100.0})
    s2["performance"] = s["performance"]
    n = performance.view(s2).get("dividend_note") or ""
    check("ไม่มีรายการ DIVIDEND" in n, "a ledger with no DIVIDEND in the span: noted", n)
    store.ledger_save(s2, {"type": "BUY", "date": "2026-11-01", "ticker": "A", "shares": 1, "price": 10.0})
    store.ledger_save(s2, {"type": "DIVIDEND", "date": "2026-11-03", "ticker": "A", "amount": 0.1})
    check("dividend_note" not in performance.view(s2), "a DIVIDEND entry in the span: no note")
    s2["ledger"]["started"] = "2026-11-03"
    n = performance.view(s2).get("dividend_note") or ""
    check("ledger เริ่ม 2026-11-03" in n, "a ledger started after the comparison began: noted", n)


def test_dashboard_says_which_spy():
    print("4 the strip tile and the ledger tab say which SPY return it is")
    pays = {"tr": performance.view(_exdiv_store()), "mixed": performance.view(_old_log_store())}
    s = _store()
    _day(s, "2026-11-02", 10.0, 100.0)
    _day(s, "2026-11-03", 10.0, 99.0)                  # no fetch: price return
    pays["price"] = performance.view(s)
    check(pays["price"]["benchmark"] == "price_return", "a log with a day missing its level: price return")
    code = ("(()=>{const els={};document.getElementById=id=>els[id]=els[id]||{innerHTML:'',style:{},hidden:false};"
            "const out={};for(const k of Object.keys(__in)){renderBenchmark(null,__in[k]);out[k]=els.benchmark.innerHTML;"
            "out[k+'_ledger']=ledgerHTML({performance:__in[k],positions:[],txns:[],closed:{}});}return out;})()")
    got = run_js(["format.js", "charts.js", "strip.js", "ledger.js"], code, pays)
    if got is None:
        return
    # round 3 (V2): the strip says the basis in a few words; the withholding and the notes
    # are on the ledger tab
    check("vs SPY รวมปันผล<" in got["tr"] and "หลังหักภาษี 15%" in got["tr_ledger"]
          and "เอียงข้าง SPY" in got["tr_ledger"] and "ราว 0.85%" in got["tr_ledger"],
          "total return: named, with the withholding and the dividend note", got["tr"])
    check("SPY ราคา→รวมปันผล (ตั้งแต่ 15 ธ.ค.)" in got["mixed"]
          and "ราคาอย่างเดียว" in got["mixed_ledger"], "mixed: from which date, and the price-return part", got["mixed"])
    check("SPY ราคาอย่างเดียว" in got["price"] and "รวมปันผล" not in got["price"],
          "price return: said so", got["price"])
    for k in ("tr", "mixed", "price"):
        check(spy_line(got[k]) in got[k + "_ledger"], f"{k}: the ledger tab says the same", got[k + "_ledger"][:300])
        check("undefined" not in got[k] and "null" not in got[k], f"{k}: no undefined/null")


def spy_line(html):
    i = html.find("vs SPY ร")
    return html[i:html.find("<", i)]


if __name__ == "__main__":
    run_suite(globals(), "ALL FIX2 L C6 C7 BENCHMARK TESTS PASSED")
