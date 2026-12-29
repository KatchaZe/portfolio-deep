"""tools/webull_sync.py and the app's reading of webull_quarterly.json (2026-12-28).
Rows are Webull's own answers of 2026-12-28 (tests/fixtures/quarterly/webull_rows.json)."""
import copy
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from pipeline import quarterly
from sources import alphavantage as av, gdrive_store, quarterly_import as qi
from tests.test_quarterly_base import RATE, load
from tests.test_quarterly_import import doc
from tools import webull_sync as ws

TODAY = dt.date(2026, 12, 28)
with open(os.path.join(os.path.dirname(__file__), "fixtures", "quarterly", "webull_rows.json")) as fh:
    ROWS = json.load(fh)


def rows(t):
    r = copy.deepcopy(ROWS[t])
    return [r["income"], r["balance"], r["cashflow"]]


def asml_rows():
    """The live answer held 5 ASML quarters (8 rows, two currencies). The three older ones
    come from the Bigdata fixture, as ROWS=20 brings them."""
    inc, bs, cf = rows("ASML")
    for q in doc()["records"][0]["quarters"]:
        e = q["period_end"]
        if e >= "2025-09-01":
            continue
        n = lambda k: str(q[k] * 1e9)      # noqa: E731
        inc.append({"end_date": e, "currency": "EUR", "total_revenue": n("revenue"), "op_income": n("operating_income"),
                    "ebt": n("income_before_tax"), "income_tax": n("income_tax"), "net_income": n("net_income"),
                    "rnd_exp": n("rnd_expense")})
        bs.append({"end_date": e, "currency": "EUR", "cash_equiv": n("cash"), "total_sh_equity": n("equity"),
                   "total_assets": n("total_assets")})
        cf.append({"end_date": e, "currency": "EUR", "cfo": n("cfo"), "capex": n("capex"), "dna": n("dep_amort")})
    return [inc, bs, cf]


def as_doc(*records):
    return {"schema": qi.SCHEMA, "generated_at": "2026-12-28T13:00:00Z", "records": list(records)}


class Convert(unittest.TestCase):
    def test_tsm_and_nvo_records_pass_the_apps_own_parser(self):
        recs = [ws.convert(t, *rows(t), "2026-12-28") for t in ("TSM", "NVO")]
        good, why = qi.parse(as_doc(*recs), TODAY)
        self.assertEqual((sorted(good), why), (["NVO", "TSM"], {}))
        self.assertEqual(good["TSM"]["quarters"]["2026-09-30"]["revenue"], 1494243284000)
        self.assertEqual(good["TSM"]["currency"], "TWD")
        self.assertEqual(len(good["NVO"]["quarters"]), 8)

    def test_asml_reads_the_euro_rows_only(self):
        r = ws.convert("ASML", *asml_rows(), "2026-12-28")
        q = {x["period_end"]: x for x in r["quarters"]}
        self.assertEqual(q["2025-12-31"]["revenue"], 9718100000)       # the USD row says 11.38bn
        self.assertAlmostEqual(q["2026-09-27"]["income_before_tax"], 5885400000)
        self.assertNotIn("total_debt", q["2026-09-27"])                # no current portion that quarter
        self.assertEqual(q["2025-12-31"]["total_debt"], 4390900000)

    def test_unusable_answers_are_refused(self):
        inc, bs, cf = rows("TSM")
        with self.assertRaisesRegex(ValueError, "ต่อเนื่อง"):
            ws.convert("ASML", *rows("ASML"), "2026-12-28")            # 5 quarters
        with self.assertRaisesRegex(ValueError, "ต่อเนื่อง"):
            ws.convert("TSM", [r for r in inc if r["end_date"] != "2025-12-31"], bs, cf, "2026-12-28")
        with self.assertRaisesRegex(ValueError, "ยังมาไม่ครบ"):
            ws.convert("TSM", inc, bs[1:], cf, "2026-12-28")
        with self.assertRaisesRegex(ValueError, "ตัวเลขต่างกัน"):
            ws.convert("TSM", inc + [dict(inc[0], total_revenue="1")], bs, cf, "2026-12-28")

    def test_a_failed_ticker_keeps_its_last_record(self):
        old = as_doc(ws.convert("NVO", *rows("NVO"), "2026-12-20"))
        out = ws.merge({"TSM": ws.convert("TSM", *rows("TSM"), "2026-12-28")}, old)
        self.assertEqual([(r["ticker"], r["as_of"]) for r in out["records"]],
                         [("TSM", "2026-12-28"), ("NVO", "2026-12-20")])


class Run(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        from pathlib import Path
        for name, val in (("HERE", Path(self.dir)), ("LOG_FILE", Path(self.dir) / "x.log")):
            p = mock.patch.object(ws, name, val); p.start(); self.addCleanup(p.stop)

    def _run(self, fetch):
        sent = []
        with mock.patch.object(ws, "webull_client", lambda: None), mock.patch.object(ws, "fetch", fetch), \
             mock.patch.object(ws, "drive_service", lambda: None), \
             mock.patch.object(ws, "upload", lambda svc, data: sent.append(json.loads(data)) or "ok"):
            return ws.run_webull(), sent

    def test_all_three_go_up(self):
        code, sent = self._run(lambda c, t: asml_rows() if t == "ASML" else rows(t))
        self.assertEqual(code, 0)
        self.assertEqual([r["ticker"] for r in sent[0]["records"]], ["TSM", "ASML", "NVO"])

    def test_nothing_read_uploads_nothing(self):
        def fail(c, t):
            raise RuntimeError("403")
        self.assertEqual(self._run(fail), (1, []))

    def test_schedule_survives_battery_and_a_missed_time(self):
        cmd = ws.schedule_command("C:\\it's\\pythonw.exe", "C:\\a b\\webull_sync.py")
        self.assertIn("C:\\it''s\\pythonw.exe", cmd)
        self.assertIn("'\"C:\\a b\\webull_sync.py\"'", cmd)
        for flag in ("-StartWhenAvailable", "-AllowStartIfOnBatteries", "Wednesday,Saturday"):
            self.assertIn(flag, cmd)

    def test_no_trading_code(self):
        with open(ws.__file__, encoding="utf-8") as fh:
            src = fh.read()
        for word in ("trade_client", "TradeClient", "order_v", "place_order"):
            self.assertNotIn(word, src)


class FakeDrive:
    """files().list/update/create of the Drive client, over a dict of name -> parents."""
    def __init__(self, files, folder_refuses=False):
        self.f, self.refuses, self.calls = files, folder_refuses, []

    def files(self):
        return self

    def _ret(self, v):
        m = mock.Mock(); m.execute.return_value = v; return m

    def list(self, q, **k):
        name = q.split("'")[1]
        return self._ret({"files": [{"id": name, "parents": self.f[name]}] if name in self.f else []})

    def update(self, fileId, media_body):
        self.calls.append(("update", fileId)); return self._ret({})

    def create(self, body, media_body):
        if self.refuses and body.get("parents"):
            raise RuntimeError("404 folder")
        self.calls.append(("create", body.get("parents"))); return self._ret({})


class Upload(unittest.TestCase):
    def test_updates_then_creates_beside_the_store_then_in_my_drive(self):
        for drive, want in ((FakeDrive({ws.FILE_NAME: ["F"]}), ("update", ws.FILE_NAME)),
                            (FakeDrive({"portfolio.json": ["F"]}), ("create", ["F"])),
                            (FakeDrive({"portfolio.json": ["F"]}, True), ("create", None))):
            ws.upload(drive, b"{}")
            self.assertEqual(drive.calls, [want])
        with self.assertRaisesRegex(RuntimeError, "OAuth client"):
            ws.upload(FakeDrive({}), b"{}")                            # another client sees no store


class App(unittest.TestCase):
    """The app's side: which file is used, and ASML's base rebuilt from Webull's quarters."""

    def _records(self, webull, bigdata):
        tmp = tempfile.mkdtemp()
        with mock.patch.object(qi, "_state", {}), \
             mock.patch.object(config, "QUARTERLY_IMPORT_PATH", os.path.join(tmp, "b.json")), \
             mock.patch.object(config, "WEBULL_QUARTERLY_PATH", os.path.join(tmp, "w.json")), \
             mock.patch.object(gdrive_store, "read_store_folder_json", lambda n: (bigdata, "ok", None)), \
             mock.patch.object(gdrive_store, "read_own_json", lambda n: webull), \
             mock.patch.object(quarterly, "_today", lambda: TODAY):
            return [r["source"] for r in quarterly._import_records("ASML")]

    def test_the_newer_quarter_wins_and_webull_on_a_tie(self):
        w = as_doc(ws.convert("ASML", *asml_rows(), "2026-12-28"))
        big = doc()
        self.assertEqual(self._records(None, big), ["bigdata.com(fmp)"] * 2)
        self.assertEqual(self._records(w, None), ["webull"])
        older = copy.deepcopy(big); older["records"][0]["quarters"].pop(0)
        self.assertEqual(self._records(w, older)[0], "webull")
        tie = copy.deepcopy(big); tie["records"][0]["quarters"][0]["period_end"] = "2026-09-27"
        self.assertEqual(self._records(w, tie), ["webull", "bigdata.com(fmp)"])

    def _base(self, *recs):
        ff, *_ = load("ASML")
        with mock.patch.object(quarterly, "_import_records", lambda t: list(recs)), \
             mock.patch("sources.yahoo.fetch_quarterly_timeseries", lambda t: {}), \
             mock.patch.object(av, "cached", lambda *a, **k: ({}, 0)):
            quarterly.run(ff, "ASML", "EUR", RATE["EUR"], "k", tempfile.mkdtemp(), lambda c: RATE[c])
        return ff

    def test_asml_base_from_webull(self):
        filed, *_ = load("ASML")
        rec = qi.parse(as_doc(ws.convert("ASML", *asml_rows(), "2026-12-28")), TODAY)[0]["ASML"]
        ff = self._base(rec)
        self.assertEqual(ff.fiscal_year, "2026-09-27")
        self.assertAlmostEqual(ff.revenue / RATE["EUR"], 39473.5e6, delta=1e6)
        self.assertIn("webull quarterly TTM", ff.provenance["revenue"])
        self.assertAlmostEqual(ff.total_debt, filed.total_debt + (filed.operating_leases or 0), delta=1e6)
        if filed.interest_expense is not None:
            self.assertAlmostEqual(ff.interest_expense, filed.interest_expense, delta=1e3)

    def test_a_webull_record_that_misses_the_filing_falls_back(self):
        bad = qi.parse(as_doc(ws.convert("ASML", *asml_rows(), "2026-12-28")), TODAY)[0]["ASML"]
        for q in bad["quarters"].values():
            q["revenue"] *= 1.2
        ff = self._base(bad, qi.parse(doc(), TODAY)[0]["ASML"])
        self.assertIn("bigdata quarterly TTM", ff.provenance["revenue"])
        self.assertTrue(any(f.startswith("QUARTERLY (Webull) not used") for f in ff.flags))


if __name__ == "__main__":
    unittest.main()
