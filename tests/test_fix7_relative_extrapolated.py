"""Round 7 (live check 2026-12-20): a peer fit read outside the peers' range gives no value.

HIMS at margin -7.1% sat left of every peer; the line, extended there, gave 0.02x EV/Sales
and the card read "dearer than the group by 7,506%". implied() now marks the read as
extrapolated, withholds value_regression (which the FV outlier check also reads), and the
card shows the firm's own multiple with a note instead of a group level and premium."""
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import relative as R
from tests._harness import check, run_suite
from tests.test_relative_peers import pt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _model():
    pts = [pt(f"P{i}", 1 + 20 * m, m, .1) for i, m in enumerate([.1, .15, .2, .25, .3])]
    return R.fit(pts)[0]


def test_inside_the_range_still_values():
    out = R.implied(_model(), {"ev_sales": 5, "margin": .2, "growth": .1, "revenue": 100}, 50, 10)
    check(out["extrapolated"] is False and out["value_regression"] == 45.0, "inside: valued", out)


def test_outside_the_range_gives_no_value():
    out = R.implied(_model(), {"ev_sales": 1.4, "margin": -.07, "growth": .1, "revenue": 100}, 50, 10)
    check(out["extrapolated"] is True and out["value_regression"] is None,
          "outside: no peer value from an extended line", out)
    check(out["value_median"] is not None, "the peer median still shows", out)


def _scatter(rel):
    js = ""
    for f in ("format.js", "card_value.js"):
        with open(os.path.join(ROOT, "static", "js", f), encoding="utf-8") as fh:
            js += fh.read() + "\n"
    row = {"ticker": "HIMS", "price": 13.31, "relative": rel}
    js = ("const document={getElementById:()=>null,addEventListener:()=>{}};const window={};"
          "const localStorage={getItem:()=>null,setItem:()=>{}};\n" + js
          + "\nconsole.log(JSON.stringify(relativeScatter(%s)));\n" % json.dumps(row))
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
    return r.returncode, (json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else r.stderr[-600:])


REL = {"target_margin": -0.071, "target_ev_sales": 1.37, "implied_ev_sales": 0.02,
       "target_growth": 0.59, "value_regression": None,
       "model": {"coef": [0.1, 8, 0.1], "terms": ["margin", "growth"],
                 "peers": [{"symbol": "A", "margin": 0.02, "ev_sales": 0.7},
                           {"symbol": "B", "margin": 0.1, "ev_sales": 1.3}]}}


def test_card_drops_the_premium_when_extrapolated():
    if not shutil.which("node"):
        return
    rc, t = _scatter(dict(REL, extrapolated=True,
                          flags=["target margin outside the peers' range (extrapolated)"]))
    check(rc == 0, "the scatter renders under node", str(t))
    check("แพงกว่ากลุ่ม" not in t and "นอกช่วงของ peer" in t and "วงกลม =" not in t,
          "no group level or premium, and the card says why", t[-500:])
    # a block stored before this change carries only the flag
    rc, t2 = _scatter(dict(REL, flags=["target margin outside the peers' range (extrapolated)"]))
    check(rc == 0 and "แพงกว่ากลุ่ม" not in t2, "an older stored block is read the same way", str(t2)[-300:])


def test_card_keeps_the_premium_inside_the_range():
    if not shutil.which("node"):
        return
    rc, t = _scatter(dict(REL, implied_ev_sales=1.1, value_regression=11.0, extrapolated=False, flags=[]))
    check(rc == 0 and "แพงกว่ากลุ่ม" in t, "inside the range the premium still shows", str(t)[-300:])


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fix7_relative_extrapolated PASSED")
