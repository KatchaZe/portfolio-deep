"""test_round_k7b: the findings of the independent K7 verification (E148-E153).

  F-A  the consensus import was checked against the latest QUARTER end (ff.fiscal_year,
       which sec_edgar sets to the TTM/10-Q end), not the last 10-K year, so every record
       of the real file was refused outside the weeks between a 10-K and the next 10-Q.
  F-B  the quarter label (end - 45 days) gave COST two "Q1'26" quarters.
  F-C  the 7-day age limit had no slack against the weekly task.
  F-D  under a service account the portfolio.json client also held drive.readonly.
  F-F  no test had a report date more than 60 days after its period end; a failed Drive
       read that fell back to an old local copy said nothing on the rows.

The real-shape file is the one the scheduled task wrote on 2026-12-05 (34 records: 22 in
billions, 12 in millions, 3-5 years). Filer anchors for the 17 tickers in the K6 store are
the K6 rows (latest period end, last 10-K end, its revenue, price). The other 17 are not in
that store: their 10-K ends are the filers' real fiscal year ends, their latest quarter ends
the next 10-Q (or the 10-K itself), and revenue and price are SYNTHETIC (next-year
consensus / 1.1 and 25x next-year EPS) so only the year alignment is under test there.
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                              # noqa: E402
from domain.facts import FinancialFacts                    # noqa: E402
from pipeline import fundamentals as fu                    # noqa: E402
from pipeline import rows                                  # noqa: E402
from sources import consensus_import as ci                 # noqa: E402
from sources import gdrive_store as g                      # noqa: E402
from tests._harness import check, run_suite                # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL = os.path.join(ROOT, "tests", "fixtures", "consensus_import", "real_shape_2026-12-05.json")
TODAY = dt.date(2026, 12, 7)

# ticker: (latest period end = ff.fiscal_year, last 10-K end, 10-K revenue, price), K6 store
K6 = {
    "ABBV": ("2026-09-30", "2025-12-31", 61160000000, 283.54),
    "AXON": ("2026-09-30", "2025-12-31", 2779536000, 306.98),
    "CELH": ("2026-09-30", "2025-12-31", 2515269000, 30.72),
    "ELV": ("2026-09-30", "2025-12-31", 199125000000, 390.16),
    "GOOGL": ("2026-09-30", "2025-12-31", 402836000000, 272.66),
    "HCA": ("2026-09-30", "2025-12-31", 75600000000, 460.33),
    "LLY": ("2026-09-30", "2025-12-31", 65179000000, 1351.12),
    "MELI": ("2026-09-30", "2025-12-31", 28893000000, 1355.49),
    "MSFT": ("2026-09-30", "2026-06-30", 331839000000, 498.3),
    "NFLX": ("2026-09-30", "2025-12-31", 45183036000, 58.46),
    "NVDA": ("2026-07-26", "2026-01-25", 215938000000, 145.98),
    "ORCL": ("2026-08-31", "2026-05-31", 67357000000, 110.57),
    "PFE": ("2026-09-27", "2025-12-31", 62579000000, 27.54),
    "REGN": ("2026-09-30", "2025-12-31", 14342900000, 923.34),
    "TMDX": ("2026-09-30", "2025-12-31", 605494000, 94.02),
    "TSLA": ("2026-09-30", "2025-12-31", 94827000000, 374.41),
    "UNH": ("2026-09-30", "2025-12-31", 447567000000, 330.48),
}
# not in the K6 store: (latest period end, last 10-K end); revenue and price synthetic
OTHER = {
    "ARM": ("2026-09-30", "2026-03-31"), "AVAV": ("2026-10-31", "2026-04-30"),
    "CEG": ("2026-09-30", "2025-12-31"), "COST": ("2026-11-22", "2026-08-30"),
    "FICO": ("2026-09-30", "2026-09-30"), "INTU": ("2026-10-31", "2026-07-31"),
    "MCD": ("2026-09-30", "2025-12-31"), "MU": ("2026-09-03", "2026-09-03"),
    "NOW": ("2026-09-30", "2025-12-31"), "O": ("2026-09-30", "2025-12-31"),
    "PLTR": ("2026-09-30", "2025-12-31"), "PODD": ("2026-09-30", "2025-12-31"),
    "RMD": ("2026-09-30", "2026-06-30"), "SNDK": ("2026-10-02", "2026-07-03"),
    "SOFI": ("2026-09-30", "2025-12-31"), "STRL": ("2026-09-30", "2025-12-31"),
    "VST": ("2026-09-30", "2025-12-31"),
}


def _source():
    return ci.FileImportSource(REAL, TODAY)


def _facts(t, src):
    ff = FinancialFacts(t)
    if t in K6:
        q, k, rev, price = K6[t]
    else:
        q, k = OTHER[t]
        y1 = src.good[t].years[0]
        rev, price = y1.revenue.mean / 1.1, (y1.eps.mean * 25 if y1.eps and y1.eps.mean > 0 else None)
    ff.fiscal_year, ff.currency, ff.price = q, "USD", price
    ff.revenue_annuals = [rev, rev * 0.9]
    ff.revenue_annuals_dated = [[k, rev], [str(int(k[:4]) - 1) + k[4:], rev * 0.9]]
    return ff


def _run(t, src):
    """_resolve_consensus with FMP refused (no key), then _import_path, as a refresh does."""
    ff = _facts(t, src)
    keep = fu._import_source
    fu._import_source = lambda: src
    try:
        res = fu._resolve_consensus(ff, t, "", None)
        if res.record and res.record.source.startswith("import:"):
            fu._import_path(ff, res.record)
    finally:
        fu._import_source = keep
    return ff, res


def _not_used(ff):
    return [f for f in ff.flags if "consensus import not used" in f or "ไม่ได้ใช้ consensus import" in f]


# --------------------------------------------------------------------------- #
#  F-A the import is aligned on the last 10-K, not the latest quarter         #
# --------------------------------------------------------------------------- #
def test_fa_last_annual_end():
    print("F-A1 FinancialFacts.last_annual_end: the 10-K year end, not the latest period end")
    ff = FinancialFacts("LLY")
    ff.fiscal_year = "2026-09-30"
    ff.revenue_annuals_dated = [["2024-12-31", 45e9], ["2025-12-31", 65e9]]
    check(ff.last_annual_end == "2025-12-31", "newest dated annual (unsorted input)", str(ff.last_annual_end))
    ff.revenue_annuals_dated = []
    check(ff.last_annual_end == "2026-09-30", "no dated annuals: falls back to fiscal_year", str(ff.last_annual_end))
    src = open(os.path.join(ROOT, "domain", "facts.py"), encoding="utf-8").read()
    check("latest annual period end" not in src and "NOT the last 10-K year" in src,
          "facts.py no longer documents fiscal_year as the latest annual period end")


def test_fa_quarter_end_differs_from_10k():
    print("F-A2 LLY, MSFT, ORCL, NVDA, COST: latest quarter end != 10-K end, the import is used")
    src = _source()
    want = {"LLY": ("2026-12-31", 5), "MSFT": ("2027-06-30", 5), "ORCL": ("2027-05-31", 5),
            "NVDA": ("2027-01-25", 5), "COST": ("2027-08-30", 5)}
    for t, (y1, n) in want.items():
        ff, res = _run(t, src)
        rec = res.record
        check(rec is not None and rec.source.startswith("import:"),
              f"{t}: the import record is chosen (fiscal_year {ff.fiscal_year}, 10-K {ff.revenue_annuals_dated[0][0]})",
              str([(r.source, r.reason) for r in res.refusals]))
        check(_not_used(ff) == [], f"{t}: no 'consensus import not used' flag", str(_not_used(ff)))
        path = ff.rev_growth_path or []
        check(len(path) == n and ff.provenance.get("rev_growth_path", "").startswith("import:"),
              f"{t}: {n}-year revenue path from the import", f"{len(path)} {ff.provenance.get('rev_growth_path')}")
        if rec and path:
            first = next(y for y in rec.years if y.fy_end == y1)
            exp = round(first.revenue.mean / ff.revenue_annuals[0] - 1, 4)
            check(path[0][0] == exp, f"{t}: year 1 ({y1}) grows from the 10-K revenue", f"{path[0][0]} vs {exp}")
        check(ff.consensus_sources["chosen"] == "import:bigdata.com(fmp)", f"{t}: consensus_sources.chosen set")


def test_fa_a_real_misalignment_is_still_refused():
    print("F-A3 a record a year off the 10-K is still refused, with the 10-K year in the reason")
    src = _source()
    ff = _facts("LLY", src)
    ff.revenue_annuals_dated = [["2024-12-31", ff.revenue_annuals[0]]]      # 10-K a year older
    keep = fu._import_source
    fu._import_source = lambda: src
    try:
        res = fu._resolve_consensus(ff, "LLY", "", None)
    finally:
        fu._import_source = keep
    fl = _not_used(ff)
    check(res.record is None and len(fl) == 1 and "2024-12-31" in fl[0] and "do not line up" in fl[0],
          "LLY with a 2024 10-K: refused, the reason names 2024-12-31", str(fl))


def test_fa_real_shape_file_34_of_34():
    print("F-A4 the real-shape file: 34 records (22 billions, 12 millions, 3-5 years) all pass")
    raw = json.load(open(REAL, encoding="utf-8"))["records"]
    units = [r["unit"] for r in raw]
    lens = sorted({len(r["years"]) for r in raw})
    check(len(raw) == 34 and units.count("billions") == 22 and units.count("millions") == 12 and lens == [3, 4, 5],
          "fixture has the real file's shape", f"{len(raw)} {units.count('billions')} {units.count('millions')} {lens}")
    src = _source()
    check(len(src.good) == 34 and not src.bad and not src.file_error, "parse_file: 34/34", str(src.bad))
    check(set(src.good) == set(K6) | set(OTHER), "every record has a filer anchor here")
    bad = {}
    for t in sorted(src.good):
        ff, res = _run(t, src)
        if not (res.record and res.record.source.startswith("import:")) or _not_used(ff):
            bad[t] = [(r.source, r.reason) for r in res.refusals if r.source.startswith("import")]
    check(not bad, "34/34 pass check_against_filings and fill the path (17 on K6 rows)", str(bad)[:600])


def test_fa_other_last_10k_callers_agree():
    print("F-A5 FMP, Yahoo and Alpha Vantage paths take the same 10-K anchor and give the same years")
    from sources import alphavantage, fmp, yahoo
    calls = []
    keep = (fmp.parse_estimate_path, yahoo.parse_revenue_path, alphavantage.parse_estimate_path)
    fmp.parse_estimate_path = lambda est, fy=None, latest_revenue=None: calls.append(("fmp", fy)) or {}
    try:
        ff = _facts("LLY", _source())
        from pipeline import fmp_cache
        kc = fmp_cache.CACHE.get
        fmp_cache.CACHE.get = lambda *a, **k: type("U", (), {"data": [], "hit": True, "source": "t"})()
        try:
            fu._estimate_path(ff, "LLY", "k1")
        finally:
            fmp_cache.CACHE.get = kc
    finally:
        fmp.parse_estimate_path, yahoo.parse_revenue_path, alphavantage.parse_estimate_path = keep
    check(("fmp", "2025-12-31") in calls, "the FMP path is cut at the 10-K end", str(calls))
    body = open(os.path.join(ROOT, "pipeline", "normalize.py"), encoding="utf-8").read()
    check("parse_revenue_path(yahoo_qs, ff.last_annual_end)" in body, "Yahoo's path too (normalize)")
    body = open(os.path.join(ROOT, "pipeline", "fundamentals.py"), encoding="utf-8").read()
    check("ff.fiscal_year" not in body[body.index("def _estimate_path"):body.index("def _last_good_path")],
          "no consensus helper in fundamentals reads fiscal_year as the 10-K year")
    rows_ = [{"date": d, "revenueAvg": v, "numAnalystsRevenue": 20} for d, v in
             (("2025-12-31", 65e9), ("2026-12-31", 90e9), ("2027-12-31", 110e9))]
    a = fmp.parse_estimate_path(rows_, "2025-12-31", latest_revenue=65e9)
    b = fmp.parse_estimate_path(rows_, "2026-09-30", latest_revenue=65e9)
    check(a == b and a.get("rev_growth_path"), "FMP: a filter on dates, the same years from either anchor",
          f"{a} vs {b}")


# --------------------------------------------------------------------------- #
#  F-B quarter labels: distinct and ordered within a filer                    #
# --------------------------------------------------------------------------- #
def _node(prog):
    node = shutil.which("node")
    if not node:
        return None
    js = open(os.path.join(ROOT, "static", "js", "card_signals.js"), encoding="utf-8").read()
    fns = "".join(re.search(r"function %s\(.*?\n" % n, js).group(0) for n in ("qlab", "qlabMap", "qlabsOf"))
    out = subprocess.run([node, "-e", fns + prog], capture_output=True, text=True, timeout=60)
    return json.loads(out.stdout) if out.stdout else out.stderr


SERIES = {
    "COST": (["2024-11-24", "2025-02-16", "2025-05-11", "2025-08-31", "2025-11-23", "2026-02-15",
              "2026-05-10", "2026-08-30"],
             ["Q4'24", "Q1'25", "Q2'25", "Q3'25", "Q4'25", "Q1'26", "Q2'26", "Q3'26"]),
    "NVDA": (["2025-04-27", "2025-07-27", "2025-10-26", "2026-01-25", "2026-04-26", "2026-07-26", "2026-10-25"],
             ["Q1'25", "Q2'25", "Q3'25", "Q4'25", "Q1'26", "Q2'26", "Q3'26"]),
    "MU": (["2025-08-28", "2025-11-27", "2026-02-26", "2026-05-28", "2026-09-03"],
           ["Q3'25", "Q4'25", "Q1'26", "Q2'26", "Q3'26"]),
    "AAPL": (["2025-09-27", "2025-12-27", "2026-03-28", "2026-06-27", "2026-09-26"],
             ["Q3'25", "Q4'25", "Q1'26", "Q2'26", "Q3'26"]),
    "UNH": (["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"],
            ["Q3'25", "Q4'25", "Q1'26", "Q2'26", "Q3'26"]),
}


def test_fb_labels_unique_and_ordered():
    print("F-B1 qlabMap: one label per quarter, in order, for 52/53-week and calendar filers")
    prog = "const S=%s;const o={};for(const k in S){const m=qlabMap(S[k]);o[k]=S[k].map(q=>m[q]);}" \
           "console.log(JSON.stringify(o));" % json.dumps({k: v[0] for k, v in SERIES.items()})
    out = _node(prog)
    if out is None:
        print("  SKIP node not available")
        return
    for t, (ends, want) in SERIES.items():
        got = out.get(t) if isinstance(out, dict) else out
        check(got == want, f"{t}: {want[0]} .. {want[-1]}", str(got))
        check(isinstance(got, list) and len(set(got)) == len(got), f"{t}: no label twice")
    out = _node("const m=qlabMap(%s);console.log(JSON.stringify([m['2026-05-10'],m['2026-08-30']]));"
                % json.dumps(["2026-05-10", "2026-02-15", "2026-08-30", "2026-05-10", "x"]))
    check(out == ["Q2'26", "Q3'26"], "COST unsorted, with a repeat and junk: same labels", str(out))
    out = _node("const m=qlabMap(%s);console.log(JSON.stringify(m['2026-05-10']));"
                % json.dumps(["2025-11-23", "2026-05-10"]))
    check(out == "Q2'26", "COST with Feb 15 missing: May 10 still Q2'26 (two quarters on)", str(out))


def test_fb_eps_rev_mgn_pair():
    print("F-B2 EPS, REV and MGN of one COST card carry the same label for the same quarter")
    ends = SERIES["COST"][0][-5:]
    q = {d: 60e9 for d in ends}
    oi = {d: 2e9 for d in ends}
    eps = [{"quarter": r, "eps_actual": 4.0, "eps_estimate": 3.9, "surprise_pct": 2.5, "grade": "beat"}
           for r in ("2025-12-11", "2026-03-05", "2026-05-28", "2026-09-24")]
    rs = [{"quarter": r, "rev_actual": 1, "rev_estimate": 1, "surprise_pct": 0.0, "grade": "meet"}
          for r in ("2026-03-05", "2026-05-28", "2026-09-24")]
    f = {"price": 900.0, "flags": [], "provenance": {}, "revenue_quarters": q, "operating_income_quarters": oi,
         "eps_quarters": {d: 4.0 for d in ends}, "earnings_surprises": eps}
    r = rows.valuation_row("COST", f, {}, {}, {}, today="2026-12-07", rev_surprises=rs,
                           has_new_schema=True, fmp_on=False)
    sub = {k: r[k] for k in ("earnings_surprises", "rev_surprises", "margin_trend")}
    out = _node("const x=%s;const L=qlabsOf(x);console.log(JSON.stringify(['earnings_surprises','rev_surprises',"
                "'margin_trend'].map(k=>x[k].map(e=>[e.quarter,L(e.quarter)]))));" % json.dumps(sub))
    if out is None:
        print("  SKIP node not available")
        return
    eps_l, rev_l, mgn_l = out
    lab = {}
    clash = [(d, l) for series in out for d, l in series if lab.setdefault(d, l) != l]
    check(not clash, "one date, one label across the three rows", str(clash))
    check([l for _, l in eps_l] == ["Q4'25", "Q1'26", "Q2'26", "Q3'26"], "EPS: Q4'25 Q1'26 Q2'26 Q3'26", str(eps_l))
    check(eps_l[-1] == rev_l[-1] == mgn_l[-1], "the latest EPS, REV and MGN are the same quarter and label",
          f"{eps_l[-1]} {rev_l[-1]} {mgn_l[-1]}")
    js = open(os.path.join(ROOT, "static", "js", "card_signals.js"), encoding="utf-8").read() + \
        open(os.path.join(ROOT, "static", "js", "card.js"), encoding="utf-8").read()
    check("qlab(e.quarter)" not in js and "qlab(last.quarter)" not in js,
          "the card and the earn drawer label through the per-filer map")


# --------------------------------------------------------------------------- #
#  F-C age limit                                                              #
# --------------------------------------------------------------------------- #
def test_fc_age_limit_has_slack():
    print("F-C the import may be 9 days old: one late weekly run still leaves a day")
    check(config.CONSENSUS_IMPORT_MAX_AGE_DAYS == 9 == ci.MAX_AGE_DAYS, "config and module both 9",
          f"{config.CONSENSUS_IMPORT_MAX_AGE_DAYS} {ci.MAX_AGE_DAYS}")
    doc = json.load(open(REAL, encoding="utf-8"))
    good, bad = ci.parse_file(doc, dt.date(2026, 12, 14))            # 9 days after 12-05
    check(len(good) == 34 and not bad, "as_of 2026-12-05 read on 2026-12-14 (Sunday after a missed Saturday): fresh")
    good, bad = ci.parse_file(doc, dt.date(2026, 12, 15))
    check(not good and len(bad) == 34 and all("stale" in v for v in bad.values()), "10 days: stale")
    schema = open(os.path.join(ROOT, "docs", "consensus_import_schema.md"), encoding="utf-8").read()
    check("no more than 9 days old" in schema, "schema doc says 9 days")


# --------------------------------------------------------------------------- #
#  F-D the store client is drive.file in both modes                           #
# --------------------------------------------------------------------------- #
def test_fd_service_account_store_is_drive_file_only():
    print("F-D service account: portfolio.json client drive.file, import reader file+readonly")
    from google.oauth2 import service_account
    seen = []
    orig = service_account.Credentials.from_service_account_info
    service_account.Credentials.from_service_account_info = lambda info, scopes=None: seen.append(scopes) or object()
    keep_env = {k: os.environ.pop(k, None) for k in ("GDRIVE_OAUTH_REFRESH_TOKEN", "GDRIVE_OAUTH_CLIENT_ID",
                                                    "GDRIVE_OAUTH_CLIENT_SECRET", "GDRIVE_SA_JSON")}
    os.environ["GDRIVE_SA_JSON"] = "{}"
    keep = (g._service, g._reader, g._reader_creds, g._build)
    g._service = g._reader = None
    g._build = lambda creds: creds
    try:
        g._client()
        g._reader_client()
    finally:
        service_account.Credentials.from_service_account_info = orig
        g._service, g._reader, g._reader_creds, g._build = keep
        os.environ.pop("GDRIVE_SA_JSON", None)
        for k, v in keep_env.items():
            if v is not None:
                os.environ[k] = v
    check(seen == [[g.SCOPE_FILE], [g.SCOPE_FILE, g.SCOPE_READ]],
          "store client [drive.file]; reader [drive.file, drive.readonly]", str(seen))


# --------------------------------------------------------------------------- #
#  F-F report lag and the local fallback                                      #
# --------------------------------------------------------------------------- #
def test_ff_report_lag_over_60_days():
    print("F-F1 a Q4 reported 69 days after the year end still lands on that year end")
    from domain import fiscal_quarter as fq
    rows_ = [{"quarter": "2026-03-10", "eps_actual": 1.0, "eps_estimate": 0.9, "surprise_pct": 11.1, "grade": "beat"}]
    out = fq.align(rows_, ["2025-06-30", "2025-09-30", "2025-12-31"])
    check(out[0]["quarter"] == "2025-12-31" and out[0].get("reported") == "2026-03-10",
          "2026-03-10 -> 2025-12-31 (lag 69 days, within MAX_REPORT_LAG)", str(out))
    out = fq.align([dict(rows_[0], quarter="2026-04-15")], ["2025-09-30", "2025-12-31"])
    check(out[0]["quarter"] != "2025-12-31",
          "105 days after 12-31 (past MAX_REPORT_LAG): not put on that year end", str(out))


def test_ff_local_copy_after_a_failed_drive_read():
    print("F-F2 Drive read failed, an older local copy used: every row that used it says so")
    d = tempfile.mkdtemp()
    path = os.path.join(d, "consensus_import.json")
    shutil.copy(REAL, path)
    os.utime(path, (1764900000, 1764900000))                           # 2025-12-05 UTC, a stale mtime
    keep = (g.read_store_folder_json, dict(ci._state), fu._import_source)
    try:
        for status, detail, flagged in (("error", "socket timed out", True), ("no_scope", "", True),
                                        ("ok", "", False), ("off", "", False)):
            ci._state.update(pulled_at=None, source=None, key=None)
            g.read_store_folder_json = lambda name, s=status, dd=detail: (None if s != "ok" else
                                                                         json.load(open(REAL)), s, dd)
            src = ci.source(path, "consensus_import.json", TODAY)
            fu._import_source = lambda: src
            ff = _facts("LLY", src)
            res = fu._resolve_consensus(ff, "LLY", "", None)
            note = [f for f in ff.flags if "สำเนาในเครื่อง" in f]
            check(res.record is not None, f"{status}: the local copy is still used")
            check(bool(note) == flagged and (not flagged or "Google Drive" in note[0]),
                  f"{status}: local-copy flag {'present' if flagged else 'absent'}", str(ff.flags))
            if flagged and status == "error":
                check("socket timed out" in note[0], "the flag carries the Drive error", note[0])
    finally:
        g.read_store_folder_json, state, fu._import_source = keep
        ci._state.clear(); ci._state.update(state)


if __name__ == "__main__":
    run_suite(globals(), "ALL test_round_k7b PASSED")
