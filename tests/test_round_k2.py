"""test_round_k2: one margin view per firm (E119-E124). Fixtures tests/fixtures/round_k2 are
finished facts of AXON, ABBV (holdings, store 2026-11-29), GILD $156.20, KTOS $35.96, VTRS
$17.83 (web closes), COST and AVAV (watchlist; test prices, not quotes), with the TTM EBIT
before the one-time add-back so each test runs domain/one_time itself."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import one_time                                # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from domain.engine.deep_v82 import DeepV82Engine          # noqa: E402
from domain.facts import FinancialFacts                   # noqa: E402
from tests._harness import check, run_suite                # noqa: E402

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "round_k2")
FIELDS = set(FinancialFacts.__dataclass_fields__)


def _facts(t, **over):
    d = json.load(open(os.path.join(FIX, t + ".json")))
    d.update(over)
    ff = FinancialFacts(**{k: v for k, v in d.items() if k in FIELDS})
    ff.flags = []
    one_time.normalize_operating_income(ff)
    return ff


def _value(t, **over):
    return DeepV82Engine().evaluate(_facts(t, **over), rf=0.045)


def _margin(t, m):
    """The fixture with its TTM EBIT set to margin m of revenue (before any add-back)."""
    return {"operating_income": m * json.load(open(os.path.join(FIX, t + ".json")))["revenue"]}


def test_E119_axon_cost_of_debt_reads_the_dcf_margin():
    v = _value("AXON")
    km = v.key_metrics
    ttm = _facts("AXON")
    cov_ttm = ttm.operating_income / ttm.interest_expense
    check(cov_ttm < 1, "AXON TTM coverage is under 1x (the trough the DCF does not value)", f"{cov_ttm:.2f}")
    target = v.dcf["inputs"]["margin_target"]
    cov = km.get("kd_coverage_x") or 0.0
    check(cov > 3 * cov_ttm,
          "coverage read at the DCF's target margin, not the TTM", f"{cov} vs {cov_ttm:.2f}")
    want = target * ttm.revenue / ttm.interest_expense
    check(abs(cov / want - 1) < 0.05, "coverage = target margin x revenue / interest",
          f"{cov} vs {want:.2f} (target {target:.4f} incl. lease)")
    check(km["kd_pct"] < 6.0, "Kd near the best synthetic spreads, not 20.5%", str(km["kd_pct"]))


def test_E119_terminal_roic_and_economics_read_the_same_margin():
    v = _value("GILD")
    km = v.key_metrics
    check(km["kd_pct"] < 6.0, "GILD: Kd on its normal margin, not the IPR&D quarter", str(km["kd_pct"]))
    check(km["terminal_roic_pct"] > km["terminal_wacc_pct"] + 1.0,
          "GILD keeps a terminal spread (own 5y ROIC ~15%), not ROIC = WACC", f"{km['terminal_roic_pct']} vs {km['terminal_wacc_pct']}")


def test_E119_abbv_ttm_dip_keeps_the_rating():
    live = _value("ABBV")
    for m in (0.02, 0.0, -0.01):
        v = _value("ABBV", **_margin("ABBV", m))
        check(v.recommendation == live.recommendation, f"ABBV TTM forced to {m:+.0%}: rating unchanged",
              f"{live.recommendation} -> {v.recommendation} (FV {live.anchor_value} -> {v.anchor_value})")
        check(v.anchor_value > 0.75 * live.anchor_value, f"ABBV TTM {m:+.0%}: FV does not halve",
              f"{live.anchor_value} -> {v.anchor_value}")
        check(abs(v.key_metrics["wacc_pct"] - live.key_metrics["wacc_pct"]) < 0.15,
              f"ABBV TTM {m:+.0%}: WACC unchanged", f"{live.key_metrics['wacc_pct']} -> {v.key_metrics['wacc_pct']}")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k2 PASSED")
