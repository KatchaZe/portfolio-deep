"""Round 2, review C4 + C5 + U1: the 0.5% minimum trade no longer widens the band, and no
summary or banner says "in band" while a row is out of its band.

A holding past its trigger whose trade back to the band's edge is under MIN_TRADE is
traded back to its target instead (a 4% target now trades at 5.01%, not 5.38%). Only
when even the trade to the target is under MIN_TRADE does it hold; that row counts as
out of its band in the Targets summary, the NO TRADE banner, the Portfolio Story and the
Bottom line."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.risk import targets as T

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIZING = [{"ticker": t, "hard_max_pct": 100.0} for t in ("X", "A", "B")]
VALUE = {t: {"rating": "BUY", "mos": 0.05, "add_min_mos": 0.05, "uncertainty": "Low"}
         for t in ("A", "B")}            # X has no fair value: it keeps its weight
COV = [[0.04 if i == j else 0.0 for j in range(3)] for i in range(3)]


def _targets(x, a, b):
    out = T.targets(["X", "A", "B"], COV, {"X": x, "A": a, "B": b}, VALUE, SIZING,
                    total_value=100000)
    return {r["ticker"]: r for r in out["rows"]}, out


def test_a_4pct_target_trades_right_past_its_trigger_back_to_target():
    by, out = _targets(0.92, 0.0501, 0.0299)          # targets 4% each, drift +-1.01pp
    assert by["A"]["target_pct"] == 4.0, by["A"]
    assert by["A"]["action"] == "SELL" and by["A"]["trade_pct"] == -1.01, by["A"]
    assert by["B"]["action"] == "BUY" and by["B"]["trade_pct"] == 1.01, by["B"]
    assert not by["A"]["below_min_trade"] and out["counts"]["below_min"] == 0, out["counts"]


def test_a_trade_to_the_band_edge_over_the_minimum_still_stops_at_the_edge():
    by, _ = _targets(0.92, 0.055, 0.025)              # to the edge is 0.625pp >= 0.5pp
    assert by["A"]["trade_usd"] == -625 and by["B"]["trade_usd"] == 625, (by["A"], by["B"])


def _small():
    # A's target is 1%: trigger 0.25pp, so a 0.45pp drift is out of band, and even the
    # trade to the target (0.45pp) is under the 0.5% minimum: it holds, out of band (B too)
    return _targets(0.98, 0.0145, 0.0055)


def test_a_breach_under_the_minimum_even_to_target_holds_and_is_counted():
    by, out = _small()
    assert by["A"]["target_pct"] == 1.0 and by["A"]["action"] == "HOLD", by["A"]
    assert by["A"]["below_min_trade"] is True, by["A"]
    c = out["counts"]
    assert c["below_min"] == sum(r["below_min_trade"] for r in out["rows"]), c
    assert c["trade"] == sum(r["action"] != "HOLD" for r in out["rows"]), c
    assert c["out_of_band"] == c["trade"] + c["below_min"], c


def _render(payload, expr):
    if not shutil.which("node"):
        return None
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f), encoding="utf-8").read()
                    for f in ("format.js", "charts.js", "risk.js"))
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(payload, fh)
    js = ("global.document={getElementById:()=>null,querySelectorAll:()=>[]};global.window={};"
          "global.localStorage={getItem:()=>null,setItem:()=>{}};" + src +
          ";const d=JSON.parse(require('fs').readFileSync(process.argv[1],'utf8'));"
          "console.log(JSON.stringify(" + expr + "));")
    out = subprocess.run(["node", "-e", js, fh.name], capture_output=True, text=True, timeout=60)
    os.unlink(fh.name)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_no_screen_says_in_band_while_a_row_is_out_of_band():
    by, out = _small()
    assert all(r["action"] == "HOLD" for r in out["rows"]), out["rows"]
    d = {"targets": {"status": "ok", **out},
         "rebalance": {"status": "ok", "no_trade": True, "trades": [], "rule": "x"},
         "position_sizing": [], "capital_vs_risk": {}}
    got = _render(d, "[rebalanceHTML(d,{}),targetsHTML(d.targets),storyCosts(d.rebalance,d.targets),"
                     "panelExplain({...d,snapshot:{},stress:{},suitability:{},diversification:{}})]")
    if got is None:
        return
    reb, tg, story, explain = got
    for name, html in (("rebalance", reb), ("targets", tg), ("story", story)):
        assert "ทุกตัวอยู่ใน band" not in html, (name, html)
    assert "— 2 ตัวหลุด band แต่เทรดน้อยกว่าขั้นต่ำ 0.5%</summary>" in tg, tg
    assert "NO TRADE — ไม่มีรายการที่ถึงขั้นต่ำ 0.5% ของพอร์ต" in reb and "t-warn" in reb, reb
    assert "<details style=\"margin-top:10px\" open>" in tg, tg     # opened: a row is out
    assert "2 ตัวหลุด band" in story and "2 ตัวหลุด band" in explain, (story, explain)


def test_all_in_band_still_says_so():
    _, out = _targets(0.92, 0.04, 0.04)
    d = {"targets": {"status": "ok", **out},
         "rebalance": {"status": "ok", "no_trade": True, "trades": [], "rule": "x"},
         "position_sizing": []}
    got = _render(d, "[rebalanceHTML(d,{}),targetsHTML(d.targets)]")
    if got is None:
        return
    assert "NO TRADE — ทุกตัวอยู่ใน band ของ Targets" in got[0], got[0]
    assert "— ทุกตัวอยู่ใน band</summary>" in got[1], got[1]


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix2_r_band_min_trade PASSED")
