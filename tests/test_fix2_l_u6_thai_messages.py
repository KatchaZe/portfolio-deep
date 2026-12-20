"""
test_fix2_l_u6_thai_messages — round 2 review finding U6.

Ledger warnings and save errors read in Thai like the lines around them, with amounts
as the shared money() formatter prints them, a real arrow, and the fix:
  1 the missing-split warning carries its fields (prev_date, prev_price, price) and a
    Thai message with "→", usd() prices and what to record
  2 the overdrawn warning carries amount / cash / id, money() amounts and the fix
  3 every validate() / replay() refusal is Thai, ends with the fix after "—", and has
    no English "needs" / "must" / "->"
  4 the Python money() / usd() print what format.js prints
  5 the dashboard (format.js + ledger.js under node) renders both warnings from their
    fields, and a malformed-request error as a Thai line, never FastAPI's JSON
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import ledger as L
from tests._harness import check, run_suite

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODAY = dt.date(2026, 12, 18)
THAI = re.compile(r"[\u0e00-\u0e7f]")
STUB = r"""
const fs=require('fs'),vm=require('vm'),path=require('path');
const el=()=>({innerHTML:'',textContent:'',style:{},classList:{add(){},remove(){},toggle(){}},setAttribute(){},
  getAttribute(){return null},addEventListener(){},appendChild(){},querySelector(){return null},querySelectorAll(){return []},dataset:{}});
const ctx={console,Intl,Date,Math,JSON,Number,String,Array,Object,setTimeout,clearTimeout,
  localStorage:{getItem(){return null},setItem(){}},matchMedia:()=>({matches:false,addEventListener(){}}),
  fetch:()=>new Promise(()=>{}),location:{hash:'',search:''},navigator:{userAgent:'node'}};
ctx.document={getElementById:()=>null,querySelector:()=>null,querySelectorAll:()=>[],createElement:el,
  addEventListener(){},documentElement:el(),body:el()};
ctx.window=ctx; ctx.addEventListener=()=>{};
vm.createContext(ctx);
for(const f of FILES){vm.runInContext(fs.readFileSync(path.join(ROOT,'static/js',f),'utf8'),ctx,{filename:f});}
ctx.__in=IN;
process.stdout.write(JSON.stringify(vm.runInContext(CODE,ctx)));
"""


def run_js(files, code, data=None):
    """Load static/js `files` into one node vm with a stub DOM; return the JSON value of
    `code` (which may read `__in`, the JSON-encoded `data`). None when node is missing."""
    node = shutil.which("node")
    if not node:
        print("SKIP: node not available")
        return None
    src = (STUB.replace("FILES", json.dumps(files)).replace("ROOT", json.dumps(ROOT))
           .replace("IN", json.dumps(data)).replace("CODE", json.dumps(code)))
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(src)
        path = fh.name
    try:
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(path)
    check(r.returncode == 0, "the dashboard scripts run under node", r.stderr[-800:])
    return json.loads(r.stdout) if r.returncode == 0 else None


SPLIT_BOOK = [{"id": 1, "type": "DEPOSIT", "date": "2026-01-02", "amount": 10000.0},
              {"id": 2, "type": "BUY", "date": "2026-01-05", "ticker": "ZZ", "shares": 5, "price": 400.0},
              {"id": 3, "type": "BUY", "date": "2026-01-20", "ticker": "ZZ", "shares": 5, "price": 100.0}]
OVERDRAWN = [{"id": 1, "type": "DEPOSIT", "date": "2026-01-02", "amount": 5000.0},
             {"id": 2, "type": "WITHDRAW", "date": "2026-07-01", "amount": 9000.0}]


def test_split_warning():
    print("1 the missing-split warning is Thai, with its fields")
    w = L.replay(SPLIT_BOOK)["warnings"]
    check(len(w) == 1, "one warning", str(w))
    w = w[0]
    check((w["prev_date"], w["prev_price"], w["price"], w["ratio"]) == ("2026-01-05", 400.0, 100.0, 4),
          "fields: previous date and price, this price, the ratio", str(w))
    m = w["message"]
    check(THAI.search(m) and "→" in m and "->" not in m, "Thai, with a real arrow", m)
    check("$400.00 (2026-01-05) → $100.00 (2026-01-20)" in m and "แตกหุ้น 4:1" in m, "usd() prices and the ratio", m)
    check("เพิ่มรายการ SPLIT อัตรา 4 ก่อนวันที่ 2026-01-20" in m, "says what to record", m)


def test_overdrawn_warning():
    print("2 the overdrawn warning is Thai, with money() amounts and the fix")
    w = L.replay(OVERDRAWN)["warnings"]
    check(len(w) == 1 and w[0]["kind"] == "overdrawn", "one overdrawn warning", str(w))
    w = w[0]
    check((w["amount"], w["cash"], w["id"]) == (9000.0, 5000.0, 2), "fields: amount, cash, id", str(w))
    check(w["message"] == "ถอน $9,000 วันที่ 2026-07-01 (#2) เกินเงินสดในบัญชี $5,000 — เพิ่ม DEPOSIT ก่อนวันนั้น หรือแก้ยอดถอน",
          "the message", w["message"])


def _refusal(fn, *a, **k):
    try:
        fn(*a, **k)
    except L.LedgerError as e:
        return str(e)
    return None


def test_refusals_are_thai():
    print("3 every refusal is Thai and says how to fix it")
    buy = {"type": "BUY", "date": "2026-01-03", "ticker": "X", "shares": 1, "price": 1}
    cases = {
        "unknown type": ({"type": "GIFT", "date": "2026-01-03"},),
        "bad date": ({"type": "DEPOSIT", "date": "3/1/2026", "amount": 1},),
        "future date": ({"type": "DEPOSIT", "date": "2026-12-25", "amount": 1},),
        "not finite": (dict(buy, price=float("inf")),),
        "no ticker": (dict(buy, ticker=""),),
        "no shares": (dict(buy, shares=0),),
        "no amount": ({"type": "DEPOSIT", "date": "2026-01-03", "amount": 0},),
        "no ratio": ({"type": "SPLIT", "date": "2026-01-03", "ticker": "X", "ratio": 0},),
        "negative fee": (dict(buy, fee=-1),),
    }
    for name, (t,) in cases.items():
        e = _refusal(L.validate, t, today=TODAY)
        check(e is not None and THAI.search(e) and " — " in e and not re.search(r"\bneeds\b|\bmust\b|->", e),
              f"{name}: Thai, with the fix", str(e))
    e = _refusal(L.validate, {"type": "DEPOSIT", "date": "2026-12-25", "amount": 1}, today=TODAY)
    check(e == "วันที่ 2026-12-25 อยู่ในอนาคต (บันทึกได้ถึง 2026-12-19) — แก้เป็นวันที่ทำรายการจริง", "the future-date line", e)
    e = _refusal(L.replay, OVERDRAWN, refuse_overdraw=True)
    check(e is not None and "ถอน $9,000" in e and "$5,000" in e and "เพิ่ม DEPOSIT" in e, "the overdraw refusal", str(e))
    e = _refusal(L.replay, [{"id": 1, "type": "BUY", "date": "2026-01-03", "ticker": "A", "shares": 2, "price": 5},
                            {"id": 2, "type": "SELL", "date": "2026-01-04", "ticker": "A", "shares": 3, "price": 5}])
    check(e == "ขาย A 3 หุ้น วันที่ 2026-01-04 เกินที่ถือ (2 หุ้น) — แก้จำนวนหุ้นที่ขาย หรือบันทึก BUY ที่ขาดไปก่อนวันนั้น",
          "the oversell line", str(e))


def test_formatters_match_format_js():
    print("4 money() / usd() print what format.js prints")
    vals = [0, 1, 2.5, 499.5, 999.49, 1234.5, 9000, 1e6 - 0.4, 12345678.9, -5, -1234.6]
    prices = [0.5, 1, 49, 147.256, 1234.5, 999999.994, 2.5e6, 3e9]
    got = run_js(["format.js"], "({m:__in.v.map(money),u:__in.p.map(x=>usd(x))})", {"v": vals, "p": prices})
    if got is None:
        return
    check(got["m"] == [L.money(v) for v in vals], "money()", f"{got['m']} vs {[L.money(v) for v in vals]}")
    check(got["u"] == [L.usd(v) for v in prices], "usd()", f"{got['u']} vs {[L.usd(v) for v in prices]}")


def test_dashboard_renders_thai():
    print("5 the ledger tab renders the warnings from their fields")
    book = L.replay(SPLIT_BOOK + [{"id": 4, "type": "WITHDRAW", "date": "2026-07-01", "amount": 9000.0}])
    view = L.view(book, {"ZZ": 100.0}, "2026-07-02")
    view.update(active=True, txns=SPLIT_BOOK, performance={}, withholding=0.15)
    got = run_js(["format.js", "charts.js", "ledger.js"],
                 "({html:ledgerHTML(__in), w:__in.warnings.map(ledgerWarnText),"
                 " e1:ledgerErrorText({detail:[{loc:['body','amount'],msg:'value is not a valid float'}]},422),"
                 " e2:ledgerErrorText({error:'x — y'},409), e3:ledgerErrorText(null,500)})", view)
    if got is None:
        return
    w = got["w"]
    check(w[0] == L.replay(SPLIT_BOOK)["warnings"][0]["message"], "split line = the server's Thai text", w[0])
    check(w[1].startswith("ถอน $9,000 วันที่ 2026-07-01 (#4) เกินเงินสดในบัญชี $7,500 — "), "overdrawn line in money()", w[1])
    html = got["html"]
    check("→" in html and "-&gt;" not in html and "->" not in html, "the banner has a real arrow, no ->", html[:400])
    check("9,000.00" not in html and "WITHDRAW 9" not in html, "no raw English amounts", html[:400])
    check(THAI.search(got["e1"]) and "valid float" not in got["e1"] and "{" not in got["e1"],
          "a malformed request reads as a Thai line", got["e1"])
    check(got["e2"] == "x — y" and "500" in got["e3"], "the server's reason is shown as it is")


if __name__ == "__main__":
    run_suite(globals(), "ALL FIX2 L U6 THAI MESSAGES TESTS PASSED")
