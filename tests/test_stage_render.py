"""test_stage_render (plan 5b, phase A): RENDER the Weinstein stage in node.

Payloads come from domain/stage.compute on synthetic paths, so a field rename on the
backend breaks this test and not the user's screen. Checks the card chip, the
disagreement mark against the momentum composite, the drawer panel with its 52-week
strip and text alternative, the market line in the Regime tile, and the short-history
fallbacks. Skips (does not fail) when node is unavailable.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._harness import check, run_suite           # noqa: E402
from tests.frontend_source import frontend_files      # noqa: E402
from tests.test_stage import _run                     # noqa: E402

MODULES = ("format.js", "card_signals.js", "strip.js")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _render(cases):
    node = shutil.which("node")
    if not node:
        return None
    shipped = {os.path.basename(p): p for p in frontend_files()}
    parts = []
    for m in MODULES:
        with open(shipped[m], encoding="utf-8") as fh:
            parts.append(fh.read())
    js = "\n".join(parts) + "\nconst CASES=%s;\nconst out={};" % json.dumps(cases) + """
for(const k in CASES){
  const x=CASES[k];
  out[k]={chip:stageChip(x),panel:stagePanel(x)};
}
out.mkt=marketStageLine(CASES.__mkt.stages);
out.mktNone=marketStageLine(undefined);
console.log(JSON.stringify(out));
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(js)
        path = fh.name
    try:
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, "stage render threw in node:\n" + r.stderr[-1500:]
        return json.loads(r.stdout)
    finally:
        os.unlink(path)


def _row(st, label="Positive"):
    return {"ticker": "X", "momentum_v2": {"mom_label": label, "stage": st}}


def test_stage_render():
    up = _run([(400, 0.002)])
    down = _run([(400, -0.002)])
    short = _run([(100, 0.002)])
    cycle = _run([(250, -0.002), (150, 0.004)])      # 4 → 1 → 2
    check((up["stage"], down["stage"], short["stage"]) == (2, 4, None),
          "fixtures: up = 2, down = 4, short = none",
          str((up["stage"], down["stage"], short["stage"])))
    cases = {
        "up": _row(up, "Strong"),
        "up_weak": _row(up, "Weak"),
        "down_pos": _row(down, "Positive"),
        "down_neg": _row(down, "Negative"),
        "short": _row(short),
        "cycle": _row(cycle, "Positive"),
        "none": {"ticker": "Y", "momentum_v2": {"mom_label": "Neutral"}},
        "__mkt": {"ticker": "M", "stages": {
            "SPY": dict(up, label="S&P 500 (SPY)"),
            "GLD": dict(down, label="ทองคำ (GLD)"),
            "BTC-USD": {"stage": None, "label": "Bitcoin (BTC)", "reason": "ดึงราคาไม่ได้รอบนี้"}}},
    }
    out = _render(cases)
    if out is None:
        print("SKIP: node not available")
        return

    c = out["up"]["chip"]
    wk = f"{up['since_weeks']}+" if up["since_weeks"] >= len(up["history"]) else str(up["since_weeks"])
    check(f"Stage 2 · {wk} สัปดาห์" in c, "chip says stage and weeks (+ when held the whole window)", c[:300])
    check(wk.endswith("+"), "a stage held all 52 weeks reads 52+", wk)
    check("--bull" in c, "chip uses the bull tone", c[:300])
    check("&#8644;" not in c, "agreeing stage has no ⇄", c[:300])
    check(up["reasons"][0][:20] in c, "tooltip carries the reasons", c[:500])

    for k, want in (("up_weak", "Stage 2 ขาขึ้น แต่ momentum รวมเป็น Weak"),
                    ("down_pos", "Stage 4 ขาลง แต่ momentum รวมเป็น Positive")):
        c = out[k]["chip"]
        check("&#8644;" in c and f'<span class="sr">{want}' in c,
              f"{k}: ⇄ mark with words for screen readers", c[:500])
        check(want in out[k]["panel"], f"{k}: the drawer says it too", out[k]["panel"][:500])
    check("&#8644;" not in out["down_neg"]["chip"], "Stage 4 with Negative momentum agrees")
    check("--bear" in out["down_neg"]["chip"], "Stage 4 chip is bear-toned")

    p = out["up"]["panel"]
    check("Stage 2 ขาขึ้น" in p, "panel names the stage", p[:300])
    n = len(up["history"])
    check(len(re.findall(r"<i style=\"background:var\(--", p.split('stg-strip')[1].split('</div>')[0])) == n, "strip has one cell per history week", str(n))
    alt = re.search(r'role="img" aria-label="([^"]+)"', p)
    check(alt is not None and f"Stage 2 {n} สัปดาห์" in alt.group(1),
          "strip has a text alternative that counts the weeks", alt.group(1) if alt else p[:400])
    check("ไม่เปลี่ยน Action" in p, "panel says it changes no Action")
    check(f'stg-runs" aria-hidden="true">Stage 2 {n} สัปดาห์' in p, "the runs are also written under the strip", p[-900:])
    cy = out["cycle"]
    runs = "Stage 4 16 สัปดาห์ → Stage 1 10 สัปดาห์ → Stage 2 15 สัปดาห์"
    check(cycle["history"].count(4) == 16 and cycle["since_weeks"] == 15, "cycle fixture is 16·10·15 weeks", str(cycle["history"]))
    check(runs in cy["panel"], "a 4 → 1 → 2 history reads as its runs", cy["panel"][-900:])
    check("Stage 2 · 15 สัปดาห์" in cy["chip"], "a stage that began inside the window has no +", cy["chip"][:300])
    check("undefined" not in p and "NaN" not in p, "panel shows no undefined / NaN", p[:600])

    check("Stage <span" in out["short"]["chip"] and "ต้องมีอย่างน้อย" in out["short"]["chip"],
          "short history: chip shows a dash with the reason", out["short"]["chip"])
    check("ต้องมีอย่างน้อย" in out["short"]["panel"], "short history: panel gives the reason")
    check(out["none"] == {"chip": "", "panel": ""}, "no stage field: nothing rendered", str(out["none"]))

    m = out["mkt"]
    check(m.index("SPY") < m.index("ทอง") < m.index("BTC"),
          "market line in order SPY · ทอง · BTC", m)
    check("SPY <b" in m and "Stage 2" in m and "Stage 4" in m and "BTC Stage &mdash;" in m,
          "market line shows stages and a dash for a failed fetch", m)
    check(out["mktNone"] == "", "market line is empty without stages")

    src = open(os.path.join(ROOT, "static", "js", "card.js"), encoding="utf-8").read()
    sig = src[src.index("function cardSignals"):src.index("const ASSET_CLASS_NOTE")]
    check("stageChip(x)" in sig, "cardSignals (holdings and watchlist cards) carries the stage chip")
    check("stagePanel(x)" in src, "the earn drawer carries the stage panel")
    strip = open(os.path.join(ROOT, "static", "js", "strip.js"), encoding="utf-8").read()
    check("marketStageLine(mk.stages)" in strip, "Regime tile carries the market line")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_stage_render PASSED")
