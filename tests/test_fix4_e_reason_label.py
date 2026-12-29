"""Round 4, review W4 (WCAG 3.3.2): the reason field of the young-company card's
margin-year control had only its placeholder as a visible label (the label was .sr, for
screen readers only), so once a reason was saved nothing on screen said what the field was.
Now a visible "เหตุผล" label is linked to the input with for/id, in the card's own muted
style (a class, no hex colour, no inline style), and the save button's accessible name
names what it saves, starting with its visible text."""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._harness import check, need_node   # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROW = {"ticker": "YOUNGCO", "overrides": {"young_margin_year": {
    "value": 5, "set_on": "2026-12-19", "reason": "ramp like peers"}},
    "young_dcf": {"inputs": {"margin_year": 5, "margin_year_src": {
        "kind": "override", "set_on": "2026-12-19", "reason": "ramp like peers"}}}}


def _render(row):
    need_node()
    js = ""
    for f in ("format.js", "card_value.js"):
        with open(os.path.join(ROOT, "static", "js", f), encoding="utf-8") as fh:
            js += fh.read() + "\n"
    js = ("const document={getElementById:()=>null,addEventListener:()=>{}};const window={};"
          "const localStorage={getItem:()=>null,setItem:()=>{}};\n" + js
          + "\nconsole.log(JSON.stringify(youngYearControl(%s)));\n" % json.dumps(row))
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
    return r.returncode, (json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else r.stderr[-600:])


def test_reason_field_has_a_visible_linked_label():
    rc, html = _render(ROW)
    check(rc == 0, "the control renders under node", str(html))
    if rc:
        return
    labels = re.findall(r'<label([^>]*)>([^<]*)</label>', html)
    reason = [(a, t) for a, t in labels if 'for="ymyr-YOUNGCO"' in a]
    check(len(reason) == 1 and reason[0][1] == "เหตุผล",
          "one label for the reason input, reading เหตุผล", str(labels))
    if not reason:
        return
    attrs = reason[0][0]
    check('class="sr"' not in attrs and 'class="muted"' in attrs,
          "the label is visible, in the card's muted style (not screen-reader only)", attrs)
    check("style=" not in attrs and not re.search(r"#[0-9a-fA-F]{3,6}\b", attrs),
          "no inline style and no hex colour on the label", attrs)
    check('id="ymyr-YOUNGCO"' in html and 'placeholder="เหตุผล (ไม่บังคับ)"' in html,
          "the input it labels keeps its id and its hint", html)


def test_save_button_names_what_it_saves():
    rc, html = _render(ROW)
    m = re.search(r'<button[^>]*aria-label="([^"]*)"[^>]*>([^<]*)</button>', html or "")
    check(rc == 0 and m is not None and m.group(2) == "บันทึก"
          and m.group(1) == "บันทึกปีที่ margin ถึงเป้าของ YOUNGCO",
          "the button reads บันทึก and its name starts with that text and names the ticker",
          str(m and m.groups()))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX4 E W4 REASON LABEL OK")
