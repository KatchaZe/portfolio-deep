"""Round 2, review U9 + U10: the Stress Test's VaR block.

U9: when parametric is the headline, the note gives the real reason (the holding that has
no history or that cuts the shared window, with its day count, or a bootstrap error) and
calls parametric the headline, not a comparison. U10: the headline tile is visually led
(marked "ตัวเลขหลัก", larger value, border token); the other methods sit in one compact
"เทียบวิธีอื่น" table."""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_fix2_r_horizon_label import render_stress
from tests.test_fix2_r_var_headline import _rets, _stress

LEAD = '<span class="cap"><b>ตัวเลขหลัก</b> · '


def _html(tickers, rets, edit=None):
    p = _stress(tickers, rets)
    if edit:
        edit(p)
    return render_stress(p)


def test_a_new_listing_names_itself_and_its_day_count():
    if not shutil.which("node"):
        return
    html = _html(["AAA", "BBB", "CCC", "NEW"], _rets(130))
    assert LEAD + "Parametric VaR 95%" in html, html
    assert "เพราะ ช่วงที่ทุกตัวมีราคาร่วมกันมี 130 วัน (NEW มีประวัติราคา 130 วัน)" in html, html
    assert "อย่างน้อย 120 วัน" not in html and "เทียบ: parametric" not in html, html
    assert ">Bootstrap 1 ปี (ข้อมูล 130 วัน)</th>" in html, html   # kept, as a comparison (V1 label)


def test_no_history_says_so_and_shows_no_cash_counted_var():
    if not shutil.which("node"):
        return
    html = _html(["AAA", "BBB", "CCC", "NOHIST"], _rets())
    # round 5 (X3): the comparisons read the holdings with history; NOHIST is never cash
    assert "NOHIST ไม่มีประวัติราคา" in html and "นับเป็นเงินสด" not in html, html
    assert "ไม่รวม NOHIST (ไม่มีประวัติราคา)" in html, html
    assert '<th scope="row" class="l">Historical' in html, html


def test_a_bootstrap_error_is_not_called_short_history():
    if not shutil.which("node"):
        return

    def broke(p):
        p["stress"]["headline"] = {**p["stress"]["headline"], "method": "parametric",
                                   "reason": "bootstrap_error", "holdings": []}
        p["stress"]["var"] = p["stress"]["var_param"]
    html = _html(["AAA", "BBB", "CCC"], _rets(), broke)
    assert "เพราะ Bootstrap คำนวณไม่ได้ (error)" in html, html


def test_the_headline_tile_is_led_once():
    if not shutil.which("node"):
        return
    html = _html(["AAA", "BBB", "CCC"], _rets())
    assert html.count(LEAD) == 1 and LEAD + "Bootstrap VaR 95% (1 ปี)" in html, html
    lead = html[html.index('<div class="kpi" style="border:2px solid var(--bear)">'):]
    assert 'style="font-size:var(--t-xl)"' in lead[:400], lead[:400]
    assert "เทียบวิธีอื่น (ไม่ใช่ตัวเลขหลัก) · ระยะ 1 ปี" in html and ">Parametric 1 ปี</th>" in html, html
    assert ">Parametric VaR 95%</span>" not in html, html       # no second row of equal tiles


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix2_r_var_note PASSED")
