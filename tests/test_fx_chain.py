"""FX chain criteria C1-C6 (2026-12-14): every non-USD reporter (NVO DKK, ASML EUR, TSM
TWD) is checked on each refresh. Two real shapes run end to end (a filer SEC reports in
its own currency; a 20-F in USD with a fallback and consensus in local currency), then
each rule is broken on purpose to prove it fires."""
import datetime as _dt
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from domain.facts import FinancialFacts
from pipeline import dataquality as dq, fundamentals as fu
from sources import consensus_import as ci
from tests import test_tsm_twd_consensus as tsm

TODAY = _dt.date(2026, 12, 14)


def _codes(ff):
    return {c for c, _, _ in dq._fx_chain(ff)}


def _run_consensus(ff, doc):
    src = ci.FileImportSource(None, TODAY, loader=lambda: doc)
    keep = fu._import_source
    fu._import_source = lambda: src
    try:
        res = fu._resolve_consensus(ff, ff.ticker, "", None)
        if res.record and res.record.source.startswith("import:"):
            fu._import_path(ff, res.record)
    finally:
        fu._import_source = keep
    return res


def _nvo():
    """SEC reports DKK; normalize converted it at 0.155 (provenance fx)."""
    ff = FinancialFacts("NVO")
    ff.currency, ff.fiscal_year, ff.price = "USD", "2025-12-31", 49.0
    ff.provenance["fx"] = "DKK->USD 0.155"
    ff.revenue_annuals = [310e9 * 0.155]
    ff.revenue_annuals_dated = [["2025-12-31", 310e9 * 0.155]]
    doc = {"schema": "consensus-import/1", "records": [{
        "ticker": "NVO", "as_of": "2026-12-12", "source": "bigdata.com(fmp)", "currency": "DKK",
        "unit": "billions", "years": [{"fy_end": "2026-12-31", "revenue": {"mean": 325.0, "n": 30},
                                       "eps": {"mean": 23.0}},
                                      {"fy_end": "2027-12-31", "revenue": {"mean": 345.0, "n": 28},
                                       "eps": {"mean": 25.0}}]}]}
    return ff, doc


def test_nvo_shape_passes_every_rule():
    ff, doc = _nvo()
    res = _run_consensus(ff, doc)
    assert res.record and res.record.currency == "DKK", ff.flags
    assert abs(ff.rev_growth_path[0][0] - (325 / 310 - 1)) < 1e-3
    assert _codes(ff) == set(), list(dq._fx_chain(ff))


def test_tsm_shape_passes_every_rule():
    ff, _ = tsm._refresh()
    assert _codes(ff) == set(), list(dq._fx_chain(ff))
    assert ff.provenance.get("fx_sec_implied", "").startswith("TWD->USD")      # C6 measured


def test_usd_filer_is_not_checked():
    ff = FinancialFacts("MSFT")
    ff.currency, ff.fiscal_year = "USD", "2026-06-30"
    assert _codes(ff) == set()


# ---- each rule, broken on purpose ----------------------------------------------------
def test_c1_unreadable_rate():
    ff, _ = tsm._refresh()
    ff.provenance["fx_fallback"] = "TWD->USD ?"
    assert "fx_rate_unusable" in _codes(ff)


def test_c2_refused_for_currency_while_a_rate_exists():
    ff, _ = tsm._refresh()
    ff.consensus_sources = {"currency": None, "refusals": [
        {"source": "import:bigdata.com(fmp)", "reason": "currency TWD is not the filer's USD"}]}
    assert "fx_consensus_refused" in _codes(ff)


def test_c3_last_fiscal_year_left_behind():
    ff = tsm._sec_ff()                              # SEC to FY2024 ...
    ff.provenance["fx_fallback"] = "TWD->USD 0.0302"
    ff.fiscal_year = "2026-09-30"                   # ... under a TTM base to 2026-09
    assert "fx_annual_year_lags" in _codes(ff)


def test_c4_growth_mixing_currencies():
    ff, _ = tsm._refresh()
    ff.rev_growth_path = [[5605.885e9 / (3809.05e9 * 0.0302) - 1, 40]]   # TWD over USD
    assert "fx_path_mixed" in _codes(ff)


def test_c5_eps_left_in_local_currency_or_wrong_scale():
    ff, doc = _nvo()
    _run_consensus(ff, doc)
    cs = ff.consensus_sources
    cs["per_share_currency"] = "DKK"
    assert "fx_eps_unconverted" in _codes(ff)
    cs["per_share_currency"] = "USD"
    cs["years"][0]["eps"] = 0.01                    # P/E 4,900x: a unit or ADR-ratio error
    assert "fx_eps_scale" in _codes(ff)


def test_c6_sec_rate_differs_from_fallback_rate():
    ff, _ = tsm._refresh()
    ff.provenance["fx_sec_implied"] = "TWD->USD 0.0340"
    assert "fx_rate_gap" in _codes(ff)


def test_findings_reach_the_card_flags():
    ff, _ = tsm._refresh()
    ff.provenance["fx_sec_implied"] = "TWD->USD 0.0340"
    dq.apply(ff)
    assert any(f.startswith("DATA[warn]") and "แหล่งสำรอง" in f for f in ff.flags)


def test_c7_growth_disagrees_with_the_records_own_last_year():
    ff, _ = tsm._refresh()
    ff.rev_growth_path = [[1.0, 22]]                # the live bug: TWD estimates / USD anchor
    ff.provenance["rev_growth_path"] = "fmp/estimates"
    ff.consensus_sources = {"chosen": "fmp", "currency": "TWD", "years": [
        {"fy_end": "2025-12-31", "revenue": 3807e9}, {"fy_end": "2026-12-31", "revenue": 5473e9}]}
    assert "fx_path_vs_record" in _codes(ff)
    ff.rev_growth_path = [[5473 / 3809.05 - 1, 22]]
    assert "fx_path_vs_record" not in _codes(ff)


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fx_chain PASSED")
