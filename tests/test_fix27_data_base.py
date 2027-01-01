"""fix27: the data base of the card round (work order 2026-12-31, round 1).

Each test names the defect it would catch."""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                           # noqa: E402
import store                                            # noqa: E402
from domain import checklist, fv_track, signal_log      # noqa: E402
from domain.engine import get_engine                    # noqa: E402
from domain.facts import FinancialFacts                 # noqa: E402
from pipeline import daily, fv_split                    # noqa: E402
from sources import damodaran, sec_edgar                # noqa: E402
from sources.industries import industry_for            # noqa: E402
from tests._harness import check, run_suite             # noqa: E402

DETAIL = {"semiconductor": {"debt_ratio": 0.03, "kd_spread": 0.01}}


class _Down:
    @staticmethod
    def get(*_a, **_k):
        raise OSError("site down")


def _wacc_detail(age_days=None):
    with tempfile.TemporaryDirectory() as d:
        if age_days is not None:
            path = os.path.join(d, damodaran.WACC_DETAIL_CACHE_FILE)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"table": DETAIL}, fh)
            then = os.path.getmtime(path) - age_days * 86400
            os.utime(path, (then, then))
        return damodaran.fetch_wacc_detail_table(cache_dir=d, requests_mod=_Down)


def test_wacc_detail_cache_reads_back():
    check(_wacc_detail(age_days=0) == DETAIL, "a fresh cache of nested rows is read back")
    check(_wacc_detail(age_days=4000) == DETAIL, "a stale cache is used when the site is down")
    t = _wacc_detail()
    check(t["semiconductor"] == {"debt_ratio": 0.0253, "kd_spread": 0.0111} and len(t) == 96,
          "no cache and no site: the bundled January 2026 page", str(len(t)))


def _companyfacts(**tags):
    def unit(v):
        return {"units": {"USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": v, "fy": 2025,
                                   "fp": "FY", "form": "10-K", "filed": "2026-02-10"}]}}
    return {"facts": {"us-gaap": {k: unit(v) for k, v in dict(Revenues=50_000, **tags).items()}}}


def _da(**tags):
    return sec_edgar.extract(_companyfacts(**tags)).get("dep_amort")


def test_depreciation_and_amortization_is_complete():
    check(_da(Depreciation=762, AmortizationOfIntangibleAssets=7377) == 8139,
          "ABBV's two legs are added when it files no total")
    check(_da(Depreciation=94, AmortizationOfIntangibleAssets=628,
              DepreciationAmortizationAndAccretionNet=1546) == 1546, "ELV's own total is used")
    check(_da(Depreciation=1314, AmortizationOfIntangibleAssets=488,
              DepreciationDepletionAndAmortization=1997) == 1997, "a filed total beats its legs")
    check(_da(Depreciation=1600, DepreciationDepletionAndAmortization=457) == 1600,
          "a total below depreciation alone is not a total")
    check(_da(AmortizationOfIntangibleAssets=31) is None,
          "intangible amortization alone is not read as the whole")


def test_erp_survives_a_restart():
    keep = (config.CACHE_DIR, config.ERP, config.ERP_AS_OF, getattr(config, "ERP_SOURCE", None))
    try:
        s = {"assumptions": {}}
        with tempfile.TemporaryDirectory() as d:
            config.CACHE_DIR = d
            with open(os.path.join(d, damodaran.ERP_CACHE_FILE), "w") as fh:
                json.dump({"erp": 0.0462, "as_of": "2026-12", "fetched": 1}, fh)
            store.keep_implied_erp(s)
        with tempfile.TemporaryDirectory() as empty:      # the restart: a new, empty disk
            config.CACHE_DIR, config.ERP, config.ERP_AS_OF = empty, 0.042, "2026-10"
            store._apply_assumptions(s)
            check((config.ERP, config.ERP_AS_OF) == (0.0462, "2026-12"), "the stored ERP is used",
                  str(config.ERP))
            store.keep_implied_erp(s)
            check(s["implied_erp"]["erp"] == 0.0462, "an empty disk does not erase it")
            s["implied_erp"] = {"erp": 0.9, "as_of": "2027-01"}
            config.ERP = 0.042
            store._apply_assumptions(s)
            check(config.ERP == 0.042, "an implausible stored ERP is refused")
    finally:
        config.CACHE_DIR, config.ERP, config.ERP_AS_OF, config.ERP_SOURCE = keep


def _facts(revenue=50e9):
    return FinancialFacts("AAA", company="A", sector="Technology", price=100.0, revenue=revenue,
                          operating_income=0.3 * revenue, net_income=0.24 * revenue,
                          income_before_tax=0.3 * revenue, tax_expense=0.06 * revenue, capex=3e9,
                          dep_amort=2e9, cfo=0.27 * revenue, total_assets=80e9, equity=40e9,
                          total_debt=10e9, cash=8e9, shares_diluted=1e9, market_cap=1e11, beta=1.1,
                          growth_lt=0.10, eps_gaap=12.0, forward_eps=13.0)


def _fetched(ff, rf):
    val = get_engine().evaluate(ff, rf=rf)
    return {"AAA": (ff, val)}


def test_split_adds_up_and_names_the_cause():
    keep = (config.ERP, config.BUILD)
    try:
        first = _fetched(_facts(), 0.045)
        fv_split.attach(first, {}, {}, 0.045)
        ff, val = first["AAA"]
        check(val.anchor_value and val.fv_basis["split"] is None, "nothing to compare on the first run")
        facts, result = {"AAA": ff.to_dict()}, {"AAA": val.to_dict()}

        def again(new, rf):
            got = _fetched(new, rf)
            fv_split.attach(got, facts, result, rf)
            v = got["AAA"][1]
            sp = v.fv_basis["split"]
            check(abs(sp["from_fv"] + sp["model"] + sp["market"] + sp["company"] - v.anchor_value) < 0.03,
                  "the parts add up to the new FV", str(sp))
            return sp

        config.ERP = keep[0] + 0.01
        sp = again(_facts(), 0.045)
        check(sp["market"] < 0 and sp["model"] == 0 and abs(sp["company"]) < 0.02,
              "a higher ERP is a market move", str(sp))
        config.ERP = keep[0]
        sp = again(_facts(revenue=60e9), 0.045)
        check(sp["company"] > 0 and sp["market"] == 0, "more revenue is a company move", str(sp))
        config.BUILD = "next"
        result["AAA"]["anchor_value"] *= 0.8
        sp = again(_facts(), 0.045)
        check(sp["model"] > 0 and abs(sp["company"]) < 0.02, "a new build on the same facts is a model move",
              str(sp))
    finally:
        config.ERP, config.BUILD = keep


def test_split_of_two_refreshes_in_a_day():
    def e(day, split):
        return {"date": day, "fv": 1.0, "split": split}
    a = {"from_fv": 100.0, "model": 5.0, "market": -1.0, "company": 0.0}
    b = {"from_fv": 104.0, "model": 0.0, "market": 0.0, "company": 3.0}
    h = fv_track.record([e("2026-12-30", None), e("2026-12-31", a)], e("2026-12-31", b))
    check(h[-1]["split"] == {"from_fv": 100.0, "model": 5.0, "market": -1.0, "company": 3.0},
          "the day's split runs from the FV before the day", str(h[-1]))
    h = fv_track.record([e("2026-12-31", None)], e("2026-12-31", b))
    check(h[-1]["split"] is None, "a part-day split is not shown as the whole day's")


def _result(moat="wide", rating="HOLD", **kw):
    return dict({"recommendation": rating, "key_metrics": {"labels": {"moat": {"value": moat}}}}, **kw)


def test_checklist_levels_and_gate():
    good = {"cfo": 30.0, "capex": 5.0, "sbc": 5.0, "revenue": 100.0, "net_income": 20.0, "total_assets": 200.0}
    level = lambda f, r: checklist.business(f, r)["level"]                          # noqa: E731
    check(level(good, _result()) == "strong", "three passes")
    check(level(dict(good, net_income=29.0), _result("narrow")) == "middle", "one pass")
    check(level(dict(good, net_income=29.0, sbc=20.0), _result("none")) == "weak", "SBC is a cost: no pass")
    check(level(dict(good, capex=None), _result()) == "strong", "two passes decide, whatever is missing")
    check(level(dict(good, capex=None), _result("narrow")) is None, "one pass and one unknown is undecided")
    check(level(good, _result(company_type="financial")) is None, "a financial firm was not tested")
    check([checklist.price_gate(_result(rating=r)) for r in ("SELL / AVOID", "NOT RATED", None, "HOLD", "BUY")]
          == ["expensive", "unrated", "unrated", "ok", "ok"], "price gate")


def _row(day, **kw):
    return dict({k: None for k in signal_log.SIGNALS}, d=day, px=1.0, rating="HOLD", **kw)


def test_signal_log_keeps_changes_and_month_starts():
    h = []
    for r in (_row("2026-12-28"), _row("2026-12-29"), _row("2026-12-30", action="BUY"), _row("2027-01-04", action="BUY")):
        h = signal_log.record(h, r)
    check([(r["d"], r["seen"]) for r in h] == [("2026-12-28", "2026-12-29"), ("2026-12-30", "2026-12-30"),
                                               ("2027-01-04", "2027-01-04")], "rows", str(h))
    check(signal_log.record(h, _row("2027-01-04", action="BUY")) == h, "the same close twice changes nothing")
    check(signal_log.record(h, _row("2026-12-30")) == h, "an older close is ignored")
    check(signal_log.state_on(h, "2026-12-29")["action"] is None and signal_log.state_on(h, "2026-12-01") is None,
          "the row in force on a day")


def test_daily_commit_writes_the_log():
    ff = _facts()
    s = {"holdings": {"AAA": {"shares": 1, "avg_cost": 50}}, "facts": {"AAA": ff.to_dict()},
         "results": {"AAA": get_engine().evaluate(ff, rf=0.045).to_dict()}, "momentum": {}, "updated": {}}
    v2 = {"mom_label": "Weak", "price_date": "2026-12-30", "mom_score": 1, "mom_n": 4, "stage": {"stage": 4}}
    daily.commit_daily(s, {"AAA": {"price": 101.0, "v2": v2}, daily.MARKET_KEY: {"spy_close": 700.0, "as_of": "2026-12-30"}})
    row = s["signal_log"]["AAA"][-1]
    check((row["d"], row["px"], row["spy"], row["mom"], row["stage"], row["build"])
          == ("2026-12-30", 101.0, 700.0, "Weak", 4, config.BUILD) and row["rating"] and row["action"],
          "a daily run records each holding's signals", str(row))
    json.dumps(s["signal_log"], allow_nan=False)


def test_google_and_meta_sit_in_damodarans_own_group():
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "universe", "universe_2026-10-24.json")) as fh:
        listed = json.load(fh)["rows"]
    for t in ("GOOGL", "META"):
        check(industry_for(t, "Internet Content & Information", "Communication Services")
              == (listed[t][0], "override"), f"{t}: the app's group is the one in Damodaran's company list")
    check(industry_for("GOOG", "", "")[0] == industry_for("GOOGL", "", "")[0], "both share classes, one group")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fix27_data_base PASSED")
