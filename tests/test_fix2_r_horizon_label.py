"""Round 2, review C3: the bootstrap VaR and its odds line name the horizon it compounded
over (1, 3 or 5 years from the Risk Desk's horizon), never a fixed "1 ปี"."""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import risk_report
from tests.test_alloc_corr import _provider, _store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = {"AA": dict(sector="Technology", beta=1.2), "BB": dict(sector="Healthcare", beta=0.8)}
_R = random.Random(11)
YEAR = {t: [_R.gauss(0.0004, 0.015) for _ in range(300)] for t in SPEC}


def render_stress(p):
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f), encoding="utf-8").read()
                    for f in ("format.js", "charts.js", "risk.js"))
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(p, fh, default=str)
    js = ("global.document={getElementById:()=>null,querySelectorAll:()=>[]};global.window={};"
          "global.localStorage={getItem:()=>null,setItem:()=>{}};" + src +
          ";const d=JSON.parse(require('fs').readFileSync(process.argv[1],'utf8'));"
          "console.log(JSON.stringify(stressHTML(d)));")
    res = subprocess.run(["node", "-e", js, fh.name], capture_output=True, text=True, timeout=60)
    os.unlink(fh.name)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


def _payload(years):
    p, _ = risk_report.build(_store(SPEC), "", 0, 250, 20.0, years, False,
                             fetch_returns=_provider(YEAR), fetch_long=lambda t: {})
    return p


def test_the_label_follows_the_horizon():
    if not shutil.which("node"):
        return
    for years, label in ((1.0, "1 ปี"), (3.0, "3 ปี"), (5.0, "5 ปี")):
        p = _payload(years)
        assert p["stress"]["var"]["horizon_days"] == round(252 * years), p["stress"]["var"]
        html = render_stress(p)
        assert f"Bootstrap VaR 95% ({label})" in html and f"โอกาสใน {label}:" in html, (years, html)
        if years != 1.0:
            assert "1 ปี" not in html, html


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix2_r_horizon_label PASSED")
