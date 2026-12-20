"""Round 5, review Q2 / X2 (+ X3): the THB view (5d) uses section 5's cash basis and holdings.

Round 4 held the cash for the horizon in section 5 (invested book's loss x invested share)
but the THB view still read a daily-rebalanced series with the cash inside, so its
"Hist VaR 95%" in USD read 42.4 beside section 5's Historical 37.5 at 1 year with 31% cash
(70.9 vs 57.0 at 5 years). Section 5 also withheld Bootstrap / Historical for a book with a
no-history holding while 5d measured the others scaled up: two policies for one question.

Now: one policy (_measured_book) for section 5's Bootstrap / Historical rows and 5d, the
holdings with >= 60 returns, weights scaled up, the others never counted as cash; 5d reads
the invested book's returns with invested = 1 - cash, cash held. The cash is USD: flat in
the USD column, moving with USD/THB in the THB column. On the same days the USD figure
equals section 5's Historical row."""
import datetime as dt
import math
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import risk_report
from tests._harness import check
from tests.test_fix2_r_var_headline import DATES, _provider, _rets
from tests.test_fix3_r_var_horizon import _node, _text
from tests.test_risk_report import _store


def _fx_same_days():
    """USD/THB from the day before the first price day, so every portfolio day pairs."""
    d0 = (dt.date.fromisoformat(DATES[0]) - dt.timedelta(days=1)).isoformat()
    return [{"d": d0, "v": 35.0}] + [{"d": d, "v": 35.0 * (1 + 0.004 * math.sin(i / 3.0))}
                                     for i, d in enumerate(DATES)]


def _hot():
    r = _rets()
    for t in ("AAA", "BBB", "CCC"):
        r[t] = [2.2 * x for x in r[t]]
    return r


def _desk(tickers, rets, years=1.0, cash=None, fx=_fx_same_days):
    s = _store(tickers)
    if cash:
        s["cash"] = {"usd": cash}
    p, _ = risk_report.build(s, "", 0, 250, 20.0, years, False, fetch_returns=_provider(rets),
                             fetch_long=lambda t: {}, fetch_fx=fx)
    assert p["status"] == "ok", p
    return p


def test_on_the_same_days_the_usd_hist_var_equals_section_5():
    for cash in (None, 1500.0, 3500.0):
        for yrs in (1.0, 5.0):
            p = _desk(["AAA", "BBB", "CCC"], _hot(), yrs, cash)
            st, th = p["stress"], p["thb_view"]
            check(th["n"] == st["var_hist"]["n"], f"cash {p['snapshot']['cash_pct']}% {yrs:.0f}y: same days",
                  f"{th['n']} vs {st['var_hist']['n']}")
            check(th["var95_usd_pct"] == st["var_hist"]["var95_pct"],
                  f"cash {p['snapshot']['cash_pct']}% {yrs:.0f}y: 5d USD = section 5 Historical",
                  f"{th['var95_usd_pct']} vs {st['var_hist']['var95_pct']}")


def test_a_no_history_holding_is_treated_the_same_in_section_5_and_5d():
    p = _desk(["AAA", "BBB", "CCC", "NOHIST"], _hot(), 3.0, 2000.0)
    st, th = p["stress"], p["thb_view"]
    scope = st["headline"].get("comparison_scope") or {}
    check(st["headline"]["reason"] == "no_history" and st["var"] == st["var_param"],
          "the headline stays parametric over every holding", str(st["headline"]))
    check(st["var_hist"]["var95_pct"] is not None and st["var_boot"]["var95_pct"] is not None,
          "section 5 measures Bootstrap / Historical on the holdings with history", str(st["var_hist"]))
    check(scope.get("left_out") == th["left_out"] == [{"ticker": "NOHIST", "days": 0}]
          and scope.get("covered") == th["covered"] and scope.get("covered_weight_pct") == th["covered_weight_pct"],
          "one scope in both places", f"{scope} | {th.get('left_out')} {th.get('covered')}")
    check(th["var95_usd_pct"] == st["var_hist"]["var95_pct"], "and the same USD figure",
          f"{th['var95_usd_pct']} vs {st['var_hist']['var95_pct']}")


def test_the_cash_is_held_and_moves_with_the_baht_only_in_the_thb_column():
    book = [0.01, -0.02, 0.015, -0.005] * 20
    dates = DATES[1:81]
    fx = [{"d": DATES[0], "v": 35.0}] + [{"d": d, "v": 35.0 * (1 + 0.002 * (i + 1))} for i, d in enumerate(dates)]
    inv = 0.6
    v = riskeng.thb_view(book, dates, fx, 1.0, invested=inv)
    b_end = math.prod(1 + r for r in book)
    held = (1 - inv) + inv * b_end - 1
    check(abs(v["return_usd_pct"] - round(held * 100, 1)) < 0.051, "USD return = cash held + invested x book",
          f"{v['return_usd_pct']} vs {held * 100:.2f}")
    f_end = fx[-1]["v"] / fx[0]["v"]
    want_thb = ((1 - inv) + inv * b_end) * f_end - 1
    check(abs(v["return_thb_pct"] - round(want_thb * 100, 1)) < 0.051,
          "THB return = (cash + invested x book) x USD/THB: the cash moves with the baht",
          f"{v['return_thb_pct']} vs {want_thb * 100:.2f}")
    flat = [{"d": DATES[0], "v": 35.0}] + [{"d": d, "v": 35.0} for d in dates]
    vf = riskeng.thb_view(book, dates, flat, 5.0, invested=inv)
    check(vf["var95_thb_pct"] == vf["var95_usd_pct"] and vf["vol_thb_pct"] == vf["vol_usd_pct"],
          "a flat baht leaves the THB column equal to the USD one", str(vf))
    check(vf["var95_usd_pct"] == riskeng.historical_var(book, 5.0, invested=inv)["var95_pct"],
          "the USD VaR is section 5's historical_var with the invested share")


def test_the_baht_var_reads_the_currency_through_the_held_cash():
    p0 = _desk(["AAA", "BBB", "CCC"], _hot(), 5.0)
    p1 = _desk(["AAA", "BBB", "CCC"], _hot(), 5.0, 3500.0)
    t0, t1 = p0["thb_view"], p1["thb_view"]
    inv = 1 - p1["snapshot"]["cash_pct"] / 100
    check(abs(t1["var95_usd_pct"] - inv * t0["var95_usd_pct"]) <= 0.15,
          "USD: cash held scales the loss by the invested share", f"{t1['var95_usd_pct']} vs {inv} x {t0['var95_usd_pct']}")
    # a book that is almost all cash: flat in USD, the USD/THB risk itself in THB
    import random
    rnd = random.Random(3)
    dates = DATES[1:301]
    lvl, fx = 35.0, [{"d": DATES[0], "v": 35.0}]
    for d in dates:
        lvl *= 1 + rnd.gauss(0, 0.004)
        fx.append({"d": d, "v": lvl})
    book = [rnd.gauss(0, 0.01) for _ in dates]
    v = riskeng.thb_view(book, dates, fx, 1.0, invested=0.001)
    fxr = [fx[i + 1]["v"] / fx[i]["v"] - 1 for i in range(len(dates))]
    want = riskeng.historical_var(fxr, 1.0)["var95_pct"]
    check(v["var95_usd_pct"] <= 0.1 and abs(v["var95_thb_pct"] - want) <= 0.3,
          "all cash: USD VaR ~0, THB VaR = the USD/THB move's own VaR",
          f"usd {v['var95_usd_pct']} thb {v['var95_thb_pct']} fx {want}")


def test_the_screen_states_the_policy_and_the_cash_in_both_places():
    if not shutil.which("node"):
        return
    p = _desk(["AAA", "BBB", "CCC", "NOHIST"], _hot(), 1.0, 2000.0)
    s5 = _text(_node("stressHTML(d)", p))
    d5 = _text(_node("thbViewHTML(d.thb_view,d.stress.var_param.horizon_days,d.stress.var_hist)", p))
    for name, t in (("section 5", s5), ("5d", d5)):
        check("ไม่รวม NOHIST (ไม่มีประวัติราคา) — ถือว่าตัวนั้นขยับเหมือนตัวที่คิด (ไม่ใช่เงินสด)" in t,
              f"{name}: how a no-history holding is treated", t[:600])
        check("นับเป็นเงินสด" not in t, f"{name}: never called cash")
    check("Bootstrap / Historical คิดจาก 3 ตัวที่มีประวัติราคาอย่างน้อย 60 วัน" in s5 and "Parametric คิดทุกตัว" in s5,
          "section 5 says which rows read the scope", s5[:900])
    check("เพราะ NOHIST ไม่มีประวัติราคา — Bootstrap คิดตัวที่ไม่มีประวัติราคาไม่ได้" in s5, "the headline reason", s5[:900])
    check(">Historical 1 ปี (ข้อมูล 500 วัน)" in _node("stressHTML(d)", p), "the Historical row is shown")
    check("ถือไว้ทั้งช่วงแบบส่วน 5: ในคอลัมน์ USD ไม่ขยับ ในคอลัมน์ THB ขยับตามค่าเงิน USD/THB" in d5,
          "5d says the cash is held and moves with the baht", d5)
    check("Hist VaR ฝั่ง USD = แถว Historical ในส่วน 5" in d5, "same days: the USD VaR is section 5's", d5)
    q = _desk(["AAA", "BBB", "CCC"], _hot(), 1.0, None, fx=lambda: [{"d": d, "v": 35.0 + 0.01 * i} for i, d in enumerate(DATES)])
    dq = _text(_node("thbViewHTML(d.thb_view,d.stress.var_param.horizon_days,d.stress.var_hist)", q))
    check("บน 499 วันที่มีค่าเงินบาทด้วย (ส่วน 5 ใช้ 500 วัน)" in dq, "other days: the label says so", dq)
    check("เงินสด" not in dq, "no cash: no cash line", dq)


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix5_r_thb_cash PASSED")
