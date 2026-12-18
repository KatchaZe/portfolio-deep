"""Round 2, review U8 + U13: the young DCF's sensitivity table, for screen readers too.

U8: the cell equal to the card's value was marked by bold alone (WCAG 1.3.1); nothing
told a screen-reader user it is the number in the chain above, or which column is the
model's current year. U13: the caption had a literal "…" (read as "dot dot dot"), and a
+5% row dropped by a cyclical's margin cap vanished without a word.

Rendered in node on a real engine payload, as tests/test_young_panel_render does."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._harness import check                               # noqa: E402
from tests.test_young_panel_render import _card_js, _row       # noqa: E402

CAPTION = "มูลค่าต่อหุ้น ตามปีที่ margin ถึงเป้า (คอลัมน์) และ margin เป้า (แถว)"
BASE_SR = '<span class="sr"> (ค่าที่ใช้)</span>'
NOW_SR = '<span class="sr"> (ปัจจุบัน)</span>'
DROPPED = "แถว margin เป้า +5% ไม่แสดง"


def _render(y):
    node = shutil.which("node")
    if not node:
        print("SKIP: node not available")
        return None
    js = _card_js() + "\nconsole.log(JSON.stringify(youngSensitivity(%s)));\n" % json.dumps(y)
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(js)
        path = fh.name
    try:
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(path)
    check(r.returncode == 0, "youngSensitivity renders in node", r.stderr[-800:])
    return json.loads(r.stdout) if r.returncode == 0 else ""


def _young():
    return _row()["young_dcf"]


def test_base_cell_is_announced():
    y = _young()
    html = _render(y)
    if html is None:
        return
    t = y["sensitivity"]
    base_row = next(r for r in t["rows"] if r["base"])
    v = base_row["values"][t["margin_years"].index(t["base_year"])]
    check(html.count(BASE_SR) == 1, "exactly one cell says (ค่าที่ใช้) to a screen reader",
          str(html.count(BASE_SR)))
    i = html.find(BASE_SR)
    check(i > 0 and ("$%.2f" % v) in html[max(0, i - 40):i], "it is the cell holding the card's value",
          html[max(0, i - 80):i + 40])
    check(f"ปี {t['base_year']}{NOW_SR}" in html, "the current margin-year column is named (ปัจจุบัน)")
    check(f"{base_row['target_margin_pct']:.1f}%{NOW_SR}" in html, "the base target-margin row is named (ปัจจุบัน)")
    check(html.count(NOW_SR) == 2, "only the base row and column carry (ปัจจุบัน)", str(html.count(NOW_SR)))


def test_caption_is_text_and_no_note_when_all_rows():
    y = _young()
    html = _render(y)
    if html is None:
        return
    check(f"<caption>{CAPTION}</caption>" in html, "the caption is real text", html[:400])
    check("…" not in html, "no literal ellipsis in the table")
    check(len(y["sensitivity"]["rows"]) == 3 and DROPPED not in html, "all three rows: no note")
    check("undefined" not in html and "NaN" not in html, "no undefined/NaN")


def test_dropped_row_is_explained():
    y = _young()
    t = dict(y["sensitivity"])
    t["rows"] = [r for r in t["rows"] if r["target_margin_pct"] <= next(
        b["target_margin_pct"] for b in t["rows"] if b["base"])]
    html = _render({**y, "sensitivity": t})
    if html is None:
        return
    check(len(t["rows"]) == 2 and DROPPED in html and "เพดาน margin รอบพีค" in html,
          "the +5% row left out by the margin cap is explained under the table", html[-300:])


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX2 E U8+U13 SENSITIVITY A11Y OK")
