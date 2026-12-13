"""test_peer_strip: the card's peer dot strip (card_peer.js peerStripData) in node.

Defects each check would catch: debt or price not flipped (a cheaper / less levered name
drawn left); a loss-making name's negative EV/EBIT read as the cheapest; a peer with no
value drawn at 0; a panel with too few peers drawn at all. Skips when node is missing."""
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tests._harness import check, run_suite   # noqa: E402

JS = [os.path.join(ROOT, "static", "js", n) for n in ("format.js", "card_signals.js", "card_peer.js")]


def _row(sym, t=False, g=0.1, om=0.2, gm=0.5, debt=10.0, cash=5.0, ev_ebit=20.0, rev=100.0):
    return {"symbol": sym, "is_target": t, "cagr3_fy": g, "op_margin_ttm": om, "gross_margin_fy": gm,
            "total_debt": debt, "cash": cash, "ev_ebit": ev_ebit, "revenue_ttm": rev}


def _run(x):
    src = "".join(open(p, encoding="utf-8").read() + "\n" for p in JS)
    out = subprocess.run(["node", "-e", src + f"\nconsole.log(JSON.stringify(peerStripData({json.dumps(x)})))"],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr[-400:]
    return json.loads(out.stdout)


def test_directions_and_losses():
    if not shutil.which("node"):
        print("  skip (no node)"); return
    rows = [_row("T", True, ev_ebit=10.0, debt=0.0, cash=50.0),
            _row("A", ev_ebit=30.0), _row("B", ev_ebit=-5.0), _row("C", ev_ebit=40.0, g=None)]
    d = _run({"peer_panel": {"industry": "X", "table": {"rows": rows}}})
    ax = {a["k"]: a for a in d["axes"]}
    check(ax["price"]["me"]["pct"] == 100, "the cheapest EV/EBIT is furthest right", str(ax["price"]["me"]))
    b = {p["sym"]: p["pct"] for p in ax["price"]["peers"]}
    check(b["B"] == 0, "a loss-making name (negative EV/EBIT) ranks last on price, not cheapest", str(b))
    check(ax["debt"]["me"]["pct"] == 100 and ax["debt"]["me"]["txt"] == "เงินสดสุทธิ", "net cash is the best debt reading", str(ax["debt"]["me"]))
    check("C" not in {p["sym"] for p in ax["growth"]["peers"]}, "a peer with no growth figure is left off that axis", str(ax["growth"]))


def test_too_few_peers():
    if not shutil.which("node"):
        return
    d = _run({"peer_panel": {"table": {"rows": [_row("T", True), _row("A")]}}})
    check(d is None, "fewer than 3 peers draws no strip", str(d))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_peer_strip PASSED")
