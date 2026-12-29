"""Round 5, review Q8 / X4: one visible note under the VaR tiles says the figures are lower
because the method changed on 20 Dec 2026 (the release merged and deployed that day), not the
holdings. Round 7 (round-6 S4/R7): the Bootstrap headline says the headline method itself
changed, the note says Suitability can move either way, and it drops itself after VAR_NOTE_UNTIL.

Round 4 moved Parametric (and Historical) VaR/CVaR to a log-normal, compounded model: with
no portfolio change 1-year Parametric VaR 95% read 31.3% -> 28.2% and a book near its
tolerance could flip from "exceeds" to "within" in Suitability, with no word on screen.
The note is shown for this release (a constant in risk.js; '' drops it). With a Bootstrap
headline it says Bootstrap and Suitability did not move for this reason."""
import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._harness import check, need_node
from tests.test_fix2_r_var_headline import _rets
from tests.test_fix3_r_var_horizon import _desk, _node, _text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARAM = "ตั้งแต่ 20 ธ.ค. 2026 วิธีคิด VaR เปลี่ยน: Parametric เป็น log-normal, Historical ขยาย returns จริงแบบ log, Bootstrap สุ่มทุกวันเท่ากัน และทุกวิธีถือเงินสดไว้ทั้งช่วง ตัวเลขส่วนใหญ่จึงต่ำกว่าเดิมทั้งที่พอร์ตไม่เปลี่ยน"
SUIT = "Suitability จึงอาจเปลี่ยนได้ทั้งสองทาง: พอร์ตเดิมอาจเปลี่ยนเป็น “อยู่ในขีดที่รับได้” หรือ “เกินระดับที่รับได้”"
BOOT = "ตัวเลขหลักเป็น Bootstrap เมื่อข้อมูลพอ (เดิมเป็น Parametric เสมอ) จึงเปลี่ยนทั้งวิธีและตัวเลข"


def test_a_parametric_headline_carries_the_note_under_its_tiles():
    p = _desk(["AAA", "BBB", "CCC", "NEW"], _rets(130), 3.0)
    assert p["stress"]["headline"]["method"] == "parametric", p["stress"]["headline"]
    t = _text(_node("stressHTML(d)", p))
    check(PARAM in t and SUIT in t, "the note says why the figures fell and what Suitability may read", t[:1500])
    check(t.index("Parametric CVaR 95%") < t.index(PARAM) < t.index("เทียบวิธีอื่น"),
          "under the tiles, above the comparison table")
    check(t.count("ตั้งแต่ 20 ธ.ค. 2026") == 1, "said once")


def test_the_suitability_words_are_the_ones_the_screen_uses():
    src = open(os.path.join(ROOT, "static", "js", "risk.js"), encoding="utf-8").read()
    check("&#10003; อยู่ในขีดที่รับได้" in src and "“อยู่ในขีดที่รับได้”" in src
          and "&#9888; เกินระดับที่รับได้" in src and "“เกินระดับที่รับได้”" in src,
          "the quoted verdict is the Suitability section's own wording")


def test_a_bootstrap_headline_says_it_did_not_move():
    p = _desk(["AAA", "BBB", "CCC"], _rets(), 1.0)
    assert p["stress"]["headline"]["method"] == "bootstrap", p["stress"]["headline"]
    t = _text(_node("stressHTML(d)", p))
    check(BOOT in t and SUIT in t and "ไม่ได้เปลี่ยน" not in t, "Bootstrap headline: the note never claims a figure is unchanged (round-5 recheck R1)", t[:1500])
    check(t.index("ผลกลาง (median") < t.index(BOOT) < t.index("เทียบวิธีอื่น (ไม่ใช่"), "under the tiles")


def test_clearing_the_constant_drops_the_note():
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f), encoding="utf-8").read()
                    for f in ("format.js", "charts.js", "risk.js"))
    src, n = re.subn(r"const VAR_METHOD_CHANGED='[^']*';", "const VAR_METHOD_CHANGED='';", src)
    check(n == 1, "one constant controls the note")
    js = ("global.document={getElementById:()=>null,querySelectorAll:()=>[]};global.window={};"
          "global.localStorage={getItem:()=>null,setItem:()=>{}};" + src +
          ";console.log(JSON.stringify([varMethodNoteHTML(false),varMethodNoteHTML(true)]));")
    need_node()
    res = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
    check(res.returncode == 0 and json.loads(res.stdout.strip().splitlines()[-1]) == ["", ""],
          "no note once the release is over", res.stderr[-300:])


def test_the_note_drops_itself_after_its_last_day():
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f), encoding="utf-8").read()
                    for f in ("format.js", "charts.js", "risk.js"))
    m = re.search(r"const VAR_NOTE_UNTIL='(\d{4}-\d{2}-\d{2})';", src)
    check(m is not None, "one constant holds the last day")
    if not m:
        return
    day = m.group(1)
    js = ("global.document={getElementById:()=>null,querySelectorAll:()=>[]};global.window={};"
          "global.localStorage={getItem:()=>null,setItem:()=>{}};" + src +
          ";console.log(JSON.stringify([varMethodNoteHTML(true,new Date('%sT12:00:00+07:00')).length>0,"
          "varMethodNoteHTML(true,new Date('%sT00:30:00+07:00'))]));" % (day, "2099-01-01"))
    need_node()
    res = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
    check(res.returncode == 0 and json.loads(res.stdout.strip().splitlines()[-1]) == [True, ""],
          "shown on its last day, gone after", res.stderr[-300:] or res.stdout[-300:])


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix5_r_var_method_note PASSED")
