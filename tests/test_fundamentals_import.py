"""test_fundamentals_import: Bigdata.com statements as a cross-check on SEC (D36).

Defects each test would catch: a filed year that disagrees past 2% passing silently; the
import overwriting a number SEC filed; a zero SEC debt (unmapped IFRS bond tag) left at
zero when the import has it; a foreign filer compared across currencies; a stale file used."""
import datetime as dt
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from domain.facts import FinancialFacts                     # noqa: E402
from sources import fundamentals_import as fi               # noqa: E402
from tests._harness import check, run_suite                 # noqa: E402

TODAY = dt.date(2026, 12, 13)


def _ff(debt=10e9):
    f = FinancialFacts("XYZ")
    f.revenue_annuals_dated = [["2025-12-31", 100e9], ["2024-12-31", 90e9]]
    f.operating_income_annuals_dated = [["2025-12-31", 30e9], ["2024-12-31", 25e9]]
    f.ic_components_dated = {"2025-12-31": {"equity": 50e9, "cash": 20e9, "debt": debt},
                             "2024-12-31": {"equity": 45e9, "cash": 15e9, "debt": debt}}
    f.provenance = {}
    return f


def _doc(years, ccy="USD", as_of="2026-12-12"):
    return {"schema": fi.SCHEMA, "records": [{"ticker": "XYZ", "as_of": as_of, "source": "bigdata.com(fmp)",
                                              "currency": ccy, "unit": "billions", "years": years}]}


def test_disagreement_is_flagged_and_sec_kept():
    recs, _ = fi.parse(_doc([{"fy_end": "2025-12-31", "revenue": 100, "operating_income": 33,
                              "total_debt": 10, "cash": 20, "equity": 50}]), TODAY)
    f = _ff()
    lines = fi.crosscheck(f, recs["XYZ"], 1.0)
    check(any("กำไรจากการดำเนินงาน ต่าง 10.0%" in x for x in lines), "EBIT 33 vs 30 is flagged", str(lines))
    check(dict(f.operating_income_annuals_dated)["2025-12-31"] == 30e9, "SEC's EBIT stays", str(f.operating_income_annuals_dated))


def test_zero_sec_debt_is_filled_and_labelled():
    recs, _ = fi.parse(_doc([{"fy_end": "2025-12-30", "revenue": 100, "operating_income": 30,
                              "total_debt": 12, "cash": 20, "equity": 50}]), TODAY)
    f = _ff(debt=0)
    lines = fi.crosscheck(f, recs["XYZ"], 1.0)
    comp = f.ic_components_dated["2025-12-31"]
    check(comp["debt"] == 12e9 and "bigdata" in comp["lt_source"] and any("หนี้รวม" in x for x in lines),
          "a fiscal-year end a day apart matches; zero debt filled from the import, labelled", str(comp))


def test_a_year_sec_lacks_is_added_at_the_filings_own_rate():
    # TWD record against USD SEC series: the rate is read off each year's revenue
    recs, _ = fi.parse(_doc([{"fy_end": "2025-12-31", "revenue": 3000, "operating_income": 900,
                              "total_debt": 300, "cash": 600, "equity": 1500},
                             {"fy_end": "2026-12-31", "revenue": 3300, "operating_income": 990,
                              "total_debt": 330, "cash": 660, "equity": 1650}], ccy="TWD"), TODAY)
    f = _ff()
    lines = fi.crosscheck(f, recs["XYZ"], None)
    new = f.ic_components_dated.get("2026-12-31")
    rate = 100e9 / 3000e9
    check(new is not None and abs(new["equity"] - 1650e9 * rate) < 1 and dict(f.revenue_annuals_dated)["2026-12-31"] == 3300e9 * rate,
          "FY2026 added in USD at the FY2025 filing's rate", str(new))
    check(not any("รายได้ ต่าง" in x for x in lines), "revenue is not compared against the rate read off it", str(lines))


def test_a_year_it_adds_keeps_the_last_filed_capital_beside_equity():
    recs, _ = fi.parse(_doc([{"fy_end": f"{y}-12-31", "revenue": 100, "operating_income": 30,
                              "total_debt": 10, "cash": 20, "equity": 50} for y in (2025, 2026)]), TODAY)
    f = _ff()
    f.ic_components_dated["2025-12-31"]["beside_equity"] = 9e9
    f.ic_components_dated["2024-06-30"] = None
    fi.crosscheck(f, recs["XYZ"], 1.0)
    check(f.ic_components_dated["2026-12-31"].get("beside_equity") == 9e9, "FY2026 has FY2025's 9bn")
    f = _ff()
    f.ic_components_dated["2025-12-31"] = None
    f.ic_components_dated["2024-12-31"]["beside_equity"] = 9e9
    fi.crosscheck(f, recs["XYZ"], 1.0)
    check("beside_equity" not in f.ic_components_dated["2026-12-31"], "a year read as nothing carries nothing on")


def test_stale_or_malformed_records_are_refused():
    recs, why = fi.parse(_doc([{"fy_end": "2025-12-31", "revenue": 1}], as_of="2026-09-01"), TODAY)
    check(not recs and "XYZ" in why, "a record over 100 days old is refused with the reason", str(why))
    recs, why = fi.parse({"schema": "other"}, TODAY)
    check(not recs and "*" in why, "a file in another schema is refused", str(why))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fundamentals_import PASSED")
