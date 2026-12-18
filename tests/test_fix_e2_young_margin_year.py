"""E2 (review B3): the year a young firm's margin reaches its target is an input.

going_concern() ramped the margin t/n over a fixed 10 years. The year is now a
parameter (default 10, so no value moves), and the young-firm card shows the value
against that year and against the target margin."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.engine import young_dcf as Y                       # noqa: E402
from domain.engine.deep_v82 import DeepV82Engine               # noqa: E402
from domain.facts import FinancialFacts                        # noqa: E402
from tests._harness import check                               # noqa: E402
from tests.test_young_dcf import PREPROFIT                     # noqa: E402
from tests.test_young_panel_render import _card_js, _row       # noqa: E402


def _young():
    return DeepV82Engine().evaluate(FinancialFacts("YOUNGCO", **PREPROFIT), rf=0.045).young_dcf


def _model():
    m = dict(_young()["model"])
    m.pop("margin_year", None)
    return m


def test_default_ramp_is_the_old_ten_year_line():
    m = _model()
    gc = Y.going_concern(m)
    cur, tgt = m["current_margin"], m["target_margin"]
    want = [round((cur + (tgt - cur) * t / 10) * 100, 1) for t in range(1, 11)]
    check([r["margin_pct"] for r in gc["rows"]] == want, "no margin_year: margin ramps t/10 as before",
          str([r["margin_pct"] for r in gc["rows"]]))
    ten = Y.going_concern({**m, "margin_year": 10})
    check(abs(ten["going_concern_per_share"] - gc["going_concern_per_share"]) < 1e-9,
          "margin_year=10 values exactly as the old model")


def test_margin_year_moves_the_ramp():
    m = _model()
    gc = Y.going_concern({**m, "margin_year": 4})
    got = [r["margin_pct"] for r in gc["rows"]]
    tgt = round(m["target_margin"] * 100, 1)
    check(got[3:] == [tgt] * 7, "margin_year=4: target reached in year 4 and held", str(got))
    base = Y.going_concern(m)["going_concern_per_share"]
    check(gc["going_concern_per_share"] > base,
          "reaching a higher target sooner is worth more",
          f"{gc['going_concern_per_share']} vs {base}")


def test_evaluate_takes_margin_year():
    f = FinancialFacts("YOUNGCO", **PREPROFIT)
    kw = dict(g_stable=0.04, wacc=0.11, roic_term=0.15, invested_capital=1.0e9, debt_eff=0.15e9,
              tax=0.21, target_margin=0.20, target_margin_label="test", annual_dilution=0.0,
              fcff=-0.4e9, growth_fallback=0.38)
    try:
        five = Y.evaluate(f, margin_year=5, **kw)
    except TypeError as e:
        check(False, "young_dcf.evaluate accepts margin_year", str(e))
        return
    ten = Y.evaluate(f, **kw)
    check(five["inputs"]["margin_year"] == 5 and ten["inputs"]["margin_year"] == 10,
          "the margin year is reported in inputs", str((five["inputs"], ten["inputs"])))
    check(five["failure_adjusted_per_share"] > ten["failure_adjusted_per_share"],
          "evaluate(margin_year=5) values above the 10-year default")


def test_sensitivity_table():
    y = _young()
    t = y.get("sensitivity")
    check(bool(t), "the young DCF carries a sensitivity table", str(sorted(y)))
    if not t:
        return
    check(t["margin_years"] == [3, 5, 7, 10] and t["base_year"] == 10,
          "columns are margin years 3/5/7/10, base 10", str(t["margin_years"]))
    base_row = next(r for r in t["rows"] if r["base"])
    base_cell = base_row["values"][t["margin_years"].index(t["base_year"])]
    check(base_cell == y["failure_adjusted_per_share"],
          "the base cell is the card's point value", f"{base_cell} vs {y['failure_adjusted_per_share']}")
    tms = [r["target_margin_pct"] for r in t["rows"]]
    check(tms == sorted(tms) and len(tms) == 3, "rows are target -5 / target / +5", str(tms))
    for r in t["rows"]:
        v = [x for x in r["values"] if x is not None]
        check(v == sorted(v, reverse=True), f"value falls as the margin arrives later ({r['target_margin_pct']}%)",
              str(r["values"]))


def test_card_renders_the_table():
    node = shutil.which("node")
    if not node:
        print("SKIP: node not available")
        return
    row = _row()
    js = _card_js() + "\nconsole.log(JSON.stringify(youngPanel(%s)));\n" % json.dumps(row)
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(js)
        path = fh.name
    try:
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(path)
    check(r.returncode == 0, "youngPanel renders in node", r.stderr[-800:])
    html = json.loads(r.stdout) if r.returncode == 0 else ""
    check("ตามปีที่ margin ถึงเป้า" in html and "ปี 3" in html and "ปี 10" in html,
          "the card shows the margin-year sensitivity table", html[-600:])
    check("undefined" not in html and "NaN" not in html, "no undefined/NaN in the panel")
    check("ภายในปีที่ 10" in html, "the inputs hover names the margin year")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "E2 YOUNG MARGIN YEAR OK")
