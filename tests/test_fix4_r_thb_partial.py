"""Round 4, review W3: one holding without (enough) history no longer blanks the THB section.

Section 5d measured the book on the dates EVERY holding shares, so a holding with no price
history (0 shared days) or a thin one (30) left only "ต้องมีวันที่ตรงกันอย่างน้อย 60 วัน (มี 0)"
and named nobody. It is now measured on the holdings with at least 60 returns of their
own; their weights are scaled up to the same invested share (the others are assumed to move
like them, never counted as cash), and a line above the table says how many holdings it
read, what share of the invested book they are, and names the others with their day count."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import risk_report
from tests._harness import check
from tests.test_fix2_r_var_headline import _fx, _provider, _rets
from tests.test_fix3_r_var_horizon import _node, _text
from tests.test_risk_report import _store


def _desk(tickers, rets, cash=None):
    s = _store(tickers)
    if cash:
        s["cash"] = {"usd": cash}
    p, _ = risk_report.build(s, "", 0, 250, 20.0, 1.0, False, fetch_returns=_provider(rets),
                             fetch_long=lambda t: {}, fetch_fx=_fx)
    assert p["status"] == "ok", p
    return p


def _thin():
    r = _rets()
    r["THIN"] = r["AAA"][-30:]
    return r


def test_no_history_and_thin_holdings_leave_the_rest_measured():
    for name, tks, rets, left in (("NOHIST", ["AAA", "BBB", "CCC", "NOHIST"], _rets(), [("NOHIST", 0)]),
                                  ("THIN", ["AAA", "BBB", "CCC", "THIN"], _thin(), [("THIN", 30)])):
        v = _desk(tks, rets)["thb_view"]
        check(v["status"] == "ok" and v["n"] >= 400, f"{name}: the THB table is measured", str(v)[:200])
        check([(x["ticker"], x["days"]) for x in v["left_out"]] == left, f"{name}: the holding left out is named",
              str(v.get("left_out")))
        check(sorted(v["covered"]) == ["AAA", "BBB", "CCC"] and 0 < v["covered_weight_pct"] < 100,
              f"{name}: covered holdings and their share", str((v["covered"], v["covered_weight_pct"])))


def test_the_covered_weights_add_to_the_invested_share():
    """The view equals thb_view on the covered holdings with weights scaled to the invested
    share: the left-out holding is not counted as cash (vol not diluted)."""
    tks = ["AAA", "BBB", "CCC", "NOHIST"]
    s = _store(tks)
    s["cash"] = {"usd": 3000}
    p, _ = risk_report.build(s, "", 0, 250, 20.0, 1.0, False, fetch_returns=_provider(_rets()),
                             fetch_long=lambda t: {}, fetch_fx=_fx)
    v = p["thb_view"]
    book = risk_report._book(s)
    w = riskeng.capital_weights(book.positions)
    inv = 1 - p["snapshot"]["cash_pct"] / 100
    cov = {t: w[t] for t in ("AAA", "BBB", "CCC")}
    k = 1 / sum(cov.values())          # round 5 (Q2): the invested book, cash held as invested=
    rd = _provider(_rets())(["AAA", "BBB", "CCC"])[0]
    pr, pd = riskeng.portfolio_returns_dated(rd, ["AAA", "BBB", "CCC"], {t: x * k for t, x in cov.items()})
    want = riskeng.thb_view(pr, pd, _fx(), 1.0, invested=inv)
    check(abs(v["vol_usd_pct"] - want["vol_usd_pct"]) < 0.11 and v["var95_usd_pct"] == want["var95_usd_pct"],
          "scaled to the invested share", f"{v['vol_usd_pct']} vs {want['vol_usd_pct']}")
    diluted = riskeng.portfolio_returns_dated(rd, ["AAA", "BBB", "CCC"], {t: x * inv for t, x in cov.items()})
    vd = riskeng.thb_view(*diluted, _fx(), 1.0)
    check(v["vol_usd_pct"] > vd["vol_usd_pct"], "not diluted as if the holding were cash",
          f"{v['vol_usd_pct']} vs {vd['vol_usd_pct']}")


def test_a_book_with_no_measurable_holding_says_so_and_names_it():
    v = _desk(["NOHIST"], _rets())["thb_view"]
    check(v["status"] == "insufficient" and v["left_out"] == [{"ticker": "NOHIST", "days": 0}],
          "nothing measurable: insufficient with the name", str(v))


def test_the_screen_names_the_scope_and_the_holdings_left_out():
    p = _desk(["AAA", "BBB", "CCC", "THIN", "NOHIST"], _thin())
    t = _text(_node("thbViewHTML(d.thb_view,d.stress.var_param.horizon_days)", p))
    check("คิดจาก 3 ตัวที่มีประวัติราคาอย่างน้อย 60 วัน" in t and "ของเงินที่ลงทุน) โดยขยายน้ำหนักให้เต็มส่วนที่ลงทุน" in t,
          "the line says what the view measures", t[:300])
    check("ไม่รวม NOHIST (ไม่มีประวัติราคา), THIN (มีประวัติราคา 30 วัน)" in t, "the left-out holdings are named", t[:300])
    check(t.index("คิดจาก") < t.index("Vol (ต่อปี)"), "the scope is read before the figures")
    check("Hist VaR 95% (1 ปี)" in t and "ต้องมีวันที่ตรงกัน" not in t, "the table is drawn", t[:400])
    full = _text(_node("thbViewHTML(d.thb_view,d.stress.var_param.horizon_days)", _desk(["AAA", "BBB", "CCC"], _rets())))
    check("ไม่รวม" not in full and "คิดจาก" not in full, "a fully covered book prints no scope line")
    none = _text(_node("thbViewHTML(d.thb_view,1)", _desk(["NOHIST"], _rets())))
    check("จึงคิดมุมเงินบาทไม่ได้" in none and "ไม่รวม NOHIST (ไม่มีประวัติราคา)" in none, "the empty state names it", none)


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix4_r_thb_partial PASSED")
