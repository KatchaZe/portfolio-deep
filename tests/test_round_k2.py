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


def test_E120_recurring_charge_spike_adds_back_only_the_excess():
    f = _facts("GILD")
    ttm, rev = f.acquired_iprd_ttm, f.revenue
    med = one_time._median_share(f.acquired_iprd_annuals_dated, f.revenue_annuals_dated)
    check(0.03 < med < 0.05, "GILD acquired IPR&D median ~3.9% of revenue (FY22-25)", f"{med:.4f}")
    ex = one_time.spike_excess(ttm, rev, med)
    check(abs(ex - (ttm - med * rev)) < 1, "excess = TTM - median x revenue", f"{ex/1e9:.2f}B")
    check(any("above its median" in x for x in f.flags), "the excess is added back and says so", str(f.flags[:3]))
    raw = json.load(open(os.path.join(FIX, "GILD.json")))["operating_income"]
    want = min(raw + f.impairment_ttm + (f.restructuring_ttm or 0) + ex, raw + one_time.MAX_ADDBACK_SHARE * rev)
    check(abs(f.operating_income - want) < 1, "EBIT = reported + impairment + restructuring + IPR&D excess, under the cap",
          f"{f.operating_income/1e9:.3f} vs {want/1e9:.3f}")
    check(f.operating_income / rev > 0.10, "GILD start margin no longer a -0.2% IPR&D quarter",
          f"{f.operating_income / rev:.3f}")
    dated = dict(one_time.annual_addbacks(f))
    check(dated.get("2024-12-31", 0) > 3e9, "FY2024 CymaBay spike: its excess comes out of the margin history too",
          str(dated.get("2024-12-31")))
    check(dated.get("2023-12-31", 0) < 1e9, "FY2023 at the run-rate: no IPR&D add-back", str(dated.get("2023-12-31")))


def test_E120_recurring_normal_charge_is_untouched():
    f = _facts("ABBV")
    check(f.operating_income_gaap is None or abs(f.operating_income - f.operating_income_gaap) < 1
          or not any("IPR&D" in x and "added back" in x for x in f.flags),
          "ABBV IPR&D at 1.3x its median stays an operating cost", str([x for x in f.flags if "IPR" in x]))
    check(any("kept in EBIT: it recurs" in x for x in f.flags), "ABBV keeps the recurring flag", str(f.flags[:3]))
    check(one_time.spike_excess(2.9, 100.0, 0.01) == 0.0 and one_time.spike_excess(3.1, 100.0, 0.01) > 2.0,
          "spike threshold is SPIKE_MULTIPLE x the run-rate", str(one_time.SPIKE_MULTIPLE))
    check(one_time.spike_excess(5.0, 100.0, None) == 0.0, "no median: nothing to call a spike")


def test_E121_router_guards_on_revenue_and_loss_depth():
    from domain import company_type as CT
    hist = [0.365, 0.21, 0.30, 0.37, 0.36]
    ok = lambda oi, rev, h=hist: CT.classify("Drugs (Biotechnology)", oi, rev, h)[0]
    check(ok(-0.08e9, 31e9) is CT.CompanyType.STANDARD, "GILD shape: a dip of a $31B business stays standard")
    check(ok(-15.4e6, 70e3, [16.86, -150.35, 17.94, 0.1, 0.2]) is CT.CompanyType.YOUNG,
          "GCTK shape: $70k revenue -> young whatever its history says")
    check(ok(-0.95 * 37e6, 37e6, [0.05, 0.30, 0.37, 0.4, 0.3]) is CT.CompanyType.YOUNG,
          "SMLR shape: TTM -95% -> young")
    check(CT.STANDARD_MIN_REVENUE == 50e6 and CT.STANDARD_MIN_TTM_MARGIN == -0.30, "named guards")
    edge = CT.STANDARD_MIN_REVENUE
    check(ok(-0.01 * edge, edge) is CT.CompanyType.STANDARD and ok(-0.01 * edge, edge * 0.999) is CT.CompanyType.YOUNG,
          "revenue guard at $50M inclusive")
    check(ok(-0.30 * 1e9, 1e9) is CT.CompanyType.STANDARD and ok(-0.301 * 1e9, 1e9) is CT.CompanyType.YOUNG,
          "margin guard at -30% inclusive")
    check(ok(-0.01e9, 1e9, [-0.02] + hist[1:]) is CT.CompanyType.YOUNG, "round K kept: newest FY a loss -> young")
    check(ok(0.01e9, 30e6) is CT.CompanyType.STANDARD, "a profitable firm is not routed by the TTM-loss guards")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k2 PASSED")
