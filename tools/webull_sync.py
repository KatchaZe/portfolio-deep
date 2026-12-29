"""
tools/webull_sync.py — reported quarters of TSM, ASML and NVO from Webull, and analysts'
estimates of every holding and watchlist name from Yahoo, to Google Drive.

Runs on the user's Windows PC, never on Render: a Webull key can also trade, so it stays in
Windows Credential Manager. The app only sees webull_quarterly.json, which this script writes
to Drive with the app's own OAuth client (scope drive.file: only files that client made).

    python webull_sync.py setup     keys + Google consent + first run + Windows schedule
    python webull_sync.py           one run of both (what the schedule calls)
    python webull_sync.py yahoo     the Yahoo part alone

Yahoo refuses Render (429) on most refreshes. The app reads yahoo_consensus.json only then.

No order endpoint is imported or called.
"""
import datetime as dt
import getpass
import json
import logging
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVICE = "portfolio-deep-webull"
FILE_NAME = "webull_quarterly.json"
LOG_FILE = HERE / "webull_sync.log"
TASK_NAME = "Portfolio Webull Sync"
# ticker -> reporting currency. Webull also returns USD rows (ASML), one of them holding EUR
# figures under a USD label (Q1 2026), so only rows in this currency are read.
TICKERS = {"TSM": "TWD", "ASML": "EUR", "NVO": "DKK"}
ROWS = 20                    # Webull's maximum; ASML's come in pairs, one per currency
MIN_QUARTERS = 7             # the TTM and the filed fiscal year it is checked against
GAP_DAYS = (80, 100)
YAHOO_FILE = "yahoo_consensus.json"
YAHOO_MODULES = "defaultKeyStatistics,financialData,earningsTrend,earningsHistory,price"
YAHOO_GAP_S = 2.0            # one name every two seconds, no retry
# what is kept (sources/yahoo_import.KEEP): no price, market cap, beta or share count
YAHOO_KEEP = {"earningsTrend": None, "earningsHistory": None, "defaultKeyStatistics": ("forwardEps",),
              "financialData": ("financialCurrency",), "price": ("currency",)}
SCOPES = ["https://www.googleapis.com/auth/drive.file"]


def log(text):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M} {text}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


# --- Webull rows -> the quarterly-import/1 shape (pure) ----------------------------------
def _by_quarter(rows, currency, what):
    out = {}
    for r in rows or []:
        if r.get("currency") != currency:
            continue
        end = str(r["end_date"])[:10]
        if end in out and out[end] != r:
            raise ValueError(f"{what}: {end} มี 2 ชุดที่ตัวเลขต่างกัน")
        out[end] = r
    return out


def _num(row, *keys):
    """Sum of the keys present, None when none is."""
    vals = [float(row[k]) for k in keys if row.get(k) not in (None, "")]
    return sum(vals) if vals else None


def _debt(b):
    """Total debt, None when the quarter leaves out the current portion: ASML's interim
    balance sheets do, and the long-term part alone would understate it."""
    return _num(b, "total_debt") if b.get("cur_lt_debt_lease") not in (None, "") else None


def convert(ticker, income, balance, cashflow, as_of):
    """One quarterly-import/1 record. Raises ValueError when the quarters cannot be used."""
    ccy = TICKERS[ticker]
    inc, bs, cf = (_by_quarter(rows, ccy, what) for rows, what in
                   ((income, "งบกำไรขาดทุน"), (balance, "งบดุล"), (cashflow, "กระแสเงินสด")))
    ends = sorted(set(inc) & set(bs) & set(cf), reverse=True)
    if ends and ends[0] != max(inc):
        raise ValueError(f"ไตรมาส {max(inc)} ยังมาไม่ครบ 3 งบ")
    run = ends[:1]
    for e in ends[1:]:
        gap = (dt.date.fromisoformat(run[-1]) - dt.date.fromisoformat(e)).days
        if not GAP_DAYS[0] <= gap <= GAP_DAYS[1]:
            break
        run.append(e)
    if len(run) < MIN_QUARTERS:
        raise ValueError(f"มีไตรมาสต่อเนื่องแค่ {len(run)} (ต้องการ {MIN_QUARTERS})")
    quarters = []
    for e in run:
        i, b, c = inc[e], bs[e], cf[e]
        q = {"revenue": _num(i, "total_revenue"), "operating_income": _num(i, "op_income"),
             "net_income": _num(i, "net_income"),
             # Webull's pre-tax line leaves out the share of associates; the filings do not
             "income_before_tax": _num(i, "ebt", "affiliates_equity"),
             "income_tax": _num(i, "income_tax"), "rnd_expense": _num(i, "rnd_exp"),
             "cfo": _num(c, "cfo"), "capex": _num(c, "capex"), "dep_amort": _num(c, "dna"),
             "cash": _num(b, "cash", "cash_equiv"), "short_term_investments": _num(b, "st_invest"),
             "total_debt": _debt(b), "equity": _num(b, "total_sh_equity"),
             "total_assets": _num(b, "total_assets")}
        if not (q["revenue"] or 0) > 0 or q["operating_income"] is None or q["operating_income"] > q["revenue"]:
            raise ValueError(f"{e}: รายได้หรือกำไรจากการดำเนินงานผิดปกติ")
        quarters.append({"period_end": e, **{k: v for k, v in q.items() if v is not None}})
    return {"ticker": ticker, "as_of": as_of, "source": "webull", "currency": ccy,
            "unit": "units", "quarters": quarters}


def merge(new, old_doc):
    """`new` {ticker: record or None}; a ticker that failed keeps its previous record, with
    its own older as_of, so one bad answer never removes good data."""
    old = {r["ticker"]: r for r in (old_doc or {}).get("records", [])}
    records = [new.get(t) or old.get(t) for t in TICKERS]
    return {"schema": "quarterly-import/1", "generated_at": dt.datetime.now(dt.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ"), "records": [r for r in records if r]}


# --- secrets: Windows Credential Manager --------------------------------------------------
def _secret(name):
    import keyring
    v = keyring.get_password(SERVICE, name)
    if not v:
        raise RuntimeError(f"ไม่พบ {name} — รัน: python webull_sync.py setup")
    return v


def _save_secret(name, value):
    import keyring
    keyring.set_password(SERVICE, name, value)


# --- Webull -------------------------------------------------------------------------------
def webull_client():
    from webull.core.client import ApiClient
    from webull.data.data_client import DataClient
    c = ApiClient(_secret("webull_key"), _secret("webull_secret"), "th")
    c.add_endpoint("th", "api.webull.co.th")
    c.set_token_dir(str(HERE / "token"))
    c.set_stream_logger(log_level=logging.CRITICAL)
    c._file_logger_set = True          # the SDK's own log file would hold account data
    return DataClient(c)


def fetch(client, ticker):
    f, out = client.fundamentals, []
    for fn in (f.get_financials_income, f.get_financials_balance_sheet, f.get_financials_cashflow):
        time.sleep(1.1)                # 60 calls a minute
        out.append(fn(ticker, type="QUARTERLY", count=ROWS).json())
    return out


# --- Google Drive -------------------------------------------------------------------------
def drive_service():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    g = json.loads(_secret("google"))
    creds = Credentials(None, refresh_token=g["refresh_token"], client_id=g["client_id"],
                        client_secret=g["client_secret"], scopes=SCOPES,
                        token_uri="https://oauth2.googleapis.com/token")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def upload(svc, data, file_name=FILE_NAME):
    """Update the file, or create it beside portfolio.json (in My Drive when
    that folder refuses). Returns what was done."""
    import io
    from googleapiclient.http import MediaIoBaseUpload
    body = lambda: MediaIoBaseUpload(io.BytesIO(data), mimetype="application/json")   # noqa: E731

    def find(name):
        res = svc.files().list(q=f"name = '{name}' and trashed = false", spaces="drive",
                               orderBy="modifiedTime desc", pageSize=1,
                               fields="files(id, parents)").execute()
        return (res.get("files") or [None])[0]
    mine = find(file_name)
    if mine:
        svc.files().update(fileId=mine["id"], media_body=body()).execute()
        return "อัปเดตไฟล์เดิม"
    store = find("portfolio.json")
    if not store:
        raise RuntimeError("มองไม่เห็น portfolio.json — ต้องใช้ OAuth client ตัวเดียวกับแอปบน Render")
    try:
        svc.files().create(body={"name": file_name, "parents": store.get("parents") or []},
                           media_body=body()).execute()
        return "สร้างไฟล์ใหม่ข้าง portfolio.json"
    except Exception:
        svc.files().create(body={"name": file_name}, media_body=body()).execute()
        return "สร้างไฟล์ใหม่ใน My Drive"


# --- Yahoo --------------------------------------------------------------------------------
class YahooRefused(RuntimeError):
    """429: stop asking, whatever is left."""


def store_tickers(svc):
    """Holdings and watchlist of the app's own portfolio.json on Drive."""
    files = svc.files().list(q="name = 'portfolio.json' and trashed = false", spaces="drive",
                             orderBy="modifiedTime desc", pageSize=1, fields="files(id)").execute().get("files")
    if not files:
        raise RuntimeError("มองไม่เห็น portfolio.json บน Drive")
    s = json.loads(svc.files().get_media(fileId=files[0]["id"]).execute())
    return list(dict.fromkeys([*(s.get("holdings") or {}), *(s.get("watchlist") or [])]))


def yahoo_session():
    """(session, crumb): the cookie and token Yahoo's estimates endpoint asks for."""
    import requests
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0"
    for url in ("https://fc.yahoo.com", "https://finance.yahoo.com"):
        try:
            s.get(url, timeout=10)
        except requests.RequestException:
            pass                      # the cookie may come from either
    r = s.get("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=10)
    crumb = r.text.strip()
    if r.status_code == 429:
        raise YahooRefused("Yahoo ตอบ 429 ตั้งแต่ขอ token")
    if r.status_code != 200 or not crumb or len(crumb) > 64 or "<" in crumb or " " in crumb:
        raise RuntimeError(f"ขอ token จาก Yahoo ไม่ได้ (HTTP {r.status_code})")
    return s, crumb


def yahoo_one(session, crumb, ticker):
    """The kept modules of one name. Raises when Yahoo has no revenue estimate for it."""
    r = session.get(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{ticker}",
                    params={"modules": YAHOO_MODULES, "crumb": crumb}, timeout=20)
    if r.status_code == 429:
        raise YahooRefused("Yahoo ตอบ 429")
    r.raise_for_status()
    res = ((r.json().get("quoteSummary") or {}).get("result") or [{}])[0]
    kept = {m: (res[m] if keys is None else {k: res[m][k] for k in keys if k in res[m]})
            for m, keys in YAHOO_KEEP.items() if isinstance(res.get(m), dict)}
    if not any((tr.get("revenueEstimate") or {}).get("growth") for tr in
               (kept.get("earningsTrend") or {}).get("trend") or [] if tr.get("period") in ("0y", "+1y")):
        raise ValueError("ไม่มีคาดการณ์รายได้")
    return kept


def merge_yahoo(new, old_doc, tickers, as_of):
    """A name not read this time keeps its previous record and date; one no longer in the
    portfolio or watchlist goes."""
    old = (old_doc or {}).get("records") or {}
    recs = {t: {"as_of": as_of, "result": new[t]} if t in new else old[t]
            for t in tickers if t in new or t in old}
    return {"schema": "yahoo-consensus/1", "records": recs, "generated_at":
            dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def run_yahoo():
    """0 when something new was uploaded and Yahoo did not refuse, 1 otherwise."""
    local = HERE / YAHOO_FILE
    old = json.loads(local.read_text(encoding="utf-8")) if local.exists() else None
    svc = drive_service()
    tickers, new, missed, refused = store_tickers(svc), {}, [], None
    try:
        session, crumb = yahoo_session()
        for t in tickers:
            time.sleep(YAHOO_GAP_S)
            try:
                new[t] = yahoo_one(session, crumb, t)
            except YahooRefused:
                raise
            except Exception as e:
                missed.append(f"{t} ({str(e)[:60]})")
    except YahooRefused as e:
        refused = str(e)
        log(f"Yahoo: {refused} หยุดที่ {len(new)}/{len(tickers)} ตัว")
    if missed:
        log("Yahoo: ไม่ได้ " + ", ".join(missed))
    if not new:
        log("Yahoo: ไม่ได้ข้อมูลใหม่ ไม่อัปโหลด")
        return 1
    data = json.dumps(merge_yahoo(new, old, tickers, dt.date.today().isoformat()),
                      ensure_ascii=False).encode("utf-8")
    log(f"Yahoo: ได้ {len(new)}/{len(tickers)} ตัว · Drive: " + upload(svc, data, YAHOO_FILE))
    local.write_bytes(data)
    return 1 if refused else 0


# --- commands -----------------------------------------------------------------------------
def _guarded(part, name):
    try:
        return part()
    except Exception as e:
        log(f"{name}ไม่สำเร็จ: {type(e).__name__}: {str(getattr(e, 'error_msg', None) or e)[:300]}")
        return 1


def run():
    """Both parts; a failure in one never stops the other."""
    return max(_guarded(run_webull, "Webull "), _guarded(run_yahoo, "Yahoo "))


def run_webull():
    """0 when every ticker was read and uploaded, 1 otherwise."""
    local = HERE / FILE_NAME
    old = json.loads(local.read_text(encoding="utf-8")) if local.exists() else None
    client, new = webull_client(), {}
    for t in TICKERS:
        try:
            new[t] = convert(t, *fetch(client, t), dt.date.today().isoformat())
            q = new[t]["quarters"]
            log(f"{t}: {len(q)} ไตรมาส ล่าสุด {q[0]['period_end']}")
        except Exception as e:
            log(f"{t}: ใช้ไม่ได้ ({str(e)[:160]}) เก็บข้อมูลรอบก่อนไว้")
    if not new:
        log("ไม่ได้ข้อมูลใหม่ ไม่อัปโหลด")
        return 1
    data = json.dumps(merge(new, old), ensure_ascii=False, indent=1).encode("utf-8")
    log("Drive: " + upload(drive_service(), data))
    local.write_bytes(data)
    return 0 if len(new) == len(TICKERS) else 1


def _ask_webull_keys():
    env = HERE / "webull.env"
    vals = {}
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"')
    key = vals.get("WEBULL_APP_KEY") or getpass.getpass("Webull App Key: ").strip()
    secret = vals.get("WEBULL_APP_SECRET") or getpass.getpass("Webull App Secret: ").strip()
    _save_secret("webull_key", key)
    _save_secret("webull_secret", secret)
    return env if env.exists() else None


def _ask_google():
    from google_auth_oauthlib.flow import InstalledAppFlow
    print("\nใช้ OAuth client ตัวเดียวกับที่แอปบน Render ใช้ (เวลาวางจะไม่แสดงตัวอักษร)")
    cid = input("Google Client ID: ").strip()
    sec = getpass.getpass("Google Client Secret: ").strip()
    flow = InstalledAppFlow.from_client_config({"installed": {
        "client_id": cid, "client_secret": sec, "redirect_uris": ["http://localhost"],
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token"}}, scopes=SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    if not creds.refresh_token:
        raise RuntimeError("Google ไม่ได้ให้ refresh token ลองรัน setup อีกครั้ง")
    _save_secret("google", json.dumps({"client_id": cid, "client_secret": sec,
                                       "refresh_token": creds.refresh_token}))


def schedule_command(python, script):
    """The PowerShell that registers the task: Wed and Sat 20:00, later the same day or the
    next time the PC is on if missed. Twice a week keeps Webull's token alive (it dies after
    15 days without a call)."""
    q = lambda s: str(s).replace("'", "''")          # noqa: E731
    return (f"$a = New-ScheduledTaskAction -Execute '{q(python)}' -Argument '\"{q(script)}\"' "
            f"-WorkingDirectory '{q(Path(script).parent)}'; "
            "$t = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Wednesday,Saturday -At 20:00; "
            "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries "
            "-DontStopIfGoingOnBatteries -RunOnlyIfNetworkAvailable "
            "-ExecutionTimeLimit (New-TimeSpan -Minutes 15); "
            f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger $t "
            "-Settings $s -Force -ErrorAction Stop | Out-Null")


def setup():
    env = _ask_webull_keys()
    _ask_google()
    print("\nกำลังดึงงบและอัปโหลดรอบแรก (ถ้ามีข้อความในแอป Webull ให้กด Authorize)")
    if run_webull() != 0:
        print("\nรอบแรกยังไม่สำเร็จ จึงยังไม่ตั้งเวลา ส่งข้อความด้านบนให้ Claude ดูได้")
        return 1
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    schedule_command(pythonw, Path(__file__).resolve())], check=True)
    print(f"\nตั้งเวลาแล้ว: '{TASK_NAME}' ทุกวันพุธและเสาร์ 20:00")
    if env and input("key ย้ายไป Windows Credential Manager แล้ว ลบ webull.env เลยไหม (y/n): ").strip().lower() == "y":
        env.unlink()
        print("ลบแล้ว")
    return 0


def main():
    return _guarded({("setup",): setup, ("yahoo",): run_yahoo}.get(tuple(sys.argv[1:]), run), "")


if __name__ == "__main__":
    sys.exit(main())
