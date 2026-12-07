"""Round K8 (2026-12-08): E154-E161.

E154 (audit F43): a charge group's TTM is the sum of its quarter series over revenue's TTM window.
E155 (audit F10): without consensus P is read off MoS with 10 pts more per step, capped at 3.5.
E156 (K7b-verify F1): period-end surprise rows are not read as report dates.
E157 (K7b-verify F2): a provider year end within 45 days after the last 10-K end is that year.
E158 (K8 item 9): a non-USD import record must be in the reporting currency; EPS and the
     price target go to USD at the filer's rate, or are dropped.
E159 (K7b-verify F4): quarter labels from each date's own fiscal quarter.
E160 (K7b-verify F3): the local-copy flag only on rows the import filled.
E161 (audit F23): no suite writes data/portfolio.json.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.facts import FinancialFacts                   # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from domain.engine import uncertainty as U                # noqa: E402
from sources import sec_edgar as S                        # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests import test_round_k6 as K6                      # noqa: E402
from tests import test_cyclical_norm as CN                 # noqa: E402
from tests.test_round_k5 import _e                         # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RANK = E._RECO_RANK


# --- E154 (F43): charge TTM = the group's quarters inside revenue's TTM window ---
def _build(charges):
    from pipeline import normalize
    return normalize.build("ZZZ", K6._cf(charges))


def test_E154_prior_fy_charge_is_not_read_as_ttm():
    # the tag's newest figure is FY2025; revenue's TTM ends 2026-09-30, so no quarter of
    # this charge sits in the window (x.ttm handed the FY back: 50)
    imp = [_e("2025-01-01", "2025-03-31", 50, "Q1"), _e("2025-04-01", "2025-06-30", 0, "Q2"),
           _e("2025-07-01", "2025-09-30", 0, "Q3"), _e("2025-01-01", "2025-12-31", 50, "FY", "10-K")]
    ff = _build({"GoodwillImpairmentLoss": imp})
    check(max(ff.revenue_quarters) == "2026-09-30", "revenue TTM ends 2026-09-30", max(ff.revenue_quarters))
    check(ff.impairment_ttm is None, "impairment TTM: no quarter in the window, so none (was the FY's 50)",
          str(ff.impairment_ttm))


def test_E154_window_sum_of_quarters():
    # one charge in the window, one before it; a gapped tag still gets its window sum
    rs = [_e("2025-01-01", "2025-03-31", 20, "Q1"), _e("2026-04-01", "2026-06-30", 30, "Q2")]
    ff = _build({"RestructuringCharges": rs})
    check(ff.restructuring_ttm == 30, "restructuring TTM = the Q2 2026 charge only (30)", str(ff.restructuring_ttm))
    ip = [_e("2025-10-01", "2025-12-31", 7, "Q4"), _e("2026-01-01", "2026-03-31", 5, "Q1"),
          _e("2026-07-01", "2026-09-30", 4, "Q3"), _e("2024-07-01", "2024-09-30", 99, "Q3")]
    ff = _build({"ResearchAndDevelopmentAssetAcquiredOtherThanThroughBusinessCombinationWrittenOff": ip})
    check(ff.acquired_iprd_ttm == 16, "acquired IPR&D TTM = 7 + 5 + 4 (the 2024 charge is outside)",
          f"{ff.acquired_iprd_ttm} {ff.acquired_iprd_quarters}")


def test_E154_pep_fixture():
    d = json.load(open(os.path.join(HERE, "fixtures", "round_k6", "PEP.json")))
    o = {k: d.get(k) for k in ("revenue_quarters", "impairment_quarters", "restructuring_quarters",
                               "acquired_iprd_quarters")}
    S._window_charge_ttm(o)
    check(d["impairment_ttm"] == 1.993e9 and o["impairment_ttm"] is None,
          "PEP: the FY2025 $1.99B impairment is not in the TTM to 2026-09-05", str(o["impairment_ttm"]))
    check(o["restructuring_ttm"] == d["restructuring_ttm"], "PEP restructuring unchanged ($0.78B, all in the window)",
          str(o["restructuring_ttm"]))


def test_E154_no_revenue_quarters_keeps_the_fy():
    o = {"revenue_quarters": {}, "impairment_ttm": 5.0, "impairment_quarters": {}}
    S._window_charge_ttm(o)
    check(o["impairment_ttm"] == 5.0, "a filer with no revenue quarters (20-F) keeps its FY figure", str(o))


# --- E155 (F10): no consensus -> stricter bands, P <= 3.5, still moves with price ---
def test_E155_bands_shift_ten_points():
    hi = {"rating": "High"}
    for mos, plain, strict in ((0.45, 5.0, 4.0), (0.20, 4.0, 3.0), (-0.10, 3.0, 2.0), (-0.50, 2.0, 1.0)):
        a = E._r_price(100.0, 100.0 * (1 - mos), [], uncertainty=hi)
        b = E._r_price(100.0, 100.0 * (1 - mos), [], uncertainty=hi, mos_shift=E.NO_CONSENSUS_MOS_SHIFT)
        check(a == plain and b == strict, f"High, MoS {mos:+.0%}: {plain} with consensus, {strict} without",
              f"{a} {b}")
    check(E.NO_CONSENSUS_MOS_SHIFT == 0.10 and E.NO_CONSENSUS_P_CAP == 3.5, "shift 10 pts, cap 3.5")


def _mu_ladder():
    base = CN._value("MU")
    fv = base.anchor_value
    rows = []
    for m in (0.60, 0.52, 0.40, 0.25, 0.10, 0.0, -0.05, -0.12, -0.30, -0.50, -0.80):
        v = CN._value("MU", price=fv * (1 - m))
        rows.append((m, fv * (1 - m), v))
    return fv, rows


def test_E155_mu_p_follows_price_and_stays_under_the_cap():
    fv, rows = _mu_ladder()
    check(not E.consensus_growth_path(CN._facts("MU")), "MU fixture has no consensus")
    ps = [v.P for _, _, v in rows]
    check(all(p is not None and p <= 3.5 + 1e-9 for p in ps), "P never above 3.5 without consensus", str(ps))
    check(max(ps) == 3.5, "P reaches 3.5 (the cap is 3.5, not 3.0)", str(ps))
    band = [v.P for m, _, v in rows if -0.12 <= m <= 0.52]
    check(len(set(band)) > 1, "P is no longer flat from MoS +52% to -12%", str(band))
    for (_, _, a), (_, _, b) in zip(rows, rows[1:]):           # rows are in rising price
        check(b.P <= a.P + 1e-9 and b.composite <= a.composite + 1e-9
              and RANK[b.recommendation] <= RANK[a.recommendation],
              "P, composite and rating never rise with the price",
              f"{a.P}/{a.composite}/{a.recommendation} -> {b.P}/{b.composite}/{b.recommendation}")
    for m, px, v in rows:
        mos = (v.anchor_value - px) / v.anchor_value
        check(not (v.recommendation == "BUY" and mos < 0), "no BUY with MoS < 0", f"{m} {mos} {v.recommendation}")


def test_E155_badge_flag_and_shown_bands():
    v = CN._value("MU")
    check(any(fl.startswith(E.NO_CONSENSUS_BADGE) for fl in v.flags), "badge ไม่มี consensus รองรับ kept")
    check(any("10 pts more margin of safety" in fl and "3.5" in fl for fl in v.flags), "flag names the rule", str(v.flags))
    want = [round((b + 0.10) * 100, 1) for b in U.bands(v.uncertainty)]
    check(v.uncertainty["bands_pct"] == want and abs(v.uncertainty["add_min_mos"] - (U.bands(v.uncertainty)[1] + 0.10)) < 1e-12,
          "the uncertainty block shows the shifted edges (advice line, band note, add gate)",
          f"{v.uncertainty.get('bands_pct')} vs {want}")


def test_E155_consensus_rows_unchanged():
    # with an analyst path the bands and P are the plain ones
    f = CN._facts("MU", rev_growth_path=[[0.30, 20], [0.20, 20]])
    v = E.DeepV82Engine().evaluate(f, rf=0.045)
    check(E.consensus_growth_path(f) and "no_consensus_shift_pct" not in (v.uncertainty or {}),
          "a consensus row keeps the plain bands", str(v.uncertainty))
    check(not any("10 pts more margin" in fl for fl in v.flags), "no no-consensus flag on a consensus row")



# --- E156 (K7b F1): a period-end row of a quarter SEC has not filed yet stays on it ---
from domain import fiscal_quarter as fq                    # noqa: E402
from pipeline import rows                                  # noqa: E402

LLY_ENDS = ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
AVGO_ENDS = ["2025-11-02", "2026-02-01", "2026-05-03", "2026-08-02"]
ORCL_ENDS = ["2025-11-30", "2026-02-28", "2026-05-31", "2026-08-31"]


def _eps(pairs):
    return [{"quarter": d, "eps_actual": a, "eps_estimate": 1.0, "surprise_pct": 0.0, "grade": "meet"}
            for d, a in pairs]


def _q(out):
    return [(r["quarter"], r["eps_actual"]) for r in out]


def test_E156_lly_q4_row_before_its_10k():
    lly = _eps([("2026-06-30", 8.38), ("2026-09-30", 7.48), ("2026-12-31", 99.0)])
    out = fq.align(lly, LLY_ENDS, report_dated=False)
    check(_q(out) == [("2026-06-30", 8.38), ("2026-09-30", 7.48), ("2026-12-31", 99.0)],
          "LLY: the 2026-12-31 row stays Q4, the real Q3 7.48 is kept", str(_q(out)))
    q = {d: 1.0 for d in LLY_ENDS}
    f = {"price": 1000.0, "flags": [], "provenance": {"earnings_surprises": "finnhub"}, "revenue_quarters": q,
         "operating_income_quarters": q, "eps_quarters": q, "earnings_surprises": lly,
         "revenue_annuals_dated": [["2025-12-31", 65e9]]}
    r = rows.valuation_row("LLY", f, {}, {}, {}, today="2026-12-07", rev_surprises=None,
                           has_new_schema=True, fmp_on=False)
    check(_q(r["earnings_surprises"])[-2:] == [("2026-09-30", 7.48), ("2026-12-31", 99.0)],
          "LLY card (Finnhub primary): Q3 and Q4 both shown", str(_q(r["earnings_surprises"])))
    check(r["quarter_labels"].get("2026-12-31") == "Q4'26" and r["quarter_labels"].get("2026-09-30") == "Q3'26",
          "labels Q3'26 / Q4'26", str(r["quarter_labels"]))


def test_E156_avgo_orcl_mid_december():
    # AVGO: Q4 ends 2026-11-01, released ~2026-12-11, 10-K ~2026-12-18
    for src, d, want in (("yahoo (period end)", "2026-11-01", "2026-11-01"),
                         ("finnhub (calendar quarter end)", "2026-12-31", "2026-11-01")):
        out = fq.align(_eps([("2026-09-30" if src.startswith("finnhub") else "2026-08-02", 1.0), (d, 2.0)]),
                       AVGO_ENDS, report_dated=False)
        check(_q(out) == [("2026-08-02", 1.0), (want, 2.0)], f"AVGO {src}: Q3 kept, Q4 on {want}", str(_q(out)))
    fmp = fq.align(_eps([("2026-09-11", 1.0), ("2026-12-11", 2.0)]), AVGO_ENDS)
    check(_q(fmp) == [("2026-08-02", 1.0), ("2026-11-01", 2.0)], "AVGO FMP report dates -> 08-02, 11-01", str(_q(fmp)))
    again = fq.align(fmp, AVGO_ENDS, report_dated=True)
    check(_q(again) == _q(fmp), "an aligned FMP row is not moved again (it carries 'reported')", str(_q(again)))
    # ORCL: Q2 ends 2026-11-30, released ~2026-12-10
    for src, d in (("yahoo (period end)", "2026-11-30"), ("finnhub (calendar quarter end)", "2026-12-31")):
        out = fq.align(_eps([("2026-09-30", 1.0), (d, 2.0)]), ORCL_ENDS, report_dated=False)
        check(_q(out) == [("2026-08-31", 1.0), ("2026-11-30", 2.0)], f"ORCL {src}: 08-31 then 11-30", str(_q(out)))
    fmp = fq.align(_eps([("2026-09-09", 1.0), ("2026-12-10", 2.0)]), ORCL_ENDS)
    check(_q(fmp) == [("2026-08-31", 1.0), ("2026-11-30", 2.0)], "ORCL FMP report dates -> 08-31, 11-30", str(_q(fmp)))


def test_E156_report_dated_by_provenance():
    check(rows.report_dated_tag("fmp+finnhub✓") and rows.report_dated_tag("fmp (finnhub disagree)")
          and rows.report_dated_tag(None) and not rows.report_dated_tag("finnhub")
          and not rows.report_dated_tag("yahoo+fmp✓") and not rows.report_dated_tag("fmp-est x sec-actual"),
          "only FMP's own rows (and untagged lists) are read as report dates")
    check(fq.align(_eps([("2026-03-10", 1.0)]), ["2025-09-30", "2025-12-31"])[0]["quarter"] == "2025-12-31",
          "an FMP Q4 reported 69 days after the year end still lands on it (K7b F-F)")


# --- E157 (K7b F2): a provider's month-end date of the reported year is that year ---
def test_E157_fmp_av_yahoo_month_end_of_the_reported_year():
    from sources import fmp, alphavantage, yahoo
    lae = "2026-01-25"                                    # NVDA's 10-K FY2026 end
    est = [{"date": "2026-01-31", "revenueAvg": 216e9, "numAnalystsRevenue": 40},
           {"date": "2027-01-31", "revenueAvg": 300e9, "numAnalystsRevenue": 40},
           {"date": "2028-01-31", "revenueAvg": 360e9, "numAnalystsRevenue": 38}]
    p = fmp.parse_estimate_path(est, lae, latest_revenue=215.938e9)
    check([round(g, 3) for g, _ in p["rev_growth_path"]] == [0.389, 0.2],
          "FMP: the 2026-01-31 row is FY2026 (reported); the path starts at FY2027", str(p.get("rev_growth_path")))
    av = {"estimates": [{"date": d, "horizon": "fiscal year", "revenue_estimate_average": str(r),
                         "revenue_estimate_analyst_count": "40", "eps_estimate_average": str(e),
                         "eps_estimate_analyst_count": "40"}
                        for d, r, e in (("2026-01-31", 216e9, 4.7), ("2027-01-31", 300e9, 7.5),
                                        ("2028-01-31", 360e9, 9.0))]}
    ap = alphavantage.parse_estimate_path(av, lae, latest_revenue=215.938e9)
    check([round(g, 3) for g, _ in ap] == [0.389, 0.2], "Alpha Vantage: the same", str(ap))
    qs = {"quoteSummary": {"result": [{"earningsTrend": {"trend": [
        {"period": "0y", "endDate": "2026-01-31", "revenueEstimate": {"growth": {"raw": 0.6}, "numberOfAnalysts": {"raw": 40}}},
        {"period": "+1y", "endDate": "2027-01-31", "revenueEstimate": {"growth": {"raw": 0.389}, "numberOfAnalysts": {"raw": 40}}}]}}]}}
    yp = yahoo.parse_revenue_path(qs, lae)
    check(yp == [[0.389, 40]], "Yahoo: the 0y row dated 2026-01-31 is the reported year", str(yp))
    # the next fiscal year (~365 days on) is never caught by the slack
    check(len(fmp.parse_estimate_path(est, "2025-01-26", latest_revenue=130e9)["rev_growth_path"]) == 3,
          "a year ~365 days on is still unreported")


def test_E157_import_resolve_future_years():
    from sources.consensus_source import ConsensusRecord, ConsensusYear, Estimate, future_years
    rec = ConsensusRecord("NVDA", "2026-12-05", "fmp", "USD",
                          tuple(ConsensusYear(d, Estimate(r)) for d, r in
                                (("2026-01-31", 216e9), ("2027-01-31", 300e9), ("2028-01-31", 360e9))))
    check([y.fy_end for y in future_years(rec, "2026-01-25")] == ["2027-01-31", "2028-01-31"],
          "resolve/compare/revenue_path: FY2026 dated 2026-01-31 is not a future year")


# --- E158 (item 9): non-USD import records ---
from sources import consensus_import as ci                 # noqa: E402
from pipeline import fundamentals as fu                    # noqa: E402
import datetime as _dt                                     # noqa: E402

TODAY = _dt.date(2026, 12, 7)


def _asml_doc(eps=False, pt=False, ccy="EUR"):
    years = [{"fy_end": "2026-12-31", "revenue": {"mean": 44.34, "n": 30}, "ebit": {"mean": 18.97}},
             {"fy_end": "2027-12-31", "revenue": {"mean": 57.67, "n": 28}, "ebit": {"mean": 25.69}}]
    if eps:
        years[0]["eps"], years[1]["eps"] = {"mean": 41.39, "low": 38.0, "high": 44.0, "n": 30}, {"mean": 56.0, "n": 28}
    rec = {"ticker": "ASML", "as_of": "2026-12-05", "source": "bigdata(fmp)", "currency": ccy, "unit": "billions",
           "years": years}
    if pt:
        rec["price_target"] = {"mean": 1300.0, "low": 1000.0, "high": 1600.0, "n": 30}
    return {"schema": "consensus-import/1", "records": [rec]}


def _nvo_doc():
    years = [{"fy_end": "2026-12-31", "revenue": {"mean": 330.0, "n": 25}, "ebit": {"mean": 140.0},
              "eps": {"mean": 24.0, "n": 25}},
             {"fy_end": "2027-12-31", "revenue": {"mean": 350.0, "n": 25}, "ebit": {"mean": 150.0},
              "eps": {"mean": 26.0, "n": 25}}]
    return {"schema": "consensus-import/1", "records": [{"ticker": "NVO", "as_of": "2026-12-05", "source": "bigdata(fmp)",
                                      "currency": "DKK", "unit": "billions", "years": years}]}


def _src(doc):
    s = ci.FileImportSource("x", TODAY, loader=lambda: doc)
    check(not s.file_error, "import file parses", str(s.file_error) + str(s.bad))
    return s


def _filer(t, rev_usd, fx_tag, price, lae="2025-12-31"):
    ff = FinancialFacts(t)
    ff.fiscal_year, ff.currency, ff.price = "2026-09-30", "USD", price
    ff.revenue_annuals = [rev_usd, rev_usd * 0.9]
    ff.revenue_annuals_dated = [[lae, rev_usd], ["2024-12-31", rev_usd * 0.9]]
    if fx_tag:
        ff.provenance["fx"] = fx_tag
    return ff


def _resolve(ff, src):
    keep, keep_today = fu._import_source, fu._app_today
    fu._import_source, fu._app_today = (lambda: src), (lambda: TODAY)
    try:
        res = fu._resolve_consensus(ff, ff.ticker, "", None)
        if res.record and res.record.source.startswith("import:"):
            fu._import_path(ff, res.record)
    finally:
        fu._import_source, fu._app_today = keep, keep_today
    return res


ASML_FX = "EUR->USD 1.097"
ASML_REV_USD = 32.667e9 * 1.097            # FY2025 EUR 32.667B, as the facts carry it in USD


def test_E158_asml_revenue_only_record_gives_the_path():
    ff = _filer("ASML", ASML_REV_USD, ASML_FX, 1356.2)
    res = _resolve(ff, _src(_asml_doc()))
    check(res.record is not None and res.record.currency == "EUR", "EUR record accepted (reporting currency EUR)",
          str([(r.source, r.reason) for r in res.refusals]))
    p = ff.rev_growth_path or []
    check(len(p) == 2 and abs(p[0][0] - (44.34 / 32.667 - 1)) < 1e-3 and abs(p[1][0] - (57.67 / 44.34 - 1)) < 1e-3,
          "path read in EUR against the filed EUR revenue: +35.7%, +30.1%", str(p))
    check(ff.consensus_sources["currency"] == "EUR", "consensus_sources names the currency")
    check(not any("EPS and price target" in fl for fl in ff.flags), "no per-share flag when none was sent", str(ff.flags))


def test_E158_currency_must_be_the_reporting_one():
    for doc, ff, why in ((_asml_doc(ccy="USD"), _filer("ASML", ASML_REV_USD, ASML_FX, 1356.2), "USD record for a EUR filer"),
                         (_asml_doc(ccy="DKK"), _filer("ASML", ASML_REV_USD, ASML_FX, 1356.2), "DKK record for a EUR filer"),
                         (_asml_doc(), _filer("ASML", ASML_REV_USD, None, 1356.2), "EUR record for a USD filer")):
        res = _resolve(ff, _src(doc))
        r = [x.reason for x in res.refusals if x.source.startswith("import")]
        check(res.record is None and r and "is not the filer's" in r[0], f"refused: {why}", str(r))


def test_E158_eps_and_target_converted_at_the_filer_rate():
    ff = _filer("ASML", ASML_REV_USD, ASML_FX, 1356.2)
    res = _resolve(ff, _src(_asml_doc(eps=True, pt=True)))
    y = res.record.years[0]
    check(abs(y.eps.mean - 41.39 * 1.097) < 1e-9 and abs(y.eps.low - 38.0 * 1.097) < 1e-9
          and res.record.per_share_currency == "USD", "EPS 41.39 EUR -> 45.40 USD at 1.097", str(y.eps))
    check(abs(res.record.price_target.mean - 1300.0 * 1.097) < 1e-9, "price target to USD too")
    check(abs(y.revenue.mean - 44.34e9) < 1, "revenue stays in EUR (read as a ratio)")
    cs = ff.consensus_sources
    check(abs(cs["years"][0]["eps"] - 41.39 * 1.097) < 1e-9 and cs["per_share_currency"] == "USD",
          "the forward-EPS blend reads the USD EPS", str(cs["years"][0]))
    check(any("converted to USD at 1.097" in fl for fl in ff.flags), "flag says so", str(ff.flags))
    # NVO-shaped DKK record
    ff = _filer("NVO", 330e9 * 0.88 * 0.1468, "DKK->USD 0.1468", 38.87)
    res = _resolve(ff, _src(_nvo_doc()))
    check(res.record is not None and abs(res.record.years[0].eps.mean - 24.0 * 0.1468) < 1e-9,
          "NVO: DKK 24.0 -> USD 3.52", str(res.refusals))
    check(abs(ff.rev_growth_path[0][0] - (1 / 0.88 - 1)) < 1e-3, "NVO path in DKK", str(ff.rev_growth_path))


def test_E158_no_rate_drops_per_share_figures():
    ff = _filer("ASML", 32.667e9, None, 1356.2)
    ff.currency = "EUR"                                    # non-USD, left unconverted (no FX rate)
    res = _resolve(ff, _src(_asml_doc(eps=True, pt=True)))
    check(res.record is not None and all(y.eps is None for y in res.record.years)
          and res.record.price_target is None, "EPS and target dropped, never used as USD", str(res.refusals))
    check(ff.rev_growth_path and abs(ff.rev_growth_path[0][0] - (44.34 / 32.667 - 1)) < 1e-3,
          "the revenue path is still used", str(ff.rev_growth_path))
    check(any("not used" in fl and "revenue path only" in fl for fl in ff.flags), "flagged", str(ff.flags))


def test_E158_avgo_first_year_two_years_on_is_refused():
    doc = {"schema": "consensus-import/1", "records": [{"ticker": "AVGO", "as_of": "2026-12-05", "source": "bigdata(fmp)",
                                     "currency": "USD", "unit": "billions",
                                     "years": [{"fy_end": "2027-11-01", "revenue": {"mean": 95.0, "n": 40}},
                                               {"fy_end": "2028-10-31", "revenue": {"mean": 115.0, "n": 38}}]}]}
    ff = _filer("AVGO", 63.9e9, None, 346.65, lae="2025-11-02")
    res = _resolve(ff, _src(doc))
    r = [x.reason for x in res.refusals if x.source.startswith("import")]
    check(res.record is None and r and "fiscal years do not line up" in r[0] and "2025-11-02" in r[0],
          "AVGO: first year FY2027 two years after the FY2025 10-K -> refused, says why", str(r))


# --- E159 (K7b F4): labels do not depend on the oldest date shown ---
def test_E159_labels_from_each_dates_fiscal_quarter():
    cost = ["2024-09-01", "2025-08-31"]
    full = fq.quarter_labels(["2025-02-16", "2025-05-11", "2025-08-31", "2025-11-23", "2026-02-15", "2026-05-10",
                              "2026-08-30"], cost)
    late = fq.quarter_labels(["2026-05-10", "2026-08-30"], cost)
    check(late == {"2026-05-10": "Q2'26", "2026-08-30": "Q3'26"} and all(full[k] == v for k, v in late.items()),
          "COST: 2026-05-10 reads Q2'26 whether or not an older quarter is shown", str(late))
    near = fq.quarter_labels(["2026-06-29", "2026-06-30", "2026-09-30"], ["2025-12-31"])
    check(near == {"2026-06-29": "Q2'26", "2026-06-30": "Q2'26", "2026-09-30": "Q3'26"},
          "near-duplicates share a label and nothing after them shifts", str(near))
    nv = fq.quarter_labels(["2026-10-25", "2027-01-31"], ["2025-01-26", "2026-01-25"])
    check(nv == {"2026-10-25": "Q3'26", "2027-01-31": "Q4'26"},
          "NVDA: a month-end date 6 days past the projected 52/53-week year end is that year's Q4", str(nv))
    check(fq.quarter_labels(["2026-09-30"], []) == {}, "no dated fiscal year: no server label (the card uses qlab)")
    import re
    import shutil
    import subprocess
    js = open(os.path.join(os.path.dirname(HERE), "static", "js", "card_signals.js"), encoding="utf-8").read()
    node = shutil.which("node")
    if not node:
        print("  SKIP node not available")
        return
    fns = "".join(re.search(r"function %s\(.*?\n" % n, js).group(0) for n in ("qlab", "qlabMap", "qlabsOf"))
    x = {"earnings_surprises": [{"quarter": "2026-05-10"}, {"quarter": "2026-08-30"}],
         "quarter_labels": fq.quarter_labels(["2026-05-10", "2026-08-30"], cost)}
    out = subprocess.run([node, "-e", fns + "const L=qlabsOf(%s);console.log(JSON.stringify([L('2026-05-10'),"
                          "L('2026-08-30')]))" % json.dumps(x)], capture_output=True, text=True, timeout=60)
    check(json.loads(out.stdout or "null") == ["Q2'26", "Q3'26"],
          "the card reads the row's quarter_labels first (qlabMap alone, oldest 05-10: Q1'26)", out.stdout + out.stderr)


# --- E160 (K7b F3): the local-copy flag only on rows the import filled ---
def test_E160_local_flag_only_when_the_import_is_chosen():
    import dataclasses
    doc = _asml_doc(ccy="USD")
    doc["records"][0]["ticker"] = "ZZZ"
    src = _src(doc)
    src.local_note = "consensus import ใช้สำเนาในเครื่อง (test)"
    keep = fu._fmp_consensus
    try:
        fu._fmp_consensus = lambda ff, t, k, e: dataclasses.replace(src.good["ZZZ"], source="fmp")
        ff = _filer("ZZZ", 32.667e9, None, 1356.2)
        res = _resolve(ff, src)
        check(res.record.source == "fmp" and src.local_note not in ff.flags,
              "FMP chosen: no local-copy flag although the import was read from the local copy", str(ff.flags))
    finally:
        fu._fmp_consensus = keep
    ff = _filer("QQQQ", 32.667e9, None, 1356.2)
    _resolve(ff, src)
    check(src.local_note not in ff.flags, "a ticker the file does not carry: no local-copy flag", str(ff.flags))
    ff = _filer("ZZZ", 32.667e9, None, 1356.2)
    _resolve(ff, src)
    check(src.local_note in ff.flags, "the import chosen: flagged")



# --- E161 (F23): no suite writes data/portfolio.json ---
def test_E161_guard_restores_and_fails_a_writing_suite():
    import tempfile
    from tests import _harness as H
    d = tempfile.mkdtemp()
    fake = os.path.join(d, "portfolio.json")
    with open(fake, "w") as fh:
        fh.write('{"holdings": {}}')
    keep_real, keep_fail = H.REAL_STORE, list(H.FAIL)

    def test_writes():
        with open(fake, "w") as fh:
            fh.write('{"holdings": {"X": 1}}')
    ns = {"__name__": "fake_suite", "__file__": "fake_suite.py", "test_writes": test_writes}
    test_writes.__module__ = "fake_suite"
    H.REAL_STORE = fake
    exited = None
    import contextlib
    import io
    try:
        with contextlib.redirect_stdout(io.StringIO()):     # the fake suite's own FAIL line
            H.run_suite(ns, "x")
    except SystemExit as e:
        exited = e.code
    finally:
        H.REAL_STORE = keep_real
        caught = [f for f in H.FAIL if "E161" in f]
        H.FAIL[:] = keep_fail
    check(exited == 1 and caught, "a suite that rewrites the store fails", str((exited, caught)))
    check(open(fake).read() == '{"holdings": {}}', "and the file is put back")


def test_E161_store_path_from_env_and_isolated_suites():
    import subprocess
    root = os.path.dirname(HERE)
    out = subprocess.run([sys.executable, "-c", "import store; print(store.PATH)"], cwd=root, capture_output=True,
                         text=True, env=dict(os.environ, PORTFOLIO_STORE_PATH="/tmp/k8_store_x.json"))
    check(out.stdout.strip() == "/tmp/k8_store_x.json", "store.PATH honours PORTFOLIO_STORE_PATH", out.stdout + out.stderr)
    src = open(os.path.join(HERE, "test_no_regression.py"), encoding="utf-8").read()
    check(src.index("isolate_store()") < src.index("import app"),
          "test_no_regression isolates the store before it imports the app")
    rt = open(os.path.join(root, "run_tests.py"), encoding="utf-8").read()
    check("store_sha()" in rt and "was rewritten by the run" in rt, "run_tests fails a run that rewrote the store")


if __name__ == "__main__":
    run_suite(globals(), "ALL ROUND K8 TESTS PASSED")
