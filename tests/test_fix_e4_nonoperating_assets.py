"""E4 (review B11, remaining parts).

(a) Cross holdings (long-term / equity-method investments) are added to equity value and
    taken out of enterprise value, as Damodaran's bridge does. Read from SEC XBRL as a
    share of total assets on the same balance sheet (currency-free), with a data-quality
    note when the filer has no such line.
(b) A firm below $5B of market cap gets its synthetic rating from Damodaran's
    small/risky-firm coverage table, not the large-firm one."""
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from domain.engine import deep_v82 as E           # noqa: E402
from domain.engine import fcff_dcf                # noqa: E402
from domain.engine import young_dcf as Y          # noqa: E402
from domain.facts import FinancialFacts           # noqa: E402
from sources import sec_edgar                     # noqa: E402
from tests._harness import check                  # noqa: E402
from tests.test_young_dcf import PREPROFIT        # noqa: E402

FIELD = "nonop_investments_to_assets"


def _load(t, n):
    p = os.path.join(config.FIXTURE_DIR, t, n + ".json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None


def _facts(t):
    from pipeline import normalize, validate
    with contextlib.redirect_stdout(io.StringIO()):
        ff = normalize.build(t, _load(t, "sec_companyfacts"), None, _load(t, "yahoo_quotesummary"))
        validate.validate(ff)
    return ff


def test_sec_reads_cross_holdings_as_a_share_of_assets():
    msft = sec_edgar.extract(_load("MSFT", "sec_companyfacts"))
    want = 33_683e6 / 694_228e6      # LongTermInvestments / Assets, 10-Q 2026-03-31
    got = msft.get(FIELD)
    check(got is not None and abs(got - want) < 1e-5, "MSFT long-term investments / assets",
          f"{got} vs {want:.6f}")
    avgo = sec_edgar.extract(_load("AVGO", "sec_companyfacts"))
    check(FIELD in avgo and avgo[FIELD] is None, "AVGO files no such line: None, not 0",
          str(avgo.get(FIELD, "<missing key>")))


def test_fcff_bridge_adds_nonoperating_assets():
    kw = dict(revenue=1000.0, margin_now=0.2, margin_target=0.2, g_high=0.05, g_stable=0.03,
              sales_to_capital=2.0, tax_now=0.21, tax_marginal=0.25, wacc=0.09,
              wacc_stable=0.085, roic_stable=0.12, cash=50.0, debt=100.0, shares=10.0)
    base = fcff_dcf.value(**kw)
    try:
        more = fcff_dcf.value(nonoperating_assets=40.0, **kw)
    except TypeError as e:
        check(False, "fcff_dcf.value takes nonoperating_assets", str(e))
        return
    check(abs(more["equity_value"] - base["equity_value"] - 40.0) <= 1.0,
          "equity value rises by the investments", f"{base['equity_value']} -> {more['equity_value']}")
    check(more["firm_value"] == base["firm_value"], "operating firm value unchanged")


def test_engine_values_msft_cross_holdings():
    ff = _facts("MSFT")
    nonop = (getattr(ff, FIELD, None) or 0) * ff.total_assets
    v = E.DeepV82Engine().evaluate(ff, rf=0.045)
    bare = _facts("MSFT")
    if hasattr(bare, FIELD):
        setattr(bare, FIELD, None)
        bare.provenance[FIELD] = "sec: no investment line filed"   # read, none filed (C10)
    w = E.DeepV82Engine().evaluate(bare, rf=0.045)
    shares = v.dcf["equity_value"] / (v.dcf["per_share"] or 1)
    check(nonop > 30e9, "MSFT carries ~$33.7B of cross holdings", str(nonop))
    # round 2 (C11): the holdings also leave invested capital, which lifts the operating
    # value a little more than the bridge alone
    check((v.fv_dcf - w.fv_dcf) >= nonop / shares - 0.02,
          "the DCF value per share moves by at least investments / shares",
          f"{w.fv_dcf} -> {v.fv_dcf}, want >= +{nonop / shares:.2f}")
    check(any("non-operating investments $33.68B" in n for n in v.flags),
          "the card names the amount added", str([n for n in v.flags if "non-op" in n]))
    check(any("SEC data has no investment line the app reads" in n for n in w.flags),
          "no line in SEC data: the card says the bridge added none",
          str([n for n in w.flags if "non-op" in n]))


def test_enterprise_value_and_reverse_dcf_exclude_them():
    kw = dict(price=100.0, shares=1e9, revenue=50e9, rev_1y=45e9, total_debt=10e9, cash=5e9,
              wacc_val=0.09, g=0.03, tax=0.21, margin=0.25, roic_term=0.2)
    base = E.reverse_dcf(**kw)
    try:
        less = E.reverse_dcf(nonoperating_assets=20e9, **kw)
    except TypeError as e:
        check(False, "reverse_dcf takes nonoperating_assets", str(e))
        return
    check(less["implied_cagr_pct"] < base["implied_cagr_pct"],
          "cross holdings lower the growth the price implies for the operations",
          f"{base['implied_cagr_pct']} -> {less['implied_cagr_pct']}")


def test_young_distress_floor_counts_them():
    f = FinancialFacts("YOUNGCO", **PREPROFIT)
    kw = dict(g_stable=0.04, wacc=0.11, roic_term=0.15, invested_capital=1.0e9, debt_eff=0.15e9,
              tax=0.21, target_margin=0.20, target_margin_label="test", annual_dilution=0.0,
              fcff=-0.4e9, growth_fallback=0.38)
    base = Y.evaluate(f, **kw)
    try:
        more = Y.evaluate(f, nonoperating_assets=0.24e9, **kw)
    except TypeError as e:
        check(False, "young_dcf.evaluate takes nonoperating_assets", str(e))
        return
    check(abs(more["distress_per_share"] - base["distress_per_share"] - 1.0) < 0.011,
          "liquidation floor rises by investments / shares ($0.24B / 0.24B = $1)",
          f"{base['distress_per_share']} -> {more['distress_per_share']}")
    check(abs(more["going_concern_per_share"] - base["going_concern_per_share"] - 1.0) < 0.011,
          "going-concern equity rises by the same $1")


def test_small_firm_rating_table():
    sr = getattr(E, "synthetic_rating", None)
    if sr is None:
        check(False, "deep_v82 has a market-cap aware synthetic_rating()")
        return
    check(sr(5.0, 20e9)[:2] == ("A", 0.0078), "large firm, coverage 5.0 -> A 0.78%", str(sr(5.0, 20e9)))
    check(sr(5.0, 2e9)[:2] == ("A-", 0.0089), "small firm, coverage 5.0 -> A- 0.89%", str(sr(5.0, 2e9)))
    check(sr(10.0, 2e9)[:2] == ("AA", 0.0055) and sr(13.0, 2e9)[0] == "AAA",
          "small firm needs 12.5x for AAA", str((sr(10.0, 2e9), sr(13.0, 2e9))))
    check(sr(0.45, 2e9)[0] == "D" and sr(0.45, 20e9)[0] == "C",
          "coverage 0.45x: D for a small firm (< 0.5), C for a large one (0.2-0.65)",
          str((sr(0.45, 2e9), sr(0.45, 20e9))))
    check(sr(5.0, None)[2] == "large-firm", "unknown market cap: large-firm table")
    big = E.wacc_true(0.045, 1.2, 20e9, 2e9, 0, 0.21, 0.2e9, 1.0e9)
    small = E.wacc_true(0.045, 1.2, 2e9, 2e9, 0, 0.21, 0.2e9, 1.0e9)
    check(small[2] > big[2], "the same coverage costs a $2B firm more debt", f"{big[2]} vs {small[2]}")
    check("small-firm" in small[3], "the Kd note names the table", small[3])


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "E4 NON-OPERATING ASSETS + SMALL-FIRM SPREADS OK")
