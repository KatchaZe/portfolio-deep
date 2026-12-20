"""Round 3, review N7 + V3: why the parametric VaR leads, and where its vols come from.

N7: only a holding with NO returns would count as cash in the bootstrap / historical VaR.
A thin holding (1-59 returns) cuts the shared window instead, so it gets its own reason
("thin_history") and the "would count as cash" clause is kept for the zero-history names
only; the clause is never printed without a name.
V3: the parametric headline note says each holding's vol comes from its own history only
when that is true. A holding on the asset-class proxy is named, as the [CALC + JUDG-PROXY]
legend says."""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_fix2_r_horizon_label import render_stress
from tests.test_fix2_r_var_headline import _rets, _stress

OWN = "สมมุติ log-normal จาก vol ของแต่ละตัวบนประวัติของมันเอง"
CASH = "นับเป็นเงินสด"


def _thin(n=30):
    r = _rets()
    r["THIN"] = r["AAA"][-n:]
    return r


def test_a_thin_holding_is_not_called_cash():
    p = _stress(["AAA", "BBB", "CCC", "THIN"], _thin())
    h = p["stress"]["headline"]
    assert p["meta"]["cov_mode"] == "mixed", p["meta"]["cov_mode"]
    assert h["method"] == "parametric" and h["reason"] == "thin_history", h
    assert h["holdings"] == [{"ticker": "THIN", "days": 30}] and h["proxy"] == ["THIN"], h
    assert p["thb_view"]["left_out"] == [{"ticker": "THIN", "days": 30}], p["thb_view"]
    if not shutil.which("node"):
        return
    html = render_stress(p)
    assert CASH not in html, html
    assert "เพราะ THIN มีประวัติราคา 30 วัน — ประวัติราคาสั้น" in html, html
    assert "THIN ใช้ vol สมมติของกลุ่มสินทรัพย์ [JUDG-PROXY]" in html and OWN not in html, html


def test_zero_history_alone_carries_the_cash_clause():
    r = _thin()
    p = _stress(["AAA", "BBB", "CCC", "THIN", "NOHIST"], r)
    h = p["stress"]["headline"]
    assert h["reason"] == "no_history" and h["holdings"] == [{"ticker": "NOHIST", "days": 0}], h
    assert sorted(h["proxy"]) == ["NOHIST", "THIN"], h
    thb = p["thb_view"]
    assert [x["ticker"] for x in thb["left_out"]] == ["NOHIST", "THIN"], thb
    if not shutil.which("node"):
        return
    html = render_stress(p)
    # round 5 (X3): no cash clause any more; THIN is named only in the scope line
    assert "เพราะ NOHIST ไม่มีประวัติราคา — Bootstrap คิดตัวที่ไม่มีประวัติราคาไม่ได้" in html, html
    assert "THIN มีประวัติราคา 30 วัน —" not in html and CASH not in html, html
    assert "NOHIST, THIN ใช้ vol สมมติของกลุ่มสินทรัพย์" in html or "THIN, NOHIST ใช้ vol สมมติ" in html, html


def test_no_history_note_names_the_proxy_not_own_history():
    p = _stress(["AAA", "BBB", "CCC", "NOHIST"], _rets())
    if not shutil.which("node"):
        return
    html = render_stress(p)
    assert OWN not in html, html
    assert "NOHIST ใช้ vol สมมติของกลุ่มสินทรัพย์ [JUDG-PROXY] เพราะประวัติราคาไม่พอ · ตัวอื่นใช้ราคาจริง" in html, html


def test_every_holding_on_the_proxy_says_so():
    r = _rets()
    for t in ("AAA", "BBB", "CCC"):
        r[t] = r[t][-20:]
    p = _stress(["AAA", "BBB", "CCC"], r)
    assert p["meta"]["cov_mode"] == "proxy", p["meta"]
    if not shutil.which("node"):
        return
    html = render_stress(p)
    assert "vol สมมติของกลุ่มสินทรัพย์ [JUDG-PROXY] ทุกตัว" in html and OWN not in html, html


def test_own_history_is_said_only_when_true():
    p = _stress(["AAA", "BBB", "CCC", "NEW"], _rets(130))
    assert p["stress"]["headline"]["proxy"] == [], p["stress"]["headline"]
    if not shutil.which("node"):
        return
    assert OWN in render_stress(p)


def test_the_cash_clause_never_starts_without_a_name():
    if not shutil.which("node"):
        return
    p = _stress(["AAA", "BBB", "CCC", "NOHIST"], _rets())
    p["stress"]["headline"]["holdings"] = []
    html = render_stress(p)
    assert "เพราะ  —" not in html and "เพราะ —" not in html, html
    assert "มีตัวที่ไม่มีประวัติราคา — Bootstrap" in html, html


COMMON = "สมมุติ log-normal จาก vol และ correlation บนช่วงที่ทุกตัวมีราคาร่วมกัน"


def test_one_shared_window_is_not_called_own_history():
    """governance follow-up: without a short holding the covariance is one shared window
    (Ledoit-Wolf), so the note must not say each name uses its own history."""
    r = _rets()
    r = {k: v[-200:] for k, v in r.items()}               # every name 200 days: parametric, no pairwise
    p = _stress(["AAA", "BBB", "CCC"], r)
    assert p["stress"]["headline"]["method"] == "parametric", p["stress"]["headline"]
    assert "pairwise" not in (p.get("meta") or {}).get("cov_tag", ""), p.get("meta")
    if not shutil.which("node"):
        return
    html = render_stress(p)
    assert COMMON in html and OWN not in html, html


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix3_r_var_reason PASSED")
