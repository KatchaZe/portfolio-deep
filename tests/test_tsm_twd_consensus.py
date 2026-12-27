"""TSM (2026-12-14): the 20-F reads USD at SEC (a convenience translation) while FMP and
the Bigdata import report TWD. After the FY2025 fallback the import was refused ("TWD is
not the filer's USD") and the last 10-K year stayed at SEC's 2024, so TSM had no
consensus at all. The fallback's own fiscal-year revenue and its TWD->USD rate now carry
over, and a record in that currency is checked and anchored at that rate."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from domain.facts import FinancialFacts
from pipeline import dataquality, fundamentals as fu
from sources import consensus_import as ci

RATE = 0.0302
import datetime as _dt
TODAY = _dt.date(2026, 12, 14)
DOC = {"schema": "consensus-import/1", "records": [{
    "ticker": "TSM", "as_of": "2026-12-12", "source": "bigdata.com(fmp)", "currency": "TWD",
    "unit": "billions", "years": [
        {"fy_end": "2026-12-31", "revenue": {"mean": 5605.885, "n": 40}, "ebit": {"mean": 3368.625}},
        {"fy_end": "2027-12-31", "revenue": {"mean": 7776.171, "n": 41}, "ebit": {"mean": 4558.573}}]}]}


def _sec_ff():
    """SEC's 20-F view: USD convenience translation, dated series through FY2024."""
    ff = FinancialFacts("TSM")
    ff.currency, ff.fiscal_year, ff.price = "USD", "2024-12-31", 324.26
    ff.revenue, ff.operating_income = 88268e6, 40318.8e6
    ff.revenue_annuals = [88268e6, 70598.8e6]
    ff.revenue_annuals_dated = [["2024-12-31", 88268e6], ["2023-12-31", 70598.8e6]]
    ff.operating_income_annuals_dated = [["2024-12-31", 40318.8e6], ["2023-12-31", 30093.6e6]]
    return ff


def _fmp_alt():
    alt = FinancialFacts("TSM")
    alt.currency, alt.fiscal_year = "TWD", "2025-12-31"
    alt.revenue, alt.operating_income = 3809.05e9, 1908.9e9
    alt.revenue_annuals = [3809.05e9, 2894.3e9]
    return alt


def _refresh():
    ff = _sec_ff()
    applied, notes = dataquality.apply_stale_fallback(ff, _fmp_alt(), "USD", None, lambda c: RATE)
    assert applied, notes
    src = ci.FileImportSource(None, TODAY, loader=lambda: DOC)
    keep = fu._import_source
    fu._import_source = lambda: src
    try:
        res = fu._resolve_consensus(ff, "TSM", "", None)
        if res.record and res.record.source.startswith("import:"):
            fu._import_path(ff, res.record)
    finally:
        fu._import_source = keep
    return ff, res


def test_fallback_year_becomes_the_last_annual_year_with_its_revenue_in_usd():
    ff, _ = _refresh()
    assert ff.last_annual_end == "2025-12-31"
    assert abs(ff.revenue_annuals[0] - 3809.05e9 * RATE) < 1
    assert ["2024-12-31", 88268e6] in [list(x) for x in ff.revenue_annuals_dated]   # SEC history kept


def test_twd_import_is_used_and_anchored_in_twd():
    ff, res = _refresh()
    assert res.record and res.record.source.startswith("import:"), ff.flags
    assert not [f for f in ff.flags if "consensus import not used" in f]
    g1 = ff.rev_growth_path[0][0]
    assert abs(g1 - (5605.885 / 3809.05 - 1)) < 0.002, g1          # +47%, not a TWD/USD ratio


def test_no_rate_for_the_record_currency_still_refuses():
    ff = _sec_ff()                                 # no fallback: no TWD rate anywhere
    src = ci.FileImportSource(None, TODAY, loader=lambda: DOC)
    keep = fu._import_source
    fu._import_source = lambda: src
    try:
        res = fu._resolve_consensus(ff, "TSM", "", None)
    finally:
        fu._import_source = keep
    assert not (res.record and res.record.source.startswith("import:"))


# ---- 2026-12-14 evening: FMP's own estimates in TWD ------------------------------------
FMP_ROWS = [{"date": d, "revenueAvg": r * 1e9, "numAnalystsRevenue": n, "epsAvg": e}
            for d, r, n, e in [("2025-12-31", 3807, 20, 140.0), ("2026-12-31", 5473, 22, 220.0),
                               ("2027-12-31", 7585, 21, 300.0)]]


def test_fmp_estimates_are_anchored_in_fmps_currency():
    from sources import fmp
    ff, _ = _refresh()
    assert fu.fmp_currency(ff) == "TWD"
    anchor = fu._fmp_anchor(ff)
    assert abs(anchor - 3809.05e9) / 3809.05e9 < 1e-6
    path = fmp.parse_estimate_path(FMP_ROWS, ff.last_annual_end, latest_revenue=anchor)
    assert abs(path["rev_growth_path"][0][0] - (5473 / 3809.05 - 1)) < 1e-3   # +43.7%, not +100%


def test_fmp_record_carries_twd_and_is_converted_for_per_share():
    from sources.consensus_source import fmp_record, to_price_currency
    ff, _ = _refresh()
    rec = fmp_record("TSM", FMP_ROWS, TODAY, fu.fmp_currency(ff))
    assert rec.currency == "TWD"
    usd = to_price_currency(rec, fu.rate_to_usd(ff, rec.currency))
    assert abs(usd.years[1].eps.mean - 220.0 * RATE) < 1e-6


# ---- 2026-12-28: FMP restated its TWD forecasts at a new rate, FY2025 left as it was -------
def _with_fmp(scale, today=TODAY):
    """A refresh where FMP answers in TWD, its forecasts multiplied by `scale`."""
    from types import SimpleNamespace
    from pipeline import fmp_cache
    ff, _ = _refresh()
    ff.rev_growth_path, ff.flags = [], []
    ff.provenance.pop("rev_growth_path", None)
    rows = [dict(r, revenueAvg=r["revenueAvg"] * (scale if r["date"] > "2025-12-31" else 1))
            for r in FMP_ROWS]
    src = ci.FileImportSource(None, today, loader=lambda: DOC)
    keep = fu._import_source, fmp_cache.CACHE
    fu._import_source = lambda: src
    fmp_cache.CACHE = SimpleNamespace(
        get=lambda *a, **k: SimpleNamespace(data=rows, hit=True, source="test"))
    try:
        fu._estimate_path(ff, "TSM", "key")
    finally:
        fu._import_source, fmp_cache.CACHE = keep
    return ff


def test_a_restated_fmp_forecast_does_not_move_the_path():
    a, b = _with_fmp(1.0), _with_fmp(1.0377)
    assert a.rev_growth_path == b.rev_growth_path, (a.rev_growth_path, b.rev_growth_path)
    assert abs(a.rev_growth_path[0][0] - (5605.885 / 3809.05 - 1)) < 1e-3
    assert a.provenance["rev_growth_path"].startswith("import:")
    assert a.consensus_sources["cross_check"].startswith("fmp")
    assert not [f for f in a.flags if "ใช้ไฟล์ Bigdata.com ไม่ได้" in f]


def test_a_stale_file_leaves_fmp_and_says_so():
    ff = _with_fmp(1.0377, today=TODAY + _dt.timedelta(days=30))
    assert ff.provenance["rev_growth_path"] == "fmp/estimates"
    hit = [f for f in ff.flags if "ใช้ไฟล์ Bigdata.com ไม่ได้" in f]
    assert len(hit) == 1 and "stale" in hit[0], ff.flags


def test_the_stored_rate_does_not_round_the_anchor():
    """0.030319 kept as 0.0303 moved year 1 by up to 0.24 points between refreshes."""
    ff = _sec_ff()
    dataquality.apply_stale_fallback(ff, _fmp_alt(), "USD", None, lambda c: 0.030346)
    assert abs(fu.revenue_in(ff, "TWD") / 3809.05e9 - 1) < 1e-4


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_tsm_twd_consensus PASSED")
