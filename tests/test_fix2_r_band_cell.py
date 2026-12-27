"""Round 2, review U3 + U7 + U11 + U12: the Targets band cell.

U3: the cell reads as a distance with a % sign, one decimal, through the shared formatter
("±1.0% → ±0.9%"), not "±1 → 0.88", which read like a target weight. U7: what the column
means is on screen (caption and header), not only in a hover title. U11: the band rule is
written once in the Targets panel. U12: a zero target has no band ("—", not "±0 → 0")."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.risk import targets as T

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TK = ("X", "A", "B", "S")
SIZING = [{"ticker": t, "hard_max_pct": 0.0 if t == "S" else 100.0} for t in TK]
VALUE = {"A": {"rating": "BUY", "mos": 0.05, "add_min_mos": 0.05, "uncertainty": "Low"},
         "B": {"rating": "BUY", "mos": 0.05, "add_min_mos": 0.05, "uncertainty": "Low"},
         "S": {"rating": "SELL", "mos": -0.3, "add_min_mos": 0.05, "uncertainty": "Low"}}
COV = [[0.04 if i == j else 0.0 for j in range(4)] for i in range(4)]


def _html():
    if not shutil.which("node"):
        return None, None
    out = T.targets(list(TK), COV, {"X": 0.92, "A": 0.055, "B": 0.025, "S": 0.034}, VALUE,
                    SIZING, total_value=100000)
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f), encoding="utf-8").read()
                    for f in ("format.js", "charts.js", "risk.js"))
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump({"status": "ok", **out}, fh)
    js = ("global.document={getElementById:()=>null,querySelectorAll:()=>[]};global.window={};"
          "global.localStorage={getItem:()=>null,setItem:()=>{}};" + src +
          ";const d=JSON.parse(require('fs').readFileSync(process.argv[1],'utf8'));"
          "console.log(JSON.stringify(targetsHTML(d)));")
    res = subprocess.run(["node", "-e", js, fh.name], capture_output=True, text=True, timeout=60)
    os.unlink(fh.name)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1]), {r["ticker"]: r for r in out["rows"]}


def _row(html, t):
    i = html.index(f'style="color:var(--ink)">{t}</th>')
    return html[i:html.index("</tr>", i)]


def test_band_cell_is_a_distance_with_a_percent_sign():
    html, by = _html()
    if html is None:
        return
    assert by["A"]["target_pct"] == 4.0, by["A"]
    assert "<td class=\"n\">±1.0% → ±0.9%</td>" in _row(html, "A"), _row(html, "A")
    assert "±1 → 0.88" not in html and "±1.0 → 0.88" not in html, html


def test_band_column_is_explained_on_screen():
    html, _ = _html()
    if html is None:
        return
    assert "<caption" in html and "ช่อง band = ระยะห่างจาก target" in html, html
    assert ">band (หลุด → กลับ)</th>" in html, html


def test_band_rule_is_written_once():
    html, _ = _html()
    if html is None:
        return
    assert html.count(T.BAND_LABEL) == 1, html.count(T.BAND_LABEL)
    summary = html[html.index("<summary"):html.index("</summary>")]
    assert T.BAND_LABEL not in summary, summary


def test_a_zero_target_shows_no_band():
    html, by = _html()
    if html is None:
        return
    assert by["S"]["target_pct"] == 0.0, by["S"]
    row = _row(html, "S")
    assert "±0" not in row and "<td class=\"n\">—</td>" in row, row


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix2_r_band_cell PASSED")
