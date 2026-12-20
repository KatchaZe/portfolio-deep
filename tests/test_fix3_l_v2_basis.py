"""
test_fix3_l_v2_basis — round 3, review V2 (the open part of U4) and N9.

Rendered under node with a stub DOM on payloads from pipeline.performance.view:
  1 V2: the strip tile states the SPY basis in a few words, in its own line
    (class "sub basis") that the phone rule does not hide; the basis that covers most
    of the calendar days leads; the long notes are not in the strip
  2 V2: the phone CSS (max-width:720px) hides the tile's sub-line but not the basis line
  3 V2: the Performance tab's TWR card names the basis next to SPY's figure, and the
    notes (withholding, splice date, newest days, unlogged dividends) sit under the
    cards, each once
  4 N9: the "favours SPY" note shows only from a 0.05% gap, says the bias is the
    owner's own dividends, and gives SPY's figure as "if the book yields like SPY"
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import performance
from tests._harness import check
from tests.test_fix2_l_c6_c7_benchmark import _day, _exdiv_store, _old_log_store, _store
from tests.test_fix2_l_u6_thai_messages import run_js

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _tail_store():
    s, adj = _store(), {}
    for d, spy, a in (("2026-12-10", 100.0, 100.0), ("2026-12-11", 99.0, 100.0),
                      ("2026-12-14", 100.0, 101.0101), ("2026-12-15", 101.0, 102.0202)):
        adj[d] = a
        _day(s, d, 10.0, spy, dict(adj))
    _day(s, "2026-12-16", 10.0, 102.0, None)
    return s


def _head_mostly_tr():
    """A log that starts one day before the fetch, then 8 covered days."""
    s = _store()
    _day(s, "2026-11-30", 10.0, 99.0)
    del s["performance"]["nav"][0]["spy_tr"]
    adj = {}
    for i, d in enumerate(("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07",
                           "2026-12-08", "2026-12-09", "2026-12-10")):
        adj[d] = 100.0 + i
        _day(s, d, 10.0, 100.0 + i, dict(adj) if i else None)
    return s


def _payloads():
    s = _old_log_store()
    _day(s, "2026-12-18", 20.402, 103.0, None)
    price = _store()
    _day(price, "2026-11-02", 10.0, 100.0)
    _day(price, "2026-11-03", 10.0, 99.0)
    return {"tr": performance.view(_exdiv_store()), "mixed": performance.view(_old_log_store()),
            "tail": performance.view(_tail_store()), "head_tr": performance.view(_head_mostly_tr()),
            "both": performance.view(s), "price": performance.view(price)}


CODE = ("(()=>{const els={};document.getElementById=id=>els[id]=els[id]||{innerHTML:'',style:{},hidden:false};"
        "const out={};for(const k of Object.keys(__in)){renderBenchmark(null,__in[k]);out[k]=els.benchmark.innerHTML;"
        "out[k+'_ledger']=ledgerHTML({performance:__in[k],positions:[],txns:[],closed:{}});}return out;})()")


def _render():
    return run_js(["format.js", "charts.js", "strip.js", "ledger.js"], CODE, _payloads())


def _spy_note(html):
    """the note paragraph under the Performance tab's cards that speaks of SPY"""
    return next((n for n in re.findall(r'<p class="note">(.*?)</p>', html, re.S) if "SPY" in n), "")


def _basis(html):
    m = re.search(r'<div class="sub basis">(.*?)</div>', html)
    return m.group(1) if m else None


def test_strip_basis_line():
    print("1 the strip tile: a short basis line, the leading basis covers most of the days")
    got = _render()
    if got is None:
        return
    want = {"tr": "vs SPY รวมปันผล",
            "mixed": "vs SPY ราคา→รวมปันผล (ตั้งแต่ 15 ธ.ค.)",
            "tail": "vs SPY รวมปันผล (ราคา 1 วันล่าสุด)",
            "head_tr": "vs SPY รวมปันผล (ราคาก่อน 1 ธ.ค.)",
            "both": "vs SPY ราคา (รวมปันผล 15–17 ธ.ค.)",
            "price": "vs SPY ราคาอย่างเดียว"}
    for k, w in want.items():
        check(_basis(got[k]) == w, f"{k}: basis line {w!r}", str(_basis(got[k])) + " | " + got[k][:400])
    for k in want:
        sub = got[k].split('<div class="sub basis">')[-1]
        check(not any(x in sub for x in ("หลังหักภาษี", "ย้อนได้ถึง", "เอียงข้าง", "วันล่าสุด (หลัง")),
              f"{k}: the long notes are not in the strip", sub[:300])
        check("undefined" not in got[k] and "null" not in got[k], f"{k}: no undefined/null")


def test_phone_rule_keeps_the_basis():
    print("2 the phone rule hides the sub-line but keeps the basis line")
    css = open(os.path.join(ROOT, "static", "dashboard.css"), encoding="utf-8").read()
    phone = "".join(m.group(1) for m in re.finditer(r"@media \(max-width:720px\)\{(.*?)\}\s*(?=\n|$)", css))
    hides = re.findall(r"([^{}]*)\{[^}]*display:none", phone)
    sub_hidden = [h.strip() for h in hides if ".stile" in h and ".sub" in h]
    check(sub_hidden, "the tile's sub-line still hides on phones", phone[:300])
    check(all(":not(.basis)" in h for h in sub_hidden), "no phone rule hides the basis line", str(sub_hidden))
    check(not re.search(r"(?<!not\()\.basis[^{]*\{[^}]*display:none", css), "nothing else hides .basis")


def test_ledger_notes():
    print("3 the Performance tab: the basis beside SPY's figure, the notes under the cards")
    got = _render()
    if got is None:
        return
    led = got["tr_ledger"]
    check("vs SPY รวมปันผล -0.15% (+0.15%)" in led, "TWR card: +0% vs SPY รวมปันผล -0.15%", led[:600])
    note = _spy_note(led)
    check(note.count("หลังหักภาษี 15%") == 1 and "เอียงข้าง SPY" in note, "the withholding (once) and the dividend note", note)
    m = _spy_note(got["mixed_ledger"])
    check("ย้อนได้ถึง 2026-12-15" in m and m.count("2026-12-15") == 1, "mixed: the splice date once", m)
    t = _spy_note(got["tail_ledger"])
    check("1 วันล่าสุด (หลัง 2026-12-15)" in t, "tail: the newest day is explained", t)
    p = got["price_ledger"]
    check("vs SPY ราคาอย่างเดียว -1% " in p and p.count("ราคาอย่างเดียว") == 2
          and "ไม่รวมปันผล — 1 จาก 2 วัน" in p, "price: named once in the card, once in the note", p[p.find("TWR"):][:900])


def test_dividend_note_n9():
    print("4 the dividend note: from a 0.05% gap, worded as the owner's own dividends")
    v = performance.view(_old_log_store())                   # no SPY dividend in the span: gap 0
    check(v.get("dividend_gap_pp") == 0.0 and "dividend_note" not in v, "gap 0: no note",
          str((v.get("dividend_gap_pp"), v.get("dividend_note"))))
    n = performance.view(_exdiv_store()).get("dividend_note") or ""
    check("เท่ากับปันผลที่คุณได้ในช่วงนี้" in n and "ราว 0.85% ถ้าพอร์ตให้ปันผลเท่า SPY" in n
          and "ปันผลน้อยกว่าจะเอียงน้อยกว่านั้น" in n and "หลังหักภาษี" not in n, "gap 0.85: the bias is your own dividends, SPY's figure as an if", n)


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL FIX3 L V2 BASIS TESTS PASSED")
