"""test_fv_track: the fair-value history (D16, audit 2026-12-12 P-01).

Each test names the defect it would catch: an FV that jumps with no input change must be
flagged (the silent error the history exists for), a jump that an input explains must not,
same-day refreshes must not pile up, and a refresh commit must write the record."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from domain import fv_track as T                        # noqa: E402
from domain.facts import FinancialFacts                 # noqa: E402
from domain.engine.contract import Valuation            # noqa: E402
from pipeline import fundamentals                       # noqa: E402
from tests._harness import check, run_suite             # noqa: E402


def _result(fv=100.0, wacc=0.09, g1=0.10, method="FCFF DCF", margin=0.20):
    return {"anchor_value": fv, "anchor_method": method, "recommendation": "HOLD",
            "key_metrics": {"fv_scored": fv},
            "dcf": {"firm_value": 1.2e11, "equity_value": 1.0e11,
                    "inputs": {"growth_path": [g1, 0.08], "g_stable": 0.04, "margin_now": margin,
                               "margin_target": margin, "sales_to_capital": 1.5, "wacc": wacc,
                               "wacc_stable": 0.085, "roic_stable": 0.12, "tax_now": 0.18}}}


def _e(day, **kw):
    price = kw.pop("price", 80.0)
    return T.entry(_result(**kw), price, day, shares=1e9, revenue=5e10)


def test_unexplained_jump_is_flagged():
    m = T.explain(_e("2026-12-01"), _e("2026-12-02", fv=125.0))
    check(m["unexplained"] and m["fv_change_pct"] == 25.0 and not m["drivers"],
          "FV +25% with every input unchanged is unexplained", str(m))


def test_jump_explained_by_an_input_is_not_flagged():
    m = T.explain(_e("2026-12-01"), _e("2026-12-02", fv=125.0, wacc=0.08))
    check(not m["unexplained"] and any("WACC" in d for d in m["drivers"]),
          "a WACC move of 1 point explains the FV move", str(m))
    m2 = T.explain(_e("2026-12-01"), _e("2026-12-02", fv=60.0, method="Fundamental PEG"))
    check(not m2["unexplained"] and m2["method_changed"], "a method switch is named, not flagged", str(m2))


def test_small_moves_are_not_flagged():
    m = T.explain(_e("2026-12-01"), _e("2026-12-02", fv=105.0))
    check(not m["unexplained"], "FV +5% under the 10% line is not flagged", str(m))


def test_same_day_replaces_and_length_is_capped():
    h = T.record([], _e("2026-12-01"))
    h = T.record(h, _e("2026-12-01", fv=101.0))
    check(len(h) == 1 and h[0]["fv"] == 101.0, "a second refresh the same day replaces the first", str(h))
    for i in range(10):
        h = T.record(h, _e(f"2026-11-{10 + i:02d}"), max_entries=5)
    check(len(h) == 5 and h[-1]["date"] == "2026-12-01", "oldest entries dropped, sorted by date",
          str([x["date"] for x in h]))


def test_summary_reads_the_gap_over_90_days():
    h = []
    h = T.record(h, _e("2026-08-01", fv=100.0, price=60.0))      # MoS 40%
    h = T.record(h, _e("2026-11-20", fv=100.0, price=85.0))
    h = T.record(h, _e("2026-12-10", fv=100.0, price=90.0))      # MoS 10%
    s = T.summary(h, "2026-12-10")
    check(s["d90"]["date"] == "2026-08-01" and s["d90"]["gap_closed"] is True
          and s["d90"]["price_change_pct"] == 50.0 and s["mos_pct"] == 10.0,
          "price moved toward FV: gap closed, price +50%, MoS 10% now", str(s["d90"]))
    check(s["d30"]["date"] == "2026-08-01" and s["unexplained"] is None,
          "30 days back reads the last entry on or before 2026-11-10, and no jump", str(s))


def test_young_company_inputs_are_read():
    v = {"anchor_value": 28.0, "anchor_method": "Young-Company DCF",
         "young_dcf": {"p_survival": 0.78, "inputs": {"g_high_pct": 27.7, "current_margin_pct": -8.1,
                                                      "target_margin_pct": 14.7, "sales_to_capital": 2.38,
                                                      "wacc_pct": 9.41, "roic_stable_pct": 15.0}}}
    e = T.entry(v, 20.0, "2026-12-01")
    check(e["inputs"]["growth_y1"] == 27.7 and e["inputs"]["p_survival"] == 78.0,
          "a young company's growth and survival odds are recorded", str(e))


def test_empty_result_is_not_recorded_but_fv_less_row_is():
    check(T.entry({}, 50.0, "2026-12-01") is None, "a result with nothing in it is not recorded")
    e = T.entry({"anchor_value": None, "key_metrics": {"wacc_pct": 9.0}}, 50.0, "2026-12-01")
    check(e is not None and e["fv"] is None and e["inputs"]["wacc"] == 9.0,
          "a row without FV keeps its inputs, so 'FV หาย' can be explained later", str(e))


def test_commit_writes_the_history():
    s = {"facts": {}, "results": {}, "updated": {}, "holdings": {"NVDA": {"shares": 1}},
         "fmp_usage": {}}
    ff = FinancialFacts("NVDA", company="NVIDIA")
    ff.revenue_quarters, ff.price, ff.shares_diluted, ff.revenue = {}, 180.0, 2.4e10, 1.9e11
    val = Valuation(version="8.2", anchor_value=200.0, anchor_method="FCFF DCF")
    fundamentals.commit_fundamentals(s, {"NVDA": (ff, val)})
    h = s.get("fv_history", {}).get("NVDA") or []
    check(len(h) == 1 and h[0]["fv"] == 200.0 and h[0]["price"] == 180.0,
          "a refresh commit appends one FV entry with its price", str(h))
    view = T.book_summary(s["fv_history"], s["holdings"])
    check(view["rows"][0]["ticker"] == "NVDA" and view["rows"][0]["mos_pct"] == 10.0,
          "the Performance view lists the holding", str(view))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fv_track PASSED")
