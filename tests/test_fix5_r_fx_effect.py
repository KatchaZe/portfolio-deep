"""Round-5 recheck Y1: the THB footer says the baht cushions a loss only when the table's own
rows show it (THB Hist VaR below USD), and calls a correlation under 0.2 unrelated."""
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._harness import check, run_suite

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _footer(view):
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f), encoding="utf-8").read()
                    for f in ("format.js", "charts.js", "risk.js"))
    js = ("global.document={getElementById:()=>null,querySelectorAll:()=>[]};global.window={};"
          "global.localStorage={getItem:()=>null,setItem:()=>{}};" + src +
          ";console.log(JSON.stringify(thbViewHTML(" + json.dumps(view) + ",252,null)));")
    res = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


def _view(corr, usd, thb):
    return {"status": "ok", "n": 250, "corr_port_fx": corr, "invested_pct": 60,
            "return_usd_pct": 5, "return_thb_pct": 4, "vol_usd_pct": 12, "vol_thb_pct": 13,
            "var95_usd_pct": usd, "var95_thb_pct": thb, "max_dd_usd_pct": -8, "max_dd_thb_pct": -14}


def test_tiny_negative_corr_with_a_worse_thb_row_is_not_a_cushion():
    if not shutil.which("node"):
        return
    t = _footer(_view(-0.01, 17.6, 18.5))
    check("ช่วยรองรับขาดทุน" not in t and "แทบไม่สัมพันธ์กัน" in t and "สูงกว่ามุม USD 0.9 จุด" in t,
          "corr -0.01 and THB VaR above USD: unrelated, the baht deepened the loss", t)


def test_a_lower_thb_row_says_the_baht_helped():
    if not shutil.which("node"):
        return
    t = _footer(_view(-0.45, 20.0, 15.0))
    check("บาทมักอ่อนตอนหุ้นสหรัฐลง" in t and "ต่ำกว่ามุม USD 5.0 จุด ค่าเงินช่วยรองรับขาดทุน" in t,
          "THB VaR below USD: cushion, the gap in points of VaR, not %", t)


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fix5_r_fx_effect PASSED")
