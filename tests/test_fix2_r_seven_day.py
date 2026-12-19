"""Round 2, review C16 + U14: 7-day assets and the covariance tag.

C16: BTC-USD / ETH-USD trade on weekends, so over the same months they carry ~40% more
returns than a stock. That alone no longer counts as the stocks having a "short" history
(the pairwise path is chosen on calendar reach, not on counts), a 7-day series is put on
the book's trading days before its vol is measured, and the Ledoit-Wolf intensity is
measured per window: pairs between long names on the long names' common window, pairs
touching a short name on the window every name shares.
U14: the tag names the short holding and its day count and prints no δ; the legend
states each intensity once."""
import datetime as dt
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import risk_report
import tests.test_fix_r4_short_history as R4
from tests.test_risk_report import _store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_rnd = random.Random(3)
START = dt.date(2025, 6, 2)
DAYS = [START + dt.timedelta(days=i) for i in range(560)]
WK = [d.isoformat() for d in DAYS if d.weekday() < 5]
ALL = [d.isoformat() for d in DAYS]
_M = {d: _rnd.gauss(0, 0.01) for d in ALL}
SERIES = {"AAA": ([0.9 * _M[d] + _rnd.gauss(0, 0.01) for d in WK], WK),
          "BBB": ([0.7 * _M[d] + _rnd.gauss(0, 0.012) for d in WK], WK),
          "BTC-USD": ([1.5 * _M[d] + _rnd.gauss(0, 0.03) for d in ALL], ALL),
          "NEW": ([1.2 * _M[d] + _rnd.gauss(0, 0.02) for d in WK[-100:]], WK[-100:])}
for _s in ("SPY", "QQQ", "GLD", "IBIT"):
    SERIES[_s] = ([_M[d] for d in WK], WK)


def _rdata(tickers):
    return {t: {"returns": SERIES[t][0], "dates": SERIES[t][1], "vol": None, "source": "yahoo",
                "as_of": WK[-1], "n": len(SERIES[t][0])} for t in tickers}


def _provider(tickers, *a, **k):
    return _rdata(tickers), 0, {"cache": "miss", "key": "t", "quota_degraded": False}


def _book(tickers):
    s = {"holdings": {}, "facts": {}, "momentum": {}, "updated": {}}
    for t in tickers:
        s["holdings"][t] = {"shares": 10}
        s["facts"][t] = {"price": 100.0, "sector": "Technology", "currency": "USD", "beta": 1.0}
    p, _ = risk_report.build(s, "", 0, 250, 20.0, 1.0, False, fetch_returns=_provider,
                             fetch_long=lambda t: {})
    return p


def test_weekend_days_do_not_make_the_stocks_short():
    p = _book(["AAA", "BBB", "BTC-USD"])
    assert "pairwise" not in p["meta"]["cov_tag"], p["meta"]["cov_tag"]
    assert p["meta"]["cov_mode"] == "realized" and p["meta"].get("shrinkage_short") is None, p["meta"]
    assert p["stress"]["headline"]["method"] == "bootstrap", p["stress"]["headline"]
    assert p["stress"]["headline"]["window_days"] == len(WK), p["stress"]["headline"]


def test_a_7_day_vol_is_measured_on_trading_days_in_the_pairwise_path():
    tk = ["AAA", "BBB", "BTC-USD", "NEW"]
    _cov, mode, tag, _px, _n, raw, shrink = risk_report._covariance(_rdata(tk), tk, None)
    assert mode == "realized" and "pairwise: NEW 100 วัน · ตัวอื่น 400 วัน" in tag and "BTC-USD" not in tag, tag
    btc = riskeng.compound_onto(*SERIES["BTC-USD"], WK)[0]      # weekends compounded (N3)
    i = tk.index("BTC-USD")
    assert abs(raw[i][i] - riskeng.annualized_vol(btc) ** 2) < 1e-12, (raw[i][i], btc[:3])
    assert shrink["short"]["tickers"] == ["NEW"], shrink


def test_shrinkage_is_measured_on_the_window_each_pair_uses():
    tk = ["AAA", "BBB", "CCC", "NEW"]
    rd = R4._provider(tk)[0]
    _cov, _m, tag, _px, _n, _raw, shrink = risk_report._covariance(rd, tk, None)
    longs = ["AAA", "BBB", "CCC"]
    d_long = riskeng.ledoit_wolf(riskeng.align_on_dates(rd, longs)[0], longs)[1]
    d_all = riskeng.ledoit_wolf(riskeng.align_on_dates(rd, tk)[0], tk)[1]
    assert shrink["delta"] == round(d_long, 3) and shrink["short"]["delta"] == round(d_all, 3), shrink
    assert shrink["delta"] < shrink["short"]["delta"], shrink   # long pairs are better measured
    assert "δ" not in tag, tag


def test_the_legend_states_each_intensity_once():
    if not shutil.which("node"):
        return
    p, _ = risk_report.build(_store(["AAA", "BBB", "CCC", "NEW"]), "", 0, 250, 20.0, 1.0, False,
                             fetch_returns=R4._provider, fetch_long=lambda t: {})
    m = p["meta"]
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f), encoding="utf-8").read()
                    for f in ("format.js", "charts.js", "risk.js"))
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(m, fh)
    js = ("global.document={getElementById:()=>null,querySelectorAll:()=>[]};global.window={};"
          "global.localStorage={getItem:()=>null,setItem:()=>{}};" + src +
          ";const d=JSON.parse(require('fs').readFileSync(process.argv[1],'utf8'));"
          "console.log(JSON.stringify(panelLegend(d)));")
    res = subprocess.run(["node", "-e", js, fh.name], capture_output=True, text=True, timeout=60)
    os.unlink(fh.name)
    assert res.returncode == 0, res.stderr
    html = json.loads(res.stdout.strip().splitlines()[-1])
    assert "δ" not in html, html
    assert f"correlation เฉลี่ย {m['shrinkage'] * 100:.0f}%" in html, html
    import re
    got = re.search(r"คู่ที่มี NEW (\d+)%", html)
    assert got and abs(int(got.group(1)) - m["shrinkage_short"]["delta"] * 100) <= 0.51, html
    assert "pairwise: NEW 80 วัน · ตัวอื่น 500 วัน" in html, html


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix2_r_seven_day PASSED")
