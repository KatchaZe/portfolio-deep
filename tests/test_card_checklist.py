"""The pre-buy checklist, its data fixes and the follow-up record (work order 2026-12-31, round 2).

Each test names the defect it would catch."""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                                            # noqa: E402
from domain import checklist, checklist_lines, signal_log, tam_check     # noqa: E402
from domain.engine import get_engine                                     # noqa: E402
from domain.engine import deep_v82 as E                                  # noqa: E402
from domain.facts import FinancialFacts                                  # noqa: E402
from pipeline import daily, moat_edge                                    # noqa: E402
from sources import sec_concept                                          # noqa: E402
from tests._harness import check, run_suite                              # noqa: E402

SOFT = "Software (System & Application)"          # lines 15.7% and 8.7% in the 2027 table


def _facts(**kw):
    f = {"ticker": "AAA", "company": "A", "sector": "Technology", "cfo": 50.0, "capex": 5.0, "sbc": 5.0,
         "revenue": 100.0, "net_income": 20.0, "total_assets": 200.0, "damodaran_industry": SOFT}
    return dict(f, **kw)


def _result(moat="wide", rating="HOLD", need=0.10, company_type="standard"):
    return {"recommendation": rating, "company_type": company_type, "uncertainty": {"add_min_mos": need},
            "key_metrics": {"labels": {"moat": {"value": moat}}}}


def _level(f, r=None):
    return checklist.business(f, r or _result())["level"]


def test_levels():
    check(_level(_facts()) == "strong", "three passes")
    check(_level(_facts(cfo=24.0, net_income=24.0)) == "middle", "a wide moat alone is one pass")
    check(_level(_facts(cfo=24.0, net_income=24.0), _result("narrow")) == "weak", "no pass")
    check(_level(_facts(sbc=35.0), _result("narrow")) == "middle", "SBC is a cost: FCF after it fails the line")
    check(_level(_facts(capex=None)) == "strong", "two passes decide, whatever is missing")
    check(_level(_facts(capex=None), _result("narrow")) is None, "one pass and one unknown is undecided")
    got = checklist.business(_facts(), _result(company_type="financial"))
    check(got["level"] is None and got["why"], "a financial firm was not tested, and the card says so")


def test_lines_are_the_industrys_own_median():
    row = checklist_lines.LINES[SOFT]
    check(checklist.lines(SOFT) == {"fcf": row[0], "earnings_quality": row[1], "n": row[2], "fixed": False},
          "the industry's medians")
    few = next(i for i, r in checklist_lines.LINES.items() if r[2] < checklist.MIN_COMPANIES)
    check(checklist.lines(few)["fcf"] == 0.08 and checklist.lines(few)["fixed"], "too few companies: the fixed pair", few)
    check(checklist.lines("no such group")["fixed"], "an unknown group: the fixed pair")
    f = _facts(cfo=20.0, capex=5.0, sbc=5.0)                      # FCF 10%: over 8%, under software's line
    check(checklist.business(f, _result())["passes"]["fcf"] is False, "8% is not enough in software")
    from sources import damodaran
    known = {r.split("|")[0] for r in open(damodaran.__file__, encoding="utf-8").read().splitlines() if r.count("|") == 2}
    strange = [i for i in checklist_lines.LINES if i not in known]
    check(len(strange) <= 3, "industry names are spelled as Damodaran's tables", str(strange))


def test_a_gain_on_investments_is_not_profit_without_cash():
    f = _facts(operating_income=25.0, income_before_tax=85.0, tax_expense=17.0, net_income=68.0, interest_expense=0.0,
               total_debt=0.0, cash=0.0)
    got = checklist.ratios(f)["earnings_quality"]
    check(got > (50.0 - 68.0) / 200.0 + 0.1, "GOOGL: 60 of gains is taken out of profit before the test", str(got))


def test_a_20f_filer_falls_back_to_its_last_year():
    day = "2025-12-31"
    f = _facts(capex=None, cfo_annuals_dated=[[day, 40.0]], capex_annuals_dated=[[day, 10.0]],
               sbc_annuals_dated=[[day, 2.0]], revenue_annuals_dated=[[day, 100.0], ["2024-12-31", 90.0]])
    r = checklist.ratios(f)
    check((round(r["fcf"], 2), r["fcf_year"]) == (0.28, day), "NVO: the newest fiscal year, named", str(r))
    f["capex_annuals_dated"] = [["2024-12-31", 10.0]]
    check(checklist.ratios(f)["fcf"] is None, "a year without capex is not filled from an older one")


def test_customers_deposits_are_not_judged():
    keep = config.INDUSTRY_MIX
    try:
        config.INDUSTRY_MIX = {"AAA": {"Retail (General)": 16.0, "Financial Svcs. (Non-bank & Insurance)": 12.0}}
        got = checklist.business(_facts(), _result("narrow"))
        check(got["level"] is None and got["values"]["fcf"] is None and "เงินฝากลูกค้า" in got["why"],
              "MELI: its cash flow holds customers' money", str(got))
    finally:
        config.INDUSTRY_MIX = keep


def test_price_gate_says_what_targets_does():
    gate = checklist.price_gate
    check(gate(_result(rating="BUY"), 30.0) == ("ok", None), "cheap enough")
    g, why = gate(_result(rating="HOLD"), -25.0)
    check(g == "hold" and "MoS" in why, "CELH: a HOLD priced over its fair value is not 'may add'", str(why))
    g, why = gate(_result(rating="HOLD"), 30.0)
    check(g == "hold" and "WACC" in why, "ORCL: cheap, but held at HOLD by its ROIC", str(why))
    check([gate(_result(rating=r), 30.0)[0] for r in ("SELL / AVOID", "NOT RATED", None)]
          == ["expensive", "unrated", "unrated"], "no rating, no adding")
    check(gate(_result(rating="BUY"), None)[0] == "hold", "no fair value, no adding")


def test_off_trend():
    days = [f"{y}-{m}" for y in range(2023, 2027) for m in ("03-31", "06-30", "09-30", "12-31")]
    steady = {d: 100.0 * 1.02 ** i * (1.01 if i % 3 else 1.0) for i, d in enumerate(days)}
    check(abs(checklist.off_trend(steady, growth=True)) < 2, "the usual change")
    check(checklist.off_trend(dict(steady, **{days[-1]: steady[days[-1]] * 1.5}), growth=True) > 3, "a jump")
    check(checklist.off_trend(dict(list(steady.items())[:8]), growth=True) is None, "too short a history")
    check(checklist.off_trend({}) is None and checklist.off_trend(None) is None, "no quarters")


def _ff(**kw):
    rev = 50e9
    f = dict(company="A", sector="Technology", price=100.0, revenue=rev, operating_income=0.3 * rev,
             net_income=0.24 * rev, income_before_tax=0.3 * rev, tax_expense=0.06 * rev, capex=3e9, dep_amort=2e9,
             cfo=0.27 * rev, total_assets=80e9, equity=40e9, total_debt=10e9, cash=8e9, shares_diluted=1e9,
             market_cap=1e11, beta=1.1, growth_lt=0.10, eps_gaap=12.0, forward_eps=13.0,
             revenue_annuals=[48e9, 41e9], revenue_annuals_dated=[["2026-05-31", 48e9], ["2025-05-31", 41e9]])
    return FinancialFacts("AAA", **dict(f, **kw))


def test_receivables_are_read_against_the_same_quarter():
    q = {"2026-11-30": 13.8e9, "2025-11-30": 10e9}                      # +38%; the fiscal year grew 17%
    v = lambda ff: get_engine().evaluate(ff, rf=0.045).eq_verdict       # noqa: E731
    check(v(_ff(receivables=14.5e9, receivables_prior=10e9, revenue_quarters=q)) == "CLEAN",
          "ORCL: receivables +45% in a quarter that grew 38%")
    check(v(_ff(receivables=14.5e9, receivables_prior=10e9)) == "REVIEW", "no quarters: the fiscal year stands in")
    check(v(_ff(receivables=24e9, receivables_prior=10e9, revenue_quarters=q)) == "REVIEW", "+140% is still flagged")
    ff = _ff(deferred_revenue=12e9, deferred_revenue_prior=10e9, revenue_quarters=q)
    get_engine().evaluate(ff, rf=0.045)
    check(any("billings lagging" in f and "+38%" in f for f in ff.flags), "billings read on the same clock", str(ff.flags))


def _share(now=0.40, then=0.38, rivals=60e9):
    members = [{"cik": 1, "revenue_now": rivals * now / (1 - now)}] + [{"cik": c, "revenue_now": rivals / 4} for c in (2, 3, 4, 5)]
    return {"target_share": {"2021": then, "2025": now}, "target_frames_end": {"2021": "2021-12-31", "2025": "2025-12-31"},
            "chart": {"members": members}}


def test_story_reads_rivals_on_the_last_twelve_months():
    own = 40e9
    dated = [["2025-12-31", own], ["2021-12-31", 20e9]]
    dcf = {"path": [{"year": 10, "revenue": 200e9}]}
    a = tam_check.check(dcf, _share(), dated, 0.05, "Chips")
    check(a["warn"] and not a["ttm"] and "CY2025" in a["text"], "calendar years warn first", a["text"])
    b = tam_check.check(dcf, _share(), dated, 0.05, "Chips", revenue_ttm=own, rivals_ttm={c: 60e9 for c in (2, 3, 4, 5)})
    check(b["ttm"] and b["share_now"] == round(40 / 280, 4) and b["share_end"] < a["share_end"] - 0.2,
          "a market that has grown since is not read a year late", str(b))
    hold = tam_check.check({"path": [{"year": 10, "revenue": 68e9}]}, _share(0.62, 0.60, 24.5e9),
                           [["2025-12-31", 40e9], ["2021-12-31", 30e9]], 0.05, "Ads")
    check(hold["share_end"] > 0.5 and not hold["warn"], "GOOGL: holding its 62% is not a warning", str(hold))
    check("ขั้นต่ำ" in tam_check.check(dcf, _share(0.4, 0.2), dated, 0.05, "Chips")["text"], "a floor is called a floor")
    check(tam_check.big_rivals(_share(), 1) == [5, 4, 3, 2], "the firm is not its own rival")


class _SEC:
    def __init__(self, answers):
        self.answers, self.urls = answers, []

    def get(self, url, **_k):
        self.urls.append(url)
        data = self.answers.get(url.rsplit("/", 1)[1][:-5])

        class R:
            status_code = 200 if data else 404

            @staticmethod
            def raise_for_status():
                pass

            @staticmethod
            def json():
                return data
        return R


def _usd(*rows):
    return {"units": {"USD": [{"start": a, "end": b, "val": v, "form": f, "filed": b} for a, b, v, f in rows]}}


def test_twelve_months_of_a_rival():
    sec = _SEC({"Revenues": _usd(("2025-01-01", "2025-12-31", 100, "10-K"), ("2025-01-01", "2025-09-30", 70, "10-Q"),
                                 ("2026-01-01", "2026-09-30", 120, "10-Q"))})
    with tempfile.TemporaryDirectory() as d:
        get = lambda want, day="2027-01-02": sec_concept.load_ttm(d, want, "ua", day, requests_mod=sec)   # noqa: E731
        check(get({7: "us-gaap:Revenues"}) == {7: 150}, "year + this year so far - the same months before")
        n = len(sec.urls)
        check(get({7: "us-gaap:Revenues"}) == {7: 150} and len(sec.urls) == n, "read once a week")
        check(get({8: None}) == {8: 150}, "the concept is not on file: the current ones are tried")
        check(get({7: "us-gaap:Revenues"}, "2027-09-30") == {}, "an old period is not the last twelve months")


def test_moat_edge():
    day = [f"{y}-12-31" for y in range(2025, 2019, -1)]
    roic = lambda r: [[d, r * 50e9 / 0.79] for d in day]                       # noqa: E731
    ic = {d: {"debt": 10e9, "equity": 48e9, "cash": 8e9} for d in day}
    ff = _ff(operating_income_annuals_dated=roic(0.30), revenue_annuals_dated=[[d, 50e9] for d in day])
    ff.ic_components_dated = ic
    val = get_engine().evaluate(ff, rf=0.045)
    fv, km = val.anchor_value, val.key_metrics
    if km["labels"]["moat"]["value"] == "wide":
        moat_edge.attach(ff, val, 0.045)
        gap = E.wide_moat_margin(ff, km["wacc_pct"] / 100)
        check(gap > 1 and "moat_edge" not in val.key_metrics, "a moat far from the line is not warned about", str(gap))
        keep, moat_edge.NEAR = moat_edge.NEAR, 100.0
        try:
            moat_edge.attach(ff, val, 0.045)
        finally:
            moat_edge.NEAR = keep
        e = val.key_metrics["moat_edge"]
        check(val.anchor_value == fv and e["fv_narrow"] < fv, "the warning prices the other side and moves nothing", str(e))
        check(E._MOAT_READ_AS.get() is None, "the what-if does not leak")
    else:
        check(False, "the fixture must read wide", str(km["labels"]["moat"]))


def _series(start, daily_pct, n=420):
    import datetime as dt
    d0 = dt.date.fromisoformat(start)
    return {"dates": [(d0 + dt.timedelta(days=i)).isoformat() for i in range(n)],
            "closes": [100 * (1 + daily_pct) ** i for i in range(n)], "dividend_adjusted": True}


def _log_row(day, **kw):
    return dict({k: None for k in signal_log.SIGNALS}, d=day, px=1.0, seen=day, **kw)


def test_returns_settle_when_due_and_stay():
    h = [_log_row("2027-01-04", biz="strong", action="BUY"), _log_row("2027-01-20", biz="strong", action="HOLD"),
         _log_row("2027-02-01", biz="weak")]
    up, spy = _series("2027-01-01", 0.002, 100), _series("2027-01-01", 0.001, 100)
    got = signal_log.settle(h, up, spy)
    want = 1.002 ** 91 - 1.001 ** 91
    check(abs(got[0]["out"]["m3"] - want) < 1e-3 and "m6" not in got[0]["out"], "three months, over SPY", str(got[0]))
    check("out" not in got[1], "one observation a month")
    check("out" not in got[2], "not due yet")
    check(h[0].get("out") is None, "the caller's log is not touched")
    later = signal_log.settle(got, _series("2027-01-01", 0.005), _series("2027-01-01", 0.001))
    check(later[0]["out"]["m3"] == got[0]["out"]["m3"] and "m12" in later[0]["out"], "a settled return stays")
    s = signal_log.summary({"AAA": later}, {"AAA": {}})
    g = {x["label"]: x for x in s["groups"]}
    check(g["Checklist: ธุรกิจแข็งแรง"]["m3"]["n"] == 1 and g["Checklist: ธุรกิจแข็งแรง"]["done"], "the group has a result")
    check(g["Checklist: ธุรกิจอ่อน"]["now"] == 1 and g["Checklist: ธุรกิจแข็งแรง"]["now"] == 0, "today is the last row")
    empty = signal_log.summary({"AAA": h}, {"AAA": {}})["groups"]
    check(not any(x["done"] for x in empty), "nothing is concluded before twelve months")


def test_a_daily_run_settles_and_keeps_no_series():
    ff = _ff()
    s = {"holdings": {"AAA": {"shares": 1, "avg_cost": 50}}, "facts": {"AAA": ff.to_dict()},
         "results": {"AAA": get_engine().evaluate(ff, rf=0.045).to_dict()}, "momentum": {}, "updated": {},
         "signal_log": {"AAA": [_log_row("2026-09-01", biz="strong")]}}
    run = {"AAA": {"price": 101.0, "v2": {"price_date": "2026-12-30"}, daily.ADJ_KEY: _series("2026-08-25", 0.002, 130)},
           daily.MARKET_KEY: {"spy_close": 700.0, "as_of": "2026-12-30", daily.SPY_ADJ_KEY: _series("2026-08-25", 0.001, 130)}}
    daily.commit_daily(s, run)
    check("m3" in s["signal_log"]["AAA"][0]["out"], "the daily run fills in what came due")
    check(daily.ADJ_KEY not in s["momentum"]["AAA"] and f"\"{daily.ADJ_KEY}\"" not in json.dumps(s), "the price series is not stored")
    check(s["signal_log"]["AAA"][-1]["gate"] in ("ok", "hold", "expensive", "unrated"), "the row carries the card's gate")


JS = ("format", "screen", "card_signals", "card_value", "card_drawer", "card_peer", "charts", "card_checklist", "card",
      "signal_track")


def test_card_render():
    from pipeline import portfolio
    ff = _ff(cfo=5e9, revenue_quarters={})
    res = get_engine().evaluate(ff, rf=0.045).to_dict()
    res["key_metrics"]["moat_edge"] = {"points": 0.47, "fv": 100.0, "fv_narrow": 70.0}
    s = {"holdings": {"AAA": {"shares": 2, "avg_cost": 50.0}}, "facts": {"AAA": ff.to_dict()}, "results": {"AAA": res},
         "momentum": {"AAA": {"price": 100.0, "v2": {"price_date": "2026-12-30", "mom_label": "Weak", "mom_bucket": "Mid",
                                                     "stage": {"stage": 4, "since_weeks": 3, "history": [4]}}}}, "updated": {}}
    row = portfolio.view(s)["rows"][0]
    src = "\n".join(open(os.path.join(ROOT, "static", "js", f"{n}.js"), encoding="utf-8").read() for n in JS)
    run = ("const document={addEventListener(){},getElementById(){return null}},window={},localStorage={getItem(){return null}};\n"
           + src + "\nconst R=" + json.dumps(row) + ";R._w=5;const W=JSON.parse(JSON.stringify(R));delete W.checklist;"
           "console.log(JSON.stringify({face:pcard(R,false),watch:pcard(W,true),earn:DPANES.earn(R,'c-AAA'),"
           "earnW:DPANES.earn(R,'w-AAA'),deep:DPANES.deep(R),track:sigTrackHTML({since:'2026-12-31',groups:"
           "[{label:'G',now:1,m3:{n:2,mean:0.05,beat:1},m6:null,m12:null,done:false}]},[R])}));")
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(run)
    try:
        p = subprocess.run(["node", fh.name], capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        os.unlink(fh.name)
    check(p.returncode == 0, "renders in node", p.stderr[:400])
    out = json.loads(p.stdout)
    face = out["face"].split("<details")[0]
    for want in ("ธุรกิจ", "FCF หลัง SBC", "เงินสดเทียบกำไร", "ต้นทุนเฉลี่ย", "$50.00", "moat ใกล้เส้นมาก", "ไม่นับคะแนน"):
        check(want in face, f"the face shows {want}")
    for gone in ("GARP", "Rank", "Stage", 'class="pstrip"', 'class="qlabs"', 'class="earn3"', 'class="advice"'):
        check(gone not in face, f"the face no longer shows {gone}")
    check("วิเคราะห์หุ้นนี้ใหม่" in out["watch"], "a watchlist row stored before the checklist still renders")
    check("คำแนะนำ (มูลค่า" not in out["earn"] and "Stage (Weinstein)" not in out["earn"], "a holding's Action and Stage moved")
    check("คำแนะนำ (มูลค่า" in out["earnW"] and "Stage (Weinstein)" in out["earnW"], "a watched name keeps them")
    check("สุขภาพการเงิน" in out["deep"] and 'class="earn3"' in out["earn"], "the quality labels and the dots moved to their tabs")
    check("ยังสรุปไม่ได้" in out["track"] and "ชนะ 1/2" in out["track"] and "Stage 4" in out["track"], "the record renders")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_card_checklist PASSED")
