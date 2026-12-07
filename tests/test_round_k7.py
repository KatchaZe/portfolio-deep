"""test_round_k7: the four defects found on the live dashboard after the K6 deploy (E144-E147).

  K7-1  the consensus import on Drive is never read: a drive.file credential cannot see a
        file the scheduled task wrote. The reader asks for drive.readonly and reads ONE file:
        consensus_import.json whose parent is the folder that holds portfolio.json.
  K7-2  when the import is on but unusable (no file, no scope, Drive error, bad JSON) every
        row says so, in Thai, and the Drive badge says so too.
  K7-3  "missing price" on rows that show a fresh stored close.
  K7-4  the EPS surprise row is labelled by its report date (UNH 2026-10-13 -> Q4'26) while
        REV and MGN use the fiscal period end (Q3'26).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                              # noqa: E402
import store                                               # noqa: E402
from domain.facts import FinancialFacts                    # noqa: E402
from pipeline import fundamentals as fu                    # noqa: E402
from pipeline import rows                                  # noqa: E402
from sources import consensus_import as ci                 # noqa: E402
from sources import gdrive_store as g                      # noqa: E402
from tests._harness import check, run_suite                # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = "https://www.googleapis.com/auth/drive.file"
READ = "https://www.googleapis.com/auth/drive.readonly"
FOLDER = "FOLDER-OF-PORTFOLIO"


# --------------------------------------------------------------------------- #
#  a fake Drive: the store client sees portfolio.json, the reader sees a folder #
# --------------------------------------------------------------------------- #
class _Req:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class FakeDrive:
    """files: [{id, name, parents, body}] ; one list() per service."""
    def __init__(self, files, reader_error=None):
        self.all = files
        self.store = _Fake(files)
        self.reader = _Fake(files, reader_error)


class _Fake:
    def __init__(self, files, err=None, loose=False):
        self.data, self.calls, self.err, self.loose = files, [], err, loose

    def files(self):
        fake = self

        class F:
            def list(self, q=None, **kw):
                fake.calls.append(("list", q))
                if fake.err:
                    def boom():
                        raise fake.err
                    return _Req(boom)
                name = re.search(r"name = '([^']+)'", q).group(1)
                par = re.search(r"'([^']+)' in parents", q)
                hits = [dict(id=f["id"], name=f["name"], parents=f["parents"]) for f in fake.data
                        if f["name"] == name and (fake.loose or not par or par.group(1) in f["parents"])]
                return _Req(lambda: {"files": hits})

            def get(self, fileId=None, fields=None, **kw):
                fake.calls.append(("get", fileId))
                f = next(x for x in fake.data if x["id"] == fileId)
                return _Req(lambda: {"parents": f["parents"], "name": f["name"]})

            def get_media(self, fileId=None, **kw):
                fake.calls.append(("media", fileId))
                return fileId
        return F()


def _with_drive(drive, fn, enabled=True, granted=None):
    keep = (g.enabled, g._client, g._reader_client, g._download, dict(g._ids), g._store_folder_id,
            g._reader_creds)
    g._reader_creds = type("C", (), {"granted_scopes": granted})()
    g.enabled = lambda: enabled
    g._client = lambda: drive.store
    g._reader_client = lambda: drive.reader
    g._download = lambda svc, fid: next(f["body"] for f in drive.all if f["id"] == fid)
    g._ids.clear()
    g._store_folder_id = None
    try:
        return fn()
    finally:
        (g.enabled, g._client, g._reader_client, g._download, ids, g._store_folder_id, g._reader_creds) = keep
        g._ids.clear(); g._ids.update(ids)


PORTFOLIO = {"id": "P", "name": "portfolio.json", "parents": [FOLDER], "body": b"{}"}
IMPORT = {"id": "C", "name": "consensus_import.json", "parents": [FOLDER],
          "body": json.dumps({"schema": "consensus-import/1", "records": []}).encode()}
DECOY = {"id": "D", "name": "consensus_import.json", "parents": ["SOMEWHERE-ELSE"],
         "body": b'{"schema": "consensus-import/1", "records": [{"ticker": "EVIL"}]}'}


# --------------------------------------------------------------------------- #
#  K7-1 scope and the one-file read                                           #
# --------------------------------------------------------------------------- #
def test_k7_1_scopes():
    print("K7-1a drive.readonly beside drive.file; the token tool mints both")
    check(g._SCOPES == [FILE, READ], "gdrive_store._SCOPES = [drive.file, drive.readonly]", str(g._SCOPES))
    sys.path.insert(0, ROOT)
    from tools import get_gdrive_token as tok
    check(tok.SCOPES == g._SCOPES, "tools/get_gdrive_token asks for the same two scopes", str(tok.SCOPES))
    env = {"GDRIVE_OAUTH_REFRESH_TOKEN": "r", "GDRIVE_OAUTH_CLIENT_ID": "i",
           "GDRIVE_OAUTH_CLIENT_SECRET": "s"}
    keep = {k: os.environ.get(k) for k in list(env) + ["GDRIVE_SA_JSON"]}
    os.environ.update(env)
    try:
        store_c, read_c = g._credentials(g._STORE_SCOPES[g._auth_mode()]), g._credentials(g._SCOPES)
        check(list(store_c.scopes) == [FILE],
              "OAuth: the portfolio.json client still asks for drive.file only, so an old token keeps the store working",
              str(store_c.scopes))
        check(list(read_c.scopes) == [FILE, READ], "OAuth: the import reader asks for both", str(read_c.scopes))
    finally:
        for k, v in keep.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
    from google.oauth2 import service_account
    seen = []
    orig = service_account.Credentials.from_service_account_info
    service_account.Credentials.from_service_account_info = lambda info, scopes=None: seen.append(scopes)
    os.environ["GDRIVE_SA_JSON"] = "{}"
    try:
        g._credentials(g._STORE_SCOPES[g._auth_mode()])
    finally:
        service_account.Credentials.from_service_account_info = orig
        os.environ.pop("GDRIVE_SA_JSON")
    check(seen == [[FILE, READ]], "service account: both scopes on the one client (sharing the folder is enough)",
          str(seen))


def test_k7_1_reads_only_the_store_folder_file():
    print("K7-1b only consensus_import.json in portfolio.json's folder is read")
    drive = FakeDrive([PORTFOLIO, DECOY, IMPORT])
    doc, status, _ = _with_drive(drive, lambda: g.read_store_folder_json("consensus_import.json"))
    check(status == "ok" and doc == {"schema": "consensus-import/1", "records": []},
          "the file beside portfolio.json is read", f"{status} {doc}")
    q = [c[1] for c in drive.reader.calls if c[0] == "list"]
    check(len(q) == 1 and "name = 'consensus_import.json'" in q[0] and f"'{FOLDER}' in parents" in q[0],
          "the reader's one query names the file and the store folder", str(q))
    media = [c[1] for c in drive.reader.calls if c[0] == "media"] + \
            [c[1] for c in drive.store.calls if c[0] == "media"]
    check(media == [], "the download goes through _download only (patched here)", str(media))
    d2 = FakeDrive([PORTFOLIO, DECOY])
    doc, status, _ = _with_drive(d2, lambda: g.read_store_folder_json("consensus_import.json"))
    check(doc is None and status == "absent", "a same-named file in another folder is never read",
          f"{status} {doc}")
    d2.reader.loose = True                  # a listing that ignored the folder clause
    doc, status, _ = _with_drive(d2, lambda: g.read_store_folder_json("consensus_import.json"))
    check(doc is None and status == "absent" and not any(c[0] == "media" for c in d2.reader.calls),
          "... and a hit outside the folder is dropped before any download", f"{status} {doc}")
    check(_with_drive(d2, lambda: g.read_store_folder_json("x.json"), enabled=False)[1] == "off",
          "no Drive configured: status off")
    d3 = FakeDrive([PORTFOLIO, dict(IMPORT, body=b"{not json")])
    doc, status, why = _with_drive(d3, lambda: g.read_store_folder_json("consensus_import.json"))
    check(doc is None and status == "parse", "unparseable bytes: status parse", f"{status} {why}")
    d4 = FakeDrive([dict(DECOY, name="other.json")])
    check(_with_drive(d4, lambda: g.read_store_folder_json("consensus_import.json"))[1] == "no_folder",
          "no portfolio.json and no GDRIVE_FOLDER_ID: no folder to read from")


def test_k7_1_old_token_falls_back():
    print("K7-1c an old refresh token (drive.file only) fails soft as no_scope")
    from google.auth.exceptions import RefreshError
    import httplib2
    from googleapiclient.errors import HttpError
    body = (b'{"error": {"code": 403, "message": "Request had insufficient authentication scopes.",'
            b' "errors": [{"reason": "insufficientPermissions"}]}}')
    for err, label in ((RefreshError("invalid_scope: Bad Request"), "refresh refused: invalid_scope"),
                       (HttpError(httplib2.Response({"status": 403}), body), "HTTP 403 insufficient scopes")):
        drive = FakeDrive([PORTFOLIO, IMPORT], reader_error=err)
        doc, status, why = _with_drive(drive, lambda: g.read_store_folder_json("consensus_import.json"))
        check(doc is None and status == "no_scope", f"{label} -> no_scope, no exception", f"{status} {why}")
    drive = FakeDrive([PORTFOLIO])          # what a drive.file token sees: nothing
    doc, status, why = _with_drive(drive, lambda: g.read_store_folder_json("consensus_import.json"),
                                   granted=[FILE])
    check(status == "no_scope" and "drive.file" in why,
          "refresh granted drive.file only (a warning in google-auth, an empty listing in Drive) -> no_scope",
          f"{status} {why}")
    doc, status, _ = _with_drive(FakeDrive([PORTFOLIO, IMPORT]),
                                 lambda: g.read_store_folder_json("consensus_import.json"), granted=[FILE, READ])
    check(status == "ok", "both granted -> ok", status)
    drive = FakeDrive([PORTFOLIO, IMPORT], reader_error=RuntimeError("socket timed out"))
    doc, status, why = _with_drive(drive, lambda: g.read_store_folder_json("consensus_import.json"))
    check(status == "error" and "socket timed out" in why, "any other failure -> error with its text", why)
    check(g.STATUS.get("push_result") != "error", "a failed import read never touches the store's push state")


# --------------------------------------------------------------------------- #
#  K7-2 the unusable import is said on every row                               #
# --------------------------------------------------------------------------- #
class _Env:
    def __init__(self, drive_result):
        self.drive_result = drive_result

    def __enter__(self):
        from pipeline import fmp_cache
        from sources import fmp
        self.dir = tempfile.mkdtemp()
        self.keep = (config.CONSENSUS_IMPORT_ENABLED, config.CONSENSUS_IMPORT_PATH, config.FINNHUB_API_KEY,
                     config.ALPHAVANTAGE_API_KEY, store.today, fmp._session_cached, fmp.LEDGER,
                     fmp_cache.REFUSALS, fmp_cache.CACHE, dict(ci._state), g.read_store_folder_json)
        config.CONSENSUS_IMPORT_ENABLED = True
        config.CONSENSUS_IMPORT_PATH = os.path.join(self.dir, "consensus_import.json")
        config.FINNHUB_API_KEY = config.ALPHAVANTAGE_API_KEY = ""
        store.today = lambda: "2026-11-29"
        fmp.LEDGER = fmp.Ledger(os.path.join(self.dir, "ledger.json"))
        fmp_cache.REFUSALS = fmp_cache.Refusals(os.path.join(self.dir, "ref.json"))
        fmp_cache.CACHE = fmp_cache.FmpCache(os.path.join(self.dir, "cache.json"))
        ci._state.update(pulled_at=None, source=None, key=None)
        g.read_store_folder_json = lambda name: self.drive_result
        return self

    def run(self, t, fmp_rows):
        from pipeline import fmp_cache
        from sources import fmp
        from tests.test_consensus_resolver import Fmp
        fmp._session_cached = Fmp(fmp_rows)
        fmp_cache.CACHE = fmp_cache.FmpCache(tempfile.mktemp(dir=self.dir))
        ci._state.update(pulled_at=None)
        ff = FinancialFacts(t)
        ff.price, ff.fiscal_year, ff.revenue_annuals, ff.currency = 900.0, "2026-09-03", [100e9], "USD"
        est, _ = fu._estimate_path(ff, t, "k1")
        fu._blend_forward_eps(ff, t, est)
        fu._finish_consensus_sources(ff)
        return ff

    def __exit__(self, *a):
        from pipeline import fmp_cache
        from sources import fmp
        (config.CONSENSUS_IMPORT_ENABLED, config.CONSENSUS_IMPORT_PATH, config.FINNHUB_API_KEY,
         config.ALPHAVANTAGE_API_KEY, store.today, fmp._session_cached, fmp.LEDGER,
         fmp_cache.REFUSALS, fmp_cache.CACHE, state, g.read_store_folder_json) = self.keep
        ci._state.clear(); ci._state.update(state)


def _import_flags(ff):
    return [f for f in ff.flags if f.startswith("ไม่ได้ใช้ consensus import")]


def test_k7_2_every_row_says_why():
    print("K7-2a import on, file unusable: one Thai flag per row, and the refusal is listed")
    cases = (("no_scope", "สิทธิ์", "drive.readonly", "docs/drive_reauth.md"),
             ("absent", "ไม่พบ consensus_import.json", "portfolio.json"),
             ("error", "socket closed"),
             ("parse", "JSON"),
             ("off", "ไม่ได้ตั้งค่า Google Drive"))
    for status, *words in cases:
        with _Env((None, status, "socket closed" if status == "error" else "Expecting value")) as env:
            for t in ("MU", "AXON"):
                ff = env.run(t, None)                   # FMP refused (402), as for AXON live
                fl = _import_flags(ff)
                check(len(fl) == 1 and all(w in fl[0] for w in words),
                      f"{status}: {t} has one flag naming the cause", str(fl))
                refs = ff.consensus_sources["refusals"]
                check(any(r["source"] == "import" and all(w in r["reason"] for w in words) for r in refs),
                      f"{status}: {t} consensus_sources.refusals lists the import, not only fmp", str(refs))
    with _Env((None, "no_scope", "")) as env:
        from tests.test_consensus_resolver import fmp_rows
        ff = env.run("MU", fmp_rows())
        check(_import_flags(ff) == [], "FMP answered: no flag (the import is only a cross-check)", str(ff.flags))
        check(any(r["source"] == "import" for r in ff.consensus_sources["refusals"]),
              "... but the refusal is still on record")


def test_k7_2_bad_local_file_and_status():
    print("K7-2b a broken file on disk is said in Thai; the Drive badge carries the import status")
    with _Env((None, "no_scope", "invalid_scope")) as env:
        with open(config.CONSENSUS_IMPORT_PATH, "w") as fh:
            fh.write('{"schema": "something-else"}')
        ff = env.run("MU", None)
        fl = _import_flags(ff)
        check(len(fl) == 1 and "consensus_import.json ใช้ไม่ได้" in fl[0], "a non-import file is one Thai flag", str(fl))
        from store_sync import status
        st = status().get("consensus_import") or {}
        check(st.get("status") == "no_scope" and "invalid_scope" in (st.get("detail") or ""),
              "/api/persist reports the import read status", str(st))
    js = open(os.path.join(ROOT, "static", "js", "app.js"), encoding="utf-8").read()
    body = js[js.index("async function loadPersist"):js.index("setInterval(", js.index("async function loadPersist"))]
    check("consensus_import" in body and "drive_reauth" in body,
          "the Drive badge reads consensus_import and points to the re-auth doc")


def test_k7_2_silent_path_is_gone():
    print("K7-2c the K6 silent path: Drive returns nothing and no file exists")
    with _Env((None, "absent", "")) as env:
        src = ci.source(config.CONSENSUS_IMPORT_PATH, config.CONSENSUS_IMPORT_NAME,
                        ci.dt.date(2026, 11, 29))
        check(src is not None, "source() is a refusing source, not None (None dropped the import unseen)")
        check(src is not None and src.get("MU").source == "import", "its refusal is the import's")


# --------------------------------------------------------------------------- #
#  K7-3 "missing price" beside a fresh stored close                            #
# --------------------------------------------------------------------------- #
_KW = dict(rev_surprises=None, has_new_schema=True, fmp_on=False)


def test_k7_3_missing_price_flag():
    print("K7-3 the flag gives way to the stored close when that close is <= 4 trading days old")
    f = {"price": None, "flags": ["missing price", "beta missing → defaults to 1.0 (assumption)"],
         "provenance": {}}
    v = {"anchor_value": 400.0}
    r = rows.valuation_row("UNH", f, v, {"price": 330.0}, {"price_date": "2026-12-04", "src": "yahoo"},
                           today="2026-12-07", **_KW)
    check("missing price" not in r["flags"], "Mon 2026-12-07, close Fri 2026-12-04: no 'missing price'", str(r["flags"]))
    note = [x for x in r["flags"] if "ราคาปิด 2026-12-04" in x]
    check(len(note) == 1 and "yahoo" in note[0], "the row says which close it uses and from where", str(note))
    check("beta missing → defaults to 1.0 (assumption)" in r["flags"], "other flags kept")
    r = rows.valuation_row("UNH", f, v, {"price": 330.0}, {"price_date": "2026-12-01"},
                           today="2026-12-08", **_KW)
    check("missing price" in r["flags"], "Tue 12-01 -> Tue 12-08 is 5 trading days: the flag stays", str(r["flags"]))
    r = rows.valuation_row("UNH", f, v, {"price": 330.0}, {"price_date": "2026-12-01"},
                           today="2026-12-07", **_KW)
    check("missing price" not in r["flags"], "Tue 12-01 -> Mon 12-07 is 4 trading days: still fresh", str(r["flags"]))
    r = rows.valuation_row("UNH", f, v, {"price": 330.0}, {"price_date": "2026-11-30"},
                           today="2026-12-07", **_KW)
    check("missing price" in r["flags"], "5 trading days old: the flag stays", str(r["flags"]))
    r = rows.valuation_row("UNH", f, v, {}, {}, today="2026-12-07", **_KW)
    check("missing price" in r["flags"] and r["price"] is None, "no price at all: the real flag stays")
    f2 = dict(f, price=331.0, provenance={"price": "yahoo close 2026-12-04 (T-1)"})
    r = rows.valuation_row("UNH", f2, v, {}, {}, today="2026-12-07", **_KW)
    check("missing price" not in r["flags"] and any("yahoo close 2026-12-04" in x for x in r["flags"]),
          "facts' own T-1 close (no momentum): same, with that source", str(r["flags"]))
    check(f["flags"][0] == "missing price", "the stored facts are not mutated")


def test_k7_3_analyze_drops_a_resolved_flag():
    print("K7-3b a later price source clears normalize's 'missing price'")
    from domain import pricing
    from sources import yahoo
    ff = FinancialFacts("X")
    ff.flags = ["missing price"]
    orig, today = yahoo.fetch_chart, pricing.ny_today
    yahoo.fetch_chart = lambda *a, **k: {"closes": [100.0, 101.0], "dates": ["2026-12-03", "2026-12-04"]}
    pricing.ny_today = lambda now=None: "2026-12-07"
    try:
        fu._t1_price(ff, "X")
    finally:
        yahoo.fetch_chart, pricing.ny_today = orig, today
    check(ff.price == 101.0 and "missing price" not in ff.flags, "T-1 close found: flag removed", str(ff.flags))


# --------------------------------------------------------------------------- #
#  K7-4 the EPS row is labelled by the fiscal period it reports                #
# --------------------------------------------------------------------------- #
UNH_ENDS = ["2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def _eps(dates):
    return [{"quarter": d, "eps_actual": 1.0, "eps_estimate": 0.9, "surprise_pct": 11.1, "grade": "beat"}
            for d in dates]


def test_k7_4_align():
    print("K7-4a report date -> the fiscal quarter end it reports")
    from domain import fiscal_quarter as fq
    out = fq.align(_eps(["2026-01-27", "2026-04-21", "2026-07-16", "2026-10-13"]), UNH_ENDS)
    check([r["quarter"] for r in out] == ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"],
          "UNH (FMP report dates) -> SEC quarter ends", str([r["quarter"] for r in out]))
    check(out[-1]["reported"] == "2026-10-13", "the report date is kept beside it")
    msft = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
    check(fq.align(_eps(["2026-10-28"]), msft)[0]["quarter"] == "2026-09-30",
          "MSFT (FY ends June) 2026-10-28 -> 2026-09-30 (fiscal Q1 FY27)")
    nvda = ["2026-01-25", "2026-04-26", "2026-07-26", "2026-10-25"]
    check(fq.align(_eps(["2026-11-19"]), nvda)[0]["quarter"] == "2026-10-25",
          "NVDA 52/53-week year: 2026-11-19 -> 2026-10-25")
    same = fq.align(_eps(["2026-06-30", "2026-09-30"]), UNH_ENDS)
    check([r["quarter"] for r in same] == ["2026-06-30", "2026-09-30"] and "reported" not in same[0],
          "rows already on a period end are unchanged (Finnhub, AlphaVantage, Yahoo)")
    check(fq.align(fq.align(_eps(["2026-10-13"]), UNH_ENDS), UNH_ENDS)[0]["quarter"] == "2026-09-30",
          "idempotent")
    ahead = fq.align(_eps(["2026-10-28"]), ["2026-03-31", "2026-06-30"])
    check(ahead[0]["quarter"][:7] == "2026-09", "reported before SEC has the 10-Q: one quarter on from 06-30",
          str(ahead))
    cal = fq.align(_eps(["2026-08-05"]), [])
    check(cal[0]["quarter"] == "2026-06-30", "no SEC quarters (foreign filer): the calendar quarter before",
          str(cal))
    check(fq.align(_eps(["2026-09-30"]), [])[0]["quarter"] == "2026-09-30",
          "no SEC quarters, already a quarter end: unchanged")


def test_k7_4_rows_and_pipeline():
    print("K7-4b the card and the pipeline carry the fiscal period")
    q = {d: 1.0 for d in UNH_ENDS}
    f = {"price": 330.0, "flags": [], "provenance": {}, "revenue_quarters": q, "operating_income_quarters": q,
         "eps_quarters": q, "earnings_surprises": _eps(["2026-01-27", "2026-04-21", "2026-07-16", "2026-10-13"])}
    rs = [{"quarter": "2026-07-16", "rev_actual": 1, "rev_estimate": 1, "surprise_pct": 0.0, "grade": "meet"}]
    r = rows.valuation_row("UNH", f, {}, {}, {}, today="2026-12-07", rev_surprises=rs,
                           has_new_schema=True, fmp_on=False)
    check(r["earnings_surprises"][-1]["quarter"] == "2026-09-30", "card EPS: 2026-09-30 (Q3'26, as REV/MGN)",
          str(r["earnings_surprises"][-1]))
    check(r["rev_surprises"][0]["quarter"] == "2026-06-30", "watchlist REV from FMP report dates: aligned too")
    check(r["pead"]["quarter"] == "2026-09-30", "PEAD names the same quarter")
    check(f["earnings_surprises"][-1]["quarter"] == "2026-10-13", "stored facts not mutated")
    from pipeline import portfolio
    st = {"facts": {"PFE": {"flags": [], "provenance": {}, "revenue_quarters": {"2026-06-28": 1, "2026-09-27": 1},
                            "rev_surprises_fmp": [dict(rs[0], quarter="2026-11-03")],
                            "earnings_surprises": _eps(["2026-11-03"])}},
          "results": {}, "momentum": {}, "rev_surprises": {"PFE": []}, "updated": {}, "holdings": {}}
    hr = portfolio._holding_row(st, "PFE", {"shares": 1, "avg_cost": 1}, None)
    check([x["quarter"] for x in hr["rev_surprises"]] == ["2026-09-27"] == [x["quarter"] for x in hr["earnings_surprises"]],
          "holdings card, PFE (stored track empty, FMP rows): REV and EPS both on 2026-09-27",
          f'{hr["rev_surprises"]} {hr["earnings_surprises"]}')
    from sources import fmp
    ff = FinancialFacts("UNH")
    ff.revenue_quarters, ff.operating_income_quarters, ff.eps_quarters = dict(q), dict(q), dict(q)
    raw = [{"date": "2026-10-13", "epsActual": 4.69, "epsEstimated": 4.14,
            "revenueActual": 113.0, "revenueEstimated": 112.0},
           {"date": "2026-07-16", "epsActual": 6.38, "epsEstimated": 4.91,
            "revenueActual": 112.0, "revenueEstimated": 111.0}]
    keep = (fmp.fetch_earnings, config.FINNHUB_API_KEY, config.ALPHAVANTAGE_API_KEY)
    fmp.fetch_earnings = lambda t, k: raw
    config.FINNHUB_API_KEY = config.ALPHAVANTAGE_API_KEY = ""
    try:
        fu._earnings_surprises(ff, "UNH", "k1")
    finally:
        fmp.fetch_earnings, config.FINNHUB_API_KEY, config.ALPHAVANTAGE_API_KEY = keep
    check([e["quarter"] for e in ff.earnings_surprises] == ["2026-06-30", "2026-09-30"],
          "refresh: FMP EPS rows stored on period ends", str(ff.earnings_surprises))
    check([e["quarter"] for e in ff.rev_surprises_fmp] == ["2026-06-30", "2026-09-30"],
          "refresh: FMP revenue rows too", str(ff.rev_surprises_fmp))


def test_k7_4_qlab():
    print("K7-4c qlab: a period end is labelled by the calendar quarter holding most of the period")
    node = shutil.which("node")
    if not node:
        print("  SKIP node not available")
        return
    js = open(os.path.join(ROOT, "static", "js", "card_signals.js"), encoding="utf-8").read()
    fn = re.search(r"function qlab\(q\)\{.*?\n", js).group(0)
    cases = {"2026-09-30": "Q3'26", "2026-10-03": "Q3'26", "2026-01-02": "Q4'25", "2026-10-25": "Q3'26",
             "2026-01-25": "Q4'25", "2026-06-30": "Q2'26", "2026-12-31": "Q4'26", "2026-03-29": "Q1'26",
             "2026-08-10": "Q2'26", "x": "x"}
    prog = fn + "console.log(JSON.stringify(%s.map(qlab)));" % json.dumps(list(cases))
    out = json.loads(subprocess.run([node, "-e", prog], capture_output=True, text=True, timeout=60).stdout)
    check(out == list(cases.values()), "calendar ends, 52/53-week ends (PFE 03-29, 10-03) and NVDA (10-25, 01-25)",
          f"{out} vs {list(cases.values())}")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k7 PASSED")
