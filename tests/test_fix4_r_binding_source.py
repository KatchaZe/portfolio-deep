"""Round 4, review W2 + P8: the binding drawdown says where it comes from.

Suitability's "drawdown ที่ผูกพัน" is the worse of the worst stress scenario and -VaR99 of
the headline at the chosen horizon. The payload did not say which, so the full book showed
"-38.1%" at 1 year (the GFC scenario) and "-74.5%" at 5 years (Bootstrap VaR 99% over 5
years) under the same label, and the FINDING line called the second a "stress drawdown".
suitability() now returns binding_source, and Suitability, its aria-label and the FINDING /
ok line print it: "(จากฉาก GFC 2008)" or "(จาก Bootstrap VaR 99% 5 ปี)"."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import risk_report
from tests._harness import check
from tests.test_fix2_r_var_headline import _fx, _provider, _rets
from tests.test_fix3_r_var_horizon import _node, _text
from tests.test_risk_report import _store

ROWS = [{"key": "gfc_2008", "label": "GFC 2008", "loss_pct": -38.1},
        {"key": "broad_selloff", "label": "Broad equity sell-off", "loss_pct": -20.0}]


def _desk(tickers, rets, years, cash=None, tol=20.0):
    s = _store(tickers)
    if cash:
        s["cash"] = {"usd": cash}
    p, _ = risk_report.build(s, "", 0, 250, tol, years, False, fetch_returns=_provider(rets),
                             fetch_long=lambda t: {}, fetch_fx=_fx)
    assert p["status"] == "ok", p
    return p


def test_the_source_names_the_scenario_or_the_var():
    a = riskeng.suitability(ROWS, {"var99_pct": 30.0, "method": "block bootstrap (demeaned)",
                                   "horizon_days": 252}, 20.0)
    check(a["binding_source"] == {"kind": "scenario", "key": "gfc_2008", "label": "GFC 2008"}
          and a["binding_drawdown_pct"] == -38.1, "a worse scenario binds", str(a))
    b = riskeng.suitability(ROWS, {"var99_pct": 74.5, "method": "block bootstrap (demeaned)",
                                   "horizon_days": 1260}, 20.0)
    check(b["binding_source"] == {"kind": "var99", "method": "bootstrap", "horizon_days": 1260}
          and b["binding_drawdown_pct"] == -74.5, "a worse VaR99 binds, with method and horizon", str(b))
    c = riskeng.suitability([], {"var99_pct": 41.0, "method": "parametric-lognormal", "horizon_days": 756}, 20.0)
    check(c["binding_source"]["method"] == "parametric", "parametric VaR99", str(c))
    d = riskeng.suitability(ROWS, {"var99_pct": 38.1, "method": "parametric-lognormal"}, 20.0)
    check(d["binding_source"]["kind"] == "scenario", "a tie goes to the scenario", str(d))
    e = riskeng.suitability([], {}, 20.0)
    check(e["binding_source"] is None and e["binding_drawdown_pct"] is None, "nothing to bind", str(e))


def test_the_desk_returns_the_source_on_the_recheck_books():
    p1 = _desk(["AAA", "BBB", "CCC"], _rets(), 1.0, cash=2000)
    src = p1["suitability"]["binding_source"]
    worst = min(p1["stress"]["hypothetical"] + p1["stress"]["historical"], key=lambda r: r["loss_pct"])
    check(src["kind"] == "scenario" and src["label"] == worst["label"]
          and p1["suitability"]["binding_drawdown_pct"] == worst["loss_pct"],
          "full book + cash, 1 year: the worst scenario binds", str((src, worst["label"])))
    p5 = _desk(["AAA", "BBB", "CCC"], _rets(), 5.0)
    src = p5["suitability"]["binding_source"]
    check(src == {"kind": "var99", "method": "bootstrap", "horizon_days": 1260},
          "full book, 5 years: Bootstrap VaR 99% over 1260 days binds", str(src))


def _suit_text(p):
    return _text(_node("suitabilityHTML(d)", p))


def test_suitability_and_the_finding_say_the_source():
    p1 = _desk(["AAA", "BBB", "CCC"], _rets(), 1.0, cash=2000)
    lab = p1["suitability"]["binding_source"]["label"]
    t = _suit_text(p1)
    check(f"(จากฉาก {lab})" in t, "Suitability names the scenario", t)
    p5 = _desk(["AAA", "BBB", "CCC"], _rets(), 5.0)
    html = _node("suitabilityHTML(d)", p5)
    check("(จาก Bootstrap VaR 99% 5 ปี)" in _text(html), "Suitability names the VaR, method and horizon", _text(html))
    check('aria-label="drawdown ที่ผูกพัน' in html and "(จาก Bootstrap VaR 99% 5 ปี) เทียบขีดรับได้" in html,
          "the aria-label carries the source", html[:300])
    story = _text(_node("riskStory(d)", p5))
    check("stress drawdown" not in story, "a VaR is never called a stress drawdown", story[:300])
    check("FINDING หลัก: drawdown ที่ผูกพัน" in story and "(จาก Bootstrap VaR 99% 5 ปี) เกินขีดรับได้" in story,
          "the FINDING line names the source", story[:300])
    p7 = _desk(["AAA", "BBB", "CCC", "NEW"], _rets(130), 5.0)
    check("(จาก Parametric VaR 99% 5 ปี)" in _suit_text(p7), "a parametric headline is named as such")
    ok = _desk(["AAA", "BBB", "CCC"], _rets(), 1.0, cash=2000, tol=90.0)
    st = _text(_node("riskStory(d)", ok))
    check(f"drawdown ที่ผูกพัน" in st and f"(จากฉาก {lab}) ยังอยู่ในขีดรับได้" in st,
          "within tolerance, the line names the source too", st[:300])


def test_an_old_payload_prints_no_source():
    p = _desk(["AAA", "BBB", "CCC"], _rets(), 1.0)
    p["suitability"].pop("binding_source")
    t = _suit_text(p)
    check("(จาก" not in t and "drawdown ที่ผูกพัน" in t, "no source, no parenthesis", t)


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix4_r_binding_source PASSED")
