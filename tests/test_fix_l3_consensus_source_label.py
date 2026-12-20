"""
test_fix_l3_consensus_source_label — review finding A9 (fix L3).

The growth label "consensus revenue path (<source>, ...)" names the feed the growth
fields came from, never a fixed "fmp":
  1 each feed the pipeline sets the fields from: fmp, yahoo, alphavantage, the import
    file (bigdata.com), the last good path
  2 end to end: a consensus import file read by consensus_import, applied by
    fundamentals._import_path, labels the growth with the import's own tag
"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.facts import FinancialFacts
from pipeline import finish
from tests._harness import check, run_suite


def _ff(sources, y1=0.12, near=0.08, n=20):
    """Facts whose growth fields were set from `sources` (y1's, near's)."""
    f = FinancialFacts("T")
    f.set("growth_lt", 0.30, finish.HISTORICAL_GROWTH)
    f.set("fwd_growth_y1", y1, sources[0])
    f.set("n_analysts", n, sources[0])
    f.set("fwd_growth_near", near, sources[1])
    f.set("n_analysts_y2", n, sources[1])
    return f


def test_label_names_the_feed():
    print("1 the label names the feed the growth fields came from")
    cases = (("fmp/estimates", "fmp/estimates", "(fmp, "),
             ("yahoo/estimates", "yahoo/estimates", "(yahoo, "),
             ("alphavantage/estimates", "alphavantage/estimates", "(alphavantage, "),
             ("import:bigdata.com (2026-12-05)", "import:bigdata.com (2026-12-05)", "(import:bigdata.com (2026-12-05), "),
             ("last-good yahoo (2026-11-15)", "last-good yahoo (2026-11-15)", "(last-good yahoo (2026-11-15), "),
             ("import:bigdata.com (2026-12-05)", "fmp/estimates", "(import:bigdata.com (2026-12-05) + fmp, "))
    for y1_src, near_src, want in cases:
        f = _ff((y1_src, near_src))
        finish.resolve_growth(f)
        label = f.provenance["growth_lt"]
        check(abs(f.growth_lt - 0.10) < 1e-9 and label.startswith("consensus revenue path " + want)
              and label.endswith("+12.0% / +8.0%, 20 analysts)"),
              f"{y1_src} / {near_src} -> {want.strip()}", label)
    f = _ff(("yahoo/estimates", "fmp/estimates"), n=2)
    f.set("n_analysts", 20, "yahoo/estimates")             # only year 1 has a consensus
    finish.resolve_growth(f)
    check(f.provenance["growth_lt"].startswith("consensus revenue path (yahoo, +12.0%,"),
          "only the fields used are named", f.provenance["growth_lt"])


def test_import_file_end_to_end():
    print("2 a bigdata.com import file labels the growth with its own tag")
    from pipeline import fundamentals as fu
    from sources import consensus_import as ci
    doc = {"schema": ci.SCHEMA, "generated_at": "2026-12-05T03:00:00Z",
           "records": [{"ticker": "T", "as_of": "2026-12-05", "source": "bigdata.com", "currency": "USD",
                        "unit": "billions",
                        "years": [{"fy_end": "2026-12-31", "revenue": {"mean": 110.0, "n": 25}},
                                  {"fy_end": "2027-12-31", "revenue": {"mean": 121.0, "n": 22}}]}]}
    good, bad = ci.parse_file(doc, dt.date(2026, 12, 6))
    check(not bad and "T" in good, "the import record parses", str(bad))
    f = FinancialFacts("T")
    f.fiscal_year, f.currency = "2025-12-31", "USD"
    f.revenue_annuals = [100e9, 90e9]
    f.revenue_annuals_dated = [["2025-12-31", 100e9], ["2024-12-31", 90e9]]
    f.set("growth_lt", 0.30, finish.HISTORICAL_GROWTH)
    fu._import_path(f, good["T"])
    finish.resolve_growth(f)
    label = f.provenance["growth_lt"]
    check(label.startswith("consensus revenue path (import:bigdata.com (2026-12-05), +10.0% / +10.0%, 25 / 22 analysts)")
          and "fmp" not in label, "growth label names the import, not fmp", label)


if __name__ == "__main__":
    run_suite(globals(), "ALL L3 CONSENSUS SOURCE LABEL TESTS PASSED")
