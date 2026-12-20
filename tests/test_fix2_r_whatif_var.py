"""Round 2, review C2 / U2: the what-if "VaR 95%" compares one method on one window.

Before and after are both computed with the method the 'after' book qualifies for: both
parametric when the new name has under a year of shared history (it was bootstrap before
vs parametric after, so the delta carried the switch), both bootstrap on the dates every
'after' holding shares otherwise. The row says which."""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import prices, risk_report
from tests.test_alloc_corr import _dates, _provider, _store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = {"AA": dict(sector="Technology", beta=1.2), "BB": dict(sector="Healthcare", beta=0.8)}
_R = random.Random(11)
BASE = {t: [_R.gauss(0.0004, 0.015) for _ in range(400)] for t in SPEC}


def _whatif(n_new):
    rnd = random.Random(5)
    new = [rnd.gauss(0, 0.03) for _ in range(n_new)]

    def fetch_missing(miss, *a, **k):
        return {t: {"returns": new, "dates": _dates(n_new), "n": n_new, "source": "test",
                    "as_of": "2026-10-23", "vol": None} for t in miss}, 0
    real = prices._fetch_missing
    prices._fetch_missing = fetch_missing
    try:
        s = _store(SPEC)
        s["cash"] = {"usd": 3000}
        s["facts"]["NEWCO"] = {"price": 20.0, "sector": "Technology", "currency": "USD", "beta": 1.5}
        before, _ = risk_report.build(s, "", 0, 0, 20.0, 1.0, False, fetch_returns=_provider(BASE),
                                      fetch_long=lambda t: {})
        w = risk_report.whatif(s, [{"ticker": "NEWCO", "amount": 1500}],
                               fetch_returns=_provider(BASE), fetch_long=lambda t: {})
    finally:
        prices._fetch_missing = real
    return w, before


def test_a_short_new_name_puts_both_sides_on_parametric():
    w, desk = _whatif(70)
    assert desk["stress"]["headline"]["method"] == "bootstrap", desk["stress"]["headline"]
    vb = w["var_basis"]
    assert vb["method"] == "parametric" and vb["reason"] == "short_window", vb
    assert w["before"]["var95_pct"] == desk["stress"]["var_param"]["var95_pct"], w["before"]
    assert w["before"]["var_method"] == w["after"]["var_method"] == "parametric", w
    assert abs(w["delta"]["var95_pct"] - (w["after"]["var95_pct"] - w["before"]["var95_pct"])) < 0.011


def test_a_full_new_name_puts_both_sides_on_the_same_bootstrap_window():
    w, _desk = _whatif(300)
    vb = w["var_basis"]
    assert vb["method"] == "bootstrap" and vb["window_days"] == 300, vb
    tk, wt, cash = risk_report._book_weights(_store(SPEC) | {"cash": {"usd": 3000}})
    data = _provider(BASE)(tk)[0]
    same = risk_report._bootstrap_var(risk_report._on_dates(data, tk, _dates(300)), tk, wt, 1.0,
                                      invested=1 - cash)
    assert same["n"] == 300 and w["before"]["var95_pct"] == same["var95_pct"], (w["before"], same)


def test_the_row_names_the_method():
    if not shutil.which("node"):
        return
    w, _ = _whatif(70)
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f), encoding="utf-8").read()
                    for f in ("format.js", "charts.js", "risk.js", "allocation.js"))
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(w, fh)
    js = ("global.document={getElementById:()=>null,querySelectorAll:()=>[]};global.window={};"
          "global.localStorage={getItem:()=>null,setItem:()=>{}};" + src +
          ";const d=JSON.parse(require('fs').readFileSync(process.argv[1],'utf8'));"
          "console.log(JSON.stringify(whatifRiskHTML(d)));")
    res = subprocess.run(["node", "-e", js, fh.name], capture_output=True, text=True, timeout=60)
    os.unlink(fh.name)
    assert res.returncode == 0, res.stderr
    html = json.loads(res.stdout.strip().splitlines()[-1])
    assert ">VaR 95% 1 ปี (parametric)</th>" in html, html          # horizon named (V1)
    assert "VaR ก่อน/หลัง: parametric ทั้งคู่" in html and "NEWCO มีประวัติราคา 70 วัน" in html, html


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix2_r_whatif_var PASSED")
