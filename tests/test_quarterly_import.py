"""Quarterly statements for foreign filers (2026-12-16): Bigdata.com's quarters from the
weekly import file come first (A); Alpha Vantage is the fallback, its counter, log and
statement answers survive a Render deploy through Drive (B, D), a refused day is served
from the last answer up to 100 days (C), and the two are cross-checked (E).
ASML's import figures are the Bigdata.com tearsheet of 2026-12-15 (EUR billions)."""
import datetime as dt
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from pipeline import quarterly
from sources import alphavantage as av, quarterly_import as qi
from tests.test_quarterly_base import RATE, load

TODAY = dt.date(2026, 12, 16)
Q = [  # period_end, revenue, operating_income, net_income, income_before_tax, tax, rnd,
       # cfo, capex, d&a, cash, sti, total_debt, ltd, equity, assets
    ("2026-09-30", 11.66, 5.17, 4.96, 5.89, 0.925, 1.17, 11.80, -0.4133, 0.2629, 8.03, 4.70, 1.96, 1.96, 22.06, 58.98),
    ("2026-06-30", 9.33, 3.46, 2.92, 3.53, 0.6096, 1.28, 1.70, -0.2994, 0.2469, 6.67, 0.9096, 1.98, 1.98, 21.83, 50.21),
    ("2026-03-31", 8.77, 3.16, 2.76, 3.30, 0.5466, 1.18, -2.19, -0.4223, 0.2594, 7.97, 0.4059, 2.71, 2.71, 20.83, 48.06),
    ("2025-12-31", 9.72, 3.43, 2.84, 3.46, 0.6187, 1.26, 11.41, -0.4479, 0.2552, 12.92, 0.4059, 2.71, 2.71, 19.61, 50.57),
    ("2025-09-30", 7.52, 2.47, 2.12, 2.57, 0.4422, 1.11, 0.5591, -0.3154, 0.2746, 5.13, 0.0017, 2.70, 2.70, 18.99, 45.10),
    ("2025-06-30", 7.69, 2.66, 2.29, 2.78, 0.4874, 1.17, 1.35, -0.9883, 0.2549, 7.24, 0.0054, 3.70, 3.70, 17.62, 44.85),
    ("2025-03-31", 7.74, 2.74, 2.35, 2.82, 0.4651, 1.16, -0.0586, -0.4165, 0.2413, 9.10, 0.0052, 3.68, 3.68, 17.50, 45.48),
    ("2024-12-31", 9.26, 3.36, 2.69, 3.42, 0.7238, 1.12, 9.54, -0.704, 0.241, 12.74, 0.0054, 4.69, 3.68, 18.48, 48.59)]
KEYS = ("period_end", "revenue", "operating_income", "net_income", "income_before_tax", "income_tax",
        "rnd_expense", "cfo", "capex", "dep_amort", "cash", "short_term_investments", "total_debt",
        "long_term_debt", "equity", "total_assets")


def doc(as_of="2026-12-12", **over):
    rec = {"ticker": "ASML", "as_of": as_of, "source": "bigdata.com(fmp)", "currency": "EUR",
           "unit": "billions", "quarters": [dict(zip(KEYS, q)) for q in Q]}
    rec.update(over)
    return {"schema": qi.SCHEMA, "generated_at": "2026-12-12T03:25:00Z", "records": [rec]}


class Parse(unittest.TestCase):
    def test_record_and_ttm(self):
        recs, why = qi.parse(doc(), TODAY)
        r = recs["ASML"]
        self.assertEqual((r["currency"], r["age_days"]), ("EUR", 4))
        self.assertAlmostEqual(qi.ttm(r, "revenue"), (11.66 + 9.33 + 8.77 + 9.72) * 1e9, delta=1)

    def test_bad_records_are_named_not_used(self):
        self.assertIn("ASML", qi.parse(doc(as_of="2026-08-01"), TODAY)[1])          # 137 days
        self.assertIn("ASML", qi.parse(doc(unit="lakhs"), TODAY)[1])
        bad = doc(); bad["records"][0]["quarters"][0]["revenue"] = "11.66"
        self.assertIn("ASML", qi.parse(bad, TODAY)[1])
        self.assertIn("*", qi.parse({"schema": "x"}, TODAY)[1])

    def test_av_shape_carries_capex_positive_and_currency(self):
        inc, bs, cf = qi.to_av_shape(qi.parse(doc(), TODAY)[0]["ASML"])
        self.assertAlmostEqual(cf["2026-09-30"]["capitalExpenditures"], 0.4133e9, delta=1)
        self.assertEqual(inc["2026-09-30"]["currency"], "EUR")
        self.assertIn("shortLongTermDebtTotal", bs["2026-09-30"])


class Pipeline(unittest.TestCase):
    """quarterly.run on ASML's stored facts (FY2025 base) with each source state."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ff, *_ = load("ASML")

    def _run(self, recs, key="k", fetch=None):
        with mock.patch.object(quarterly, "_import_records", lambda t: [recs[t]] if t in recs else []), \
             mock.patch("sources.yahoo.fetch_quarterly_timeseries", lambda t: {}), \
             mock.patch.object(av, "fetch_statement", fetch or (lambda fn, s, k: {})), \
             mock.patch("sources.gdrive_store.drive_pull_json", lambda n: None), \
             mock.patch("store_sync.schedule_push_named", lambda p, n: None):
            return quarterly.run(self.ff, "ASML", "EUR", RATE["EUR"], key, self.tmp,
                                 lambda c: RATE[c])

    def test_a_import_moves_the_base_to_q3_2026(self):
        self._run(qi.parse(doc(), TODAY)[0])
        self.assertEqual(self.ff.fiscal_year, "2026-09-30")
        self.assertAlmostEqual(self.ff.revenue, 39.48e9 * RATE["EUR"], delta=1e7)
        self.assertIn("bigdata quarterly TTM", self.ff.provenance["revenue"])

    def test_c_old_import_still_serves_and_says_its_age(self):
        self._run(qi.parse(doc(as_of="2026-10-01"), TODAY)[0])        # 76 days
        self.assertEqual(self.ff.fiscal_year, "2026-09-30")
        self.assertTrue(any("อายุ 76 วัน" in f for f in self.ff.flags))

    def test_c_av_refused_serves_last_answer(self):
        ff0, *_ = load("ASML")
        with open(os.path.join(os.path.dirname(__file__), "fixtures", "quarterly", "ASML.json")) as fh:
            raw = json.load(fh)
        old = time.time() - 40 * 86400
        for fn in av.STATEMENTS:
            data = raw.get(fn) or {"quarterlyReports": []}
            with open(os.path.join(self.tmp, f"av_q_{fn.lower()}_ASML.json"), "w") as fh:
                json.dump({"at": old, "data": data}, fh)
        refuse = lambda fn, s, k: {"Information": "We have detected ... 25 requests per day"}
        self._run({}, fetch=refuse)
        self.assertEqual(self.ff.fiscal_year, "2026-09-30")
        self.assertTrue(any("ใช้คำตอบเดิมอายุ 40 วัน" in f for f in self.ff.flags), self.ff.flags)
        calls = av.usage(self.tmp)["calls"]
        self.assertTrue(calls and "used cached answer 40 days old" in calls[0]["result"])

    def test_c_too_old_answer_is_not_used(self):
        old = time.time() - 120 * 86400
        for fn in av.STATEMENTS:
            with open(os.path.join(self.tmp, f"av_q_{fn.lower()}_ASML.json"), "w") as fh:
                json.dump({"at": old, "data": {"quarterlyReports": [{"fiscalDateEnding": "2026-09-30"}]}}, fh)
        self._run({}, fetch=lambda fn, s, k: {"Information": "25 requests per day"})
        self.assertEqual(self.ff.fiscal_year, "2025-12-31")
        self.assertTrue(any(f.startswith("QUARTERLY not used: Alpha Vantage daily limit") for f in self.ff.flags))


class Persist(unittest.TestCase):
    def test_b_counter_restored_from_drive_after_a_deploy(self):
        tmp = tempfile.mkdtemp()
        now = time.time()
        day = av.av_day(now)
        with mock.patch("sources.gdrive_store.drive_pull_json",
                        lambda n: {"date": day, "n": av.DAILY_CAP} if n == av.USAGE_FILE else None), \
             mock.patch("store_sync.schedule_push_named", lambda p, n: None):
            raw, calls = av.cached("q_income_statement", "ASML", "k", lambda s, k: {"x": 1}, tmp,
                                   now=now, priority=True)
        self.assertEqual(calls, 0)
        self.assertIn("daily limit", raw["_refused"])           # not a fresh 0 after the wipe

    def test_b_statement_answer_restored_from_drive(self):
        tmp = tempfile.mkdtemp()
        now = time.time()
        data = {"quarterlyReports": [{"fiscalDateEnding": "2026-09-30", "totalRevenue": "1"}]}
        pulled = {"av_q_income_statement_ASML.json": {"at": now - 3600, "data": data}}
        with mock.patch("sources.gdrive_store.drive_pull_json", lambda n: pulled.get(n)), \
             mock.patch("store_sync.schedule_push_named", lambda p, n: None):
            raw, calls = av.cached("q_income_statement", "ASML", "k",
                                   lambda s, k: self.fail("fetched again"), tmp, now=now, priority=True)
        self.assertEqual((raw, calls), (data, 0))


class CrossCheck(unittest.TestCase):
    def test_e_disagreement_is_flagged_and_bigdata_kept(self):
        ff, *_ = load("ASML")
        rec = qi.parse(doc(), TODAY)[0]["ASML"]
        inc, _, _ = qi.to_av_shape(rec)
        reports = [{"fiscalDateEnding": e, "totalRevenue": str(r["totalRevenue"] * 1.05),
                    "operatingIncome": str(r["operatingIncome"]), "reportedCurrency": "EUR"}
                   for e, r in inc.items()]
        with mock.patch.object(av, "cached", lambda *a, **k: ({"quarterlyReports": reports}, 1)):
            quarterly._crosscheck(ff, "ASML", rec, "k", tempfile.mkdtemp())
        warns = [f for f in ff.flags if f.startswith("DATA[warn] งบรายไตรมาส revenue")]
        self.assertTrue(warns and "ใช้ของ Bigdata.com" in warns[0])
        self.assertFalse(any("operating_income" in f for f in ff.flags))


if __name__ == "__main__":
    unittest.main()


class AvDay(unittest.TestCase):
    """2026-12-16 live: the UTC counter read 6 while Alpha Vantage refused; its day is
    US Eastern (21:09 and 08:54 Bangkok were the same Eastern day)."""

    def test_av_day_is_us_eastern(self):
        ev = dt.datetime(2026, 12, 15, 14, 9, tzinfo=dt.timezone.utc).timestamp()   # 21:09 BKK
        mo = dt.datetime(2026, 12, 16, 1, 54, tzinfo=dt.timezone.utc).timestamp()   # 08:54 BKK
        nn = dt.datetime(2026, 12, 16, 5, 1, tzinfo=dt.timezone.utc).timestamp()    # 12:01 BKK
        self.assertEqual(av.av_day(ev), av.av_day(mo))
        self.assertNotEqual(av.av_day(mo), av.av_day(nn))

    def test_av_refusal_stops_further_requests_for_its_day(self):
        tmp = tempfile.mkdtemp()
        now = time.time()
        sent = []
        with mock.patch("sources.gdrive_store.drive_pull_json", lambda n: None), \
             mock.patch("store_sync.schedule_push_named", lambda p, n: None):
            av.cached("earnings", "MSFT", "k",
                      lambda s, k: sent.append(s) or {"Information": "... 25 requests per day ..."},
                      tmp, now=now, sleep=lambda s: None)
            raw, calls = av.cached("q_cash_flow", "ASML", "k", lambda s, k: sent.append(s) or {"x": 1},
                                   tmp, now=now, priority=True, sleep=lambda s: None)
            u = av.usage(tmp, now)
        self.assertEqual(sent, ["MSFT"])                         # ASML never sent
        self.assertTrue(u["refused_by_av"] and u["n"] == av.DAILY_CAP)

    def test_rate_limit_is_not_a_spent_day(self):
        tmp = tempfile.mkdtemp()
        with mock.patch("sources.gdrive_store.drive_pull_json", lambda n: None), \
             mock.patch("store_sync.schedule_push_named", lambda p, n: None):
            av.cached("earnings", "MSFT", "k", lambda s, k: {"Note": "1 request per second"},
                      tmp, sleep=lambda s: None)
            self.assertFalse(av.usage(tmp)["refused_by_av"])


class OneOff(unittest.TestCase):
    """NVO's real quarters (Bigdata.com file of 2026-12-17): Q1 2026 holds a DKK 26.8B
    non-cash 340B provision reversal in sales and operating profit (Novo's 6-K)."""
    NVO = [("2026-09-30", 79.19, 23.01, 16.74, 21.43, 4.69), ("2026-06-30", 78.49, 27.06, 20.99, 26.88, 5.89),
           ("2026-03-31", 96.82, 59.62, 48.56, 62.17, 13.62), ("2025-12-31", 79.14, 31.74, 26.89, 34.19, 7.29),
           ("2025-09-30", 74.98, 23.68, 20.01, 25.52, 5.51), ("2025-06-30", 76.86, 33.45, 26.50, 33.80, 7.30),
           ("2025-03-31", 78.09, 38.79, 29.03, 37.03, 8.00), ("2024-12-31", 85.68, 36.74, 28.23, 35.56, 7.33)]

    def _inc(self):
        return {e: {"totalRevenue": r * 1e9, "operatingIncome": o * 1e9, "netIncome": n * 1e9,
                    "incomeBeforeTax": b * 1e9, "incomeTaxExpense": t * 1e9}
                for e, r, o, n, b, t in self.NVO}

    def test_excess_close_to_disclosed_and_cut_from_both_lines(self):
        from domain.facts import FinancialFacts
        inc = self._inc()
        w = quarterly.window(inc)
        self.assertEqual(quarterly.spikes(inc, w), ["2026-03-31"])
        alt = FinancialFacts("NVO")
        names = {"revenue": "totalRevenue", "operating_income": "operatingIncome",
                 "income_before_tax": "incomeBeforeTax", "net_income": "netIncome"}
        for n, k in names.items():
            alt.set(n, sum(inc[e][k] for e in w), "test")
        rev0, oi0 = alt.revenue, alt.operating_income
        note = quarterly._remove_one_off(alt, inc, w, "2026-03-31", "DKK", list(names))
        cut = rev0 - alt.revenue
        self.assertAlmostEqual(cut / 1e9, 26.8, delta=1.0)            # disclosed DKK 26.8B
        self.assertAlmostEqual(oi0 - alt.operating_income, cut, delta=1)
        self.assertAlmostEqual((96.82e9 - cut) / 1e9, 70.06, delta=1.0)  # Novo's adjusted sales
        self.assertIn("หักรายการพิเศษไตรมาส 2026-03-31", note)

    def test_label_names_the_source(self):
        inc = self._inc()
        ok, note = quarterly.yahoo_check(inc, quarterly.window(inc), {}, "Bigdata.com")
        self.assertTrue(ok and "Bigdata.com only" in note and "Alpha Vantage" not in note)
