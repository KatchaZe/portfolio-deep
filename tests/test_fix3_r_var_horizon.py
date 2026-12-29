"""Round 3, review V1 + N8: every VaR figure names its horizon; the what-if never says
"bootstrap 0 วัน".

V1: at a 3- or 5-year horizon the screen said the historical VaR was scaled by "√252"
(the engine uses √(252×N)), the Parametric headline tiles and the comparison table named
no horizon, and the what-if row "VaR 95% (bootstrap 500 วัน)" read as if 500 days were
the horizon. Now each VaR tile, each comparison row, the bootstrap note, the Story line
and the what-if row name the horizon (1/3/5 ปี), the what-if tells the data window
(ข้อมูล N วัน) apart from it, and the √ factor is written from the horizon.
N8: with price series that carry no dates (old caches) the what-if's 'before' VaR was
empty and the row said "bootstrap 0 วัน"; the two books are now paired by position on the
same last days, and a window of 0 days is never printed."""
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import prices, risk_report
import tests.test_fix2_r_whatif_var as W
from tests.test_alloc_corr import _dates, _provider as alloc_provider, _store as alloc_store
from tests.test_fix2_r_horizon_label import render_stress
from tests.test_fix2_r_var_headline import _provider, _rets
from tests.test_risk_report import _store
from tests._harness import need_node

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _node(fn, arg, files=("format.js", "charts.js", "risk.js", "allocation.js")):
    need_node()
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f), encoding="utf-8").read()
                    for f in files)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(arg, fh, default=str)
    js = ("global.document={getElementById:()=>null,querySelectorAll:()=>[]};global.window={};"
          "global.localStorage={getItem:()=>null,setItem:()=>{}};" + src +
          f";const d=JSON.parse(require('fs').readFileSync(process.argv[1],'utf8'));"
          f"console.log(JSON.stringify({fn}));")
    res = subprocess.run(["node", "-e", js, fh.name], capture_output=True, text=True, timeout=60)
    os.unlink(fh.name)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def _desk(tickers, rets, years):
    p, _ = risk_report.build(_store(tickers), "", 0, 250, 20.0, years, False,
                             fetch_returns=_provider(rets), fetch_long=lambda t: {})
    return p


def test_every_var_block_carries_its_horizon_in_days():
    st = _desk(["AAA", "BBB", "CCC"], _rets(), 3.0)["stress"]
    assert st["var_param"]["horizon_days"] == 756 and st["var_hist"]["horizon_days"] == 756, st
    assert st["var_boot"]["horizon_days"] == 756, st["var_boot"]


def test_three_years_full_history():
    if not shutil.which("node"):
        return
    t = _text(render_stress(_desk(["AAA", "BBB", "CCC"], _rets(), 3.0)))
    for lab in ("Bootstrap VaR 95% (3 ปี)", "Bootstrap VaR 99% (3 ปี)", "Bootstrap CVaR 95% (3 ปี)",
                "เทียบวิธีอื่น (ไม่ใช่ตัวเลขหลัก) · ระยะ 3 ปี", "Parametric 3 ปี",
                "Historical 3 ปี (ข้อมูล 500 วัน)", "ขยายเป็น 3 ปี โดยค่ากลางคูณจำนวนวัน และความผันผวนคูณ √(252×3)"):
        assert lab in t, (lab, t)
    assert "√252" not in t and "1 ปี" not in t, t


def test_three_years_with_a_new_listing():
    if not shutil.which("node"):
        return
    t = _text(render_stress(_desk(["AAA", "BBB", "CCC", "NEW"], _rets(130), 3.0)))
    for lab in ("Parametric VaR 95% (3 ปี)", "Parametric VaR 99% (3 ปี)", "Parametric CVaR 95% (3 ปี)",
                "Bootstrap 3 ปี (ข้อมูล 130 วัน)", "Historical 3 ปี (ข้อมูล 130 วัน)",
                "Bootstrap บนข้อมูล 130 วันที่ทุกตัวมีราคาร่วมกัน ทบต้นจนครบ 3 ปี"):
        assert lab in t, (lab, t)
    assert "√252" not in t and "(3 ปี) ·" not in t, t


def test_one_year_keeps_root_252():
    if not shutil.which("node"):
        return
    t = _text(render_stress(_desk(["AAA", "BBB", "CCC"], _rets(), 1.0)))
    assert "และความผันผวนคูณ √252" in t and "√(252×" not in t, t
    assert "Historical 1 ปี (ข้อมูล 500 วัน)" in t, t


def test_the_story_line_names_the_horizon():
    if not shutil.which("node"):
        return
    p = _desk(["AAA", "BBB", "CCC"], _rets(), 5.0)
    t = _text(_node("storyDownside(d.snapshot,d.downside,null,d.stress.var)", p))
    assert "VaR95 (5 ปี)" in t, t


def _whatif(n_new, years, dated=True):
    rnd = random.Random(5)
    new = [rnd.gauss(0, 0.03) for _ in range(n_new)]
    real = prices._fetch_missing
    prices._fetch_missing = lambda miss, *a, **k: (
        {t: {"returns": new, "dates": _dates(n_new) if dated else [], "n": n_new, "source": "t",
             "as_of": "2026-10-23", "vol": None} for t in miss}, 0)
    if dated:
        prov = alloc_provider(W.BASE)
    else:
        def prov(tks, *a, **k):
            r2 = random.Random(1)
            return ({t: {"returns": W.BASE.get(t) or [r2.gauss(0, 0.01) for _ in range(400)],
                         "dates": [], "n": 400, "source": "s", "as_of": "x", "vol": None}
                     for t in tks}, 0, {"cache": "miss"})
    try:
        s = alloc_store(W.SPEC)
        s["cash"] = {"usd": 3000}
        s["facts"]["NEWCO"] = {"price": 20.0, "sector": "Technology", "currency": "USD", "beta": 1.5}
        return risk_report.whatif(s, [{"ticker": "NEWCO", "amount": 1500}], horizon_years=years,
                                  fetch_returns=prov, fetch_long=lambda t: {})
    finally:
        prices._fetch_missing = real


def test_whatif_row_tells_the_horizon_from_the_data_window():
    w = _whatif(400, 3.0)
    assert w["var_basis"]["method"] == "bootstrap" and w["var_basis"]["horizon_days"] == 756, w["var_basis"]
    if shutil.which("node"):
        t = _text(_node("whatifRiskHTML(d)", w))
        assert "VaR 95% 3 ปี (bootstrap บนข้อมูล 400 วัน)" in t, t
        assert "VaR ก่อน/หลัง: bootstrap ทั้งคู่ ระยะ 3 ปี บนข้อมูล 400 วันที่ทุกตัวหลังซื้อมีราคาร่วมกัน" in t, t
    w = _whatif(130, 3.0)
    assert w["var_basis"]["method"] == "parametric", w["var_basis"]
    if shutil.which("node"):
        assert "VaR 95% 3 ปี (parametric)" in _text(_node("whatifRiskHTML(d)", w))


def test_whatif_on_undated_series_pairs_by_position():
    w = _whatif(350, 1.0, dated=False)
    vb = w["var_basis"]
    assert vb["method"] == "bootstrap" and vb["window_days"] == 350, vb
    assert w["before"]["var95_pct"] is not None and w["delta"]["var95_pct"] is not None, w["before"]
    if shutil.which("node"):
        t = _text(_node("whatifRiskHTML(d)", w))
        assert not re.search(r"(?<![0-9])0 วัน", t) and "VaR 95% 1 ปี (bootstrap บนข้อมูล 350 วัน)" in t, t


def test_a_zero_day_window_is_never_printed():
    if not shutil.which("node"):
        return
    r = {"before": {"var95_pct": 9.0}, "after": {"var95_pct": 12.0}, "delta": {"var95_pct": 3.0},
         "var_basis": {"method": "bootstrap", "window_days": 0, "horizon_days": 252}}
    t = _text(_node("whatifRiskHTML(d)", r))
    assert not re.search(r"(?<![0-9])0 วัน", t) and "VaR 95% 1 ปี (bootstrap)" in t, t


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix3_r_var_horizon PASSED")
