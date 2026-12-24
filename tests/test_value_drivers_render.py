"""Value-driver panel (plan step 4): RENDER it in node on payloads the real engine made.

MSFT as computed, MSFT with a terminal-ROIC pick already applied, MSFT with a pick saved
but not yet refreshed, a watchlist-style row with no overrides key (read-only) and MU,
a cyclical whose growth and margin are locked. Skips (does not fail) without node."""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.engine.deep_v82 import DeepV82Engine              # noqa: E402
from domain.facts import apply_overrides                      # noqa: E402
from tests._harness import check, run_suite                   # noqa: E402
from tests.frontend_source import frontend_files              # noqa: E402
from tests.test_fix_e4_nonoperating_assets import _facts       # noqa: E402

MODULES = ("format.js", "card_signals.js", "card_value.js")


def _row(ff, overrides=None):
    with contextlib.redirect_stdout(io.StringIO()):
        v = DeepV82Engine().evaluate(ff, rf=0.045)
    row = {"ticker": ff.ticker, "anchor_method": v.anchor_method, "anchor_value": v.anchor_value,
           "dcf": json.loads(json.dumps(v.dcf, default=str))}
    if overrides is not None:
        row["overrides"] = overrides
    return row


def _render(cases):
    node = shutil.which("node")
    if not node:
        return None
    shipped = {os.path.basename(p): p for p in frontend_files()}
    js = "\n".join(open(shipped[m], encoding="utf-8").read() for m in MODULES)
    js += "\nconst CASES=%s;const out={};for(const k in CASES){const x=CASES[k];" % json.dumps(cases)
    js += "out[k]={panel:driverPanel(x),badge:driverBadge(x)};}console.log(JSON.stringify(out));"
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(js)
        path = fh.name
    try:
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, "driver panel threw in node:\n" + r.stderr[-1500:]
        return json.loads(r.stdout)
    finally:
        os.unlink(path)


def test_driver_panel_renders():
    pick = {"driver_roic": {"value": "wacc", "set_on": "2099-01-01", "reason": ""}}
    msft = _row(_facts("MSFT"), {})
    picked_ff = _facts("MSFT")
    apply_overrides(picked_ff, pick)
    picked = _row(picked_ff, dict(pick))
    pending = _row(_facts("MSFT"), dict(pick))                # saved, not refreshed yet
    readonly = _row(_facts("MSFT"))
    from tests.test_cyclical_norm import _facts as cfacts
    mu = _row(cfacts("MU"), {})
    abbv = _row(_facts("ABBV"), {})
    out = _render({"msft": msft, "picked": picked, "pending": pending, "readonly": readonly, "mu": mu,
                   "abbv": abbv})
    if out is None:
        print("SKIP: node not available")
        return

    p = out["msft"]["panel"]
    check(p.count('<fieldset class="vd">') == 4, "four drivers, one fieldset each", str(p.count("fieldset")))
    check("<legend>Terminal ROIC</legend>" in p and "<legend>Sales-to-capital</legend>" in p,
          "each fieldset has its legend")
    radios = re.findall(r'<input type="radio" id="([^"]+)" name="([^"]+)"', p)
    labels = re.findall(r'<label class="vd-opt" for="([^"]+)"', p)
    check(radios and [r[0] for r in radios] == labels, "every radio has its own label", str(radios[:3]))
    roic = msft["dcf"]["sources"]["drivers"]["roic"]
    wacc = next(o for o in roic["options"] if o["key"] == "wacc")
    check(f"FV ${wacc['fv']:,.2f}" in p, "the WACC option shows its own DCF value", p[:900])
    check("(ค่าตั้งต้น)" in p and "· ใช้อยู่" in p, "the default and the source in use are named")
    check("บันทึกแหล่งที่เลือก" in p and 'role="status"' in p, "a save button with a live status")
    check(out["msft"]["badge"] == "", "no pick: no badge on the FV")
    check("undefined" not in p and "NaN" not in p, "no undefined / NaN", p[:600])

    pk = out["picked"]
    check("แหล่งที่คุณเลือก" in pk["badge"] and "Terminal ROIC" in pk["badge"], "a used pick: FV badge says so",
          pk["badge"])
    check(re.search(r'value="wacc" checked', pk["panel"]) is not None, "the pick is the checked radio")
    check("มีผลเมื่อ Refresh" not in pk["panel"], "and nothing waits")

    pd = out["pending"]["panel"]
    check("มีผลเมื่อ Refresh ครั้งถัดไป" in pd and re.search(r'value="wacc" checked', pd),
          "a saved pick not yet refreshed: checked and waiting", pd[-1200:])
    check(out["pending"]["badge"] == "", "the FV badge waits for the refresh too")

    ro = out["readonly"]["panel"]
    check("บันทึกแหล่งที่เลือก" not in ro and ro.count("disabled") >= 4, "no overrides on the row: read-only")

    ap = out["abbv"]["panel"]
    check("<legend>ผู้ซื้อกิจการต่อเนื่อง (E5)</legend>" in ap and "% margin · ซื้อกิจการ " in ap,
          "ABBV: the acquirer story shows its add-back and acquisition rate", ap[-1500:])

    mp = out["mu"]["panel"]
    if mp:
        check("D39" in mp, "MU: the lock says why")
        blocks = mp.split('<fieldset class="vd">')
        growth = next(b for b in blocks if "การเติบโตของรายได้" in b)
        check(growth.count("disabled") >= 1 and growth.count("disabled") == growth.count('type="radio"'),
              "MU growth radios are disabled", growth[:400])


if __name__ == "__main__":
    run_suite(globals(), "ALL test_value_drivers_render PASSED")
