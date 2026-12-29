"""
consensus_import — analyst consensus written by someone other than this app.

The app on Render cannot reach the MCP connectors (Bigdata.com, Financial Datasets)
that Claude can. A Claude scheduled task, or the user from chat, writes their
consensus to one JSON file (data/cache/consensus_import.json, mirrored on Drive);
this module parses it into ConsensusRecords and refuses anything it cannot trust.

File shape (schema "consensus-import/1"):

  {"schema": "consensus-import/1", "generated_at": "2026-11-29T03:00:00Z",
   "records": [{"ticker": "MU", "as_of": "2026-11-29", "source": "bigdata.com(fmp)",
                "currency": "USD", "unit": "units",
                "years": [{"fy_end": "2027-09-02",
                           "revenue": {"mean": 2.7736e11, "low": ..., "high": ..., "n": 30},
                           "ebit": {...}, "eps": {...}}],
                "price_target": {"mean": ..., "median": ..., "low": ..., "high": ..., "n": 70}}]}

`unit` scales revenue and EBIT ("units", "thousands", "millions", "billions"); it is
required, so a file in millions cannot pass as dollars. EPS and price targets are
per share and never scaled.

Two layers of refusal, each with a reason:
  parse_file      the file on its own: schema, dates, ordering, low <= mean <= high,
                  year-on-year outliers, staleness against `now`.
  check_against_filings
                  the record against the filer: fiscal-year alignment with the last
                  10-K, revenue scale against the filed revenue, forward P/E band.
"""
import datetime as dt
import json
import math
import os
import threading
import time

from sources.consensus_source import (ConsensusRecord, ConsensusYear, Estimate, PriceTarget,
                                      Refusal, future_years)

SCHEMA = "consensus-import/1"
UNIT_SCALE = {"units": 1.0, "thousands": 1e3, "millions": 1e6, "billions": 1e9}
FRESH_DAYS = 9                       # weekly task (Saturday) + one late or failed run (E150)
# An older file still serves, flagged, as long as any last live consensus (lastgood, user
# decision 2026-10-21). Refusing it left Yahoo's two years: ASML's fair value would have
# gone $850 -> $1,523 on 2026-12-29 only because Bigdata.com's credits ran out.
MAX_AGE_DAYS = 30
# Years 3+ alone serve longer, behind Yahoo's fresh years 1-2 (user decision 2026-12-29: no
# free source has them). Not longer than a quarter: the growth analysts gave ASML for 2028
# went 11% (Jan 2026) -> 19% (Jul) -> 24.5% (Dec).
OUTYEAR_MAX_AGE_DAYS = 90
YEAR_GAP_DAYS = (350, 380)           # 52/53-week filers (MU, AAPL) drift a few days
REV_YOY_BAND = (-0.8, 3.0)           # consensus year to year, outside = provider artefact
REV_SCALE_BAND = (0.2, 5.0)          # next-year consensus / last filed revenue
PE_BAND = (2.0, 250.0)               # same band as pipeline.consensus.PE_MIN/PE_MAX


class ImportError_(ValueError):
    """The whole file is unusable (not one record's problem)."""


def _date(s, what):
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        raise ValueError(f"{what} is not a YYYY-MM-DD date: {s!r}")


def _num(x, what):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        raise ValueError(f"{what} is not a finite number: {x!r}")
    return float(x)


def _estimate(node, what, scale, positive=False):
    if node is None:
        return None
    if not isinstance(node, dict) or "mean" not in node:
        raise ValueError(f"{what} needs a mean")
    mean = _num(node["mean"], f"{what}.mean") * scale
    low = _num(node["low"], f"{what}.low") * scale if node.get("low") is not None else None
    high = _num(node["high"], f"{what}.high") * scale if node.get("high") is not None else None
    if positive and mean <= 0:
        raise ValueError(f"{what}.mean must be positive")
    if (low is not None and low > mean) or (high is not None and high < mean):
        raise ValueError(f"{what}: low <= mean <= high fails ({low}, {mean}, {high})")
    n = node.get("n")
    if n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 0):
        raise ValueError(f"{what}.n must be a non-negative integer")
    return Estimate(mean, low, high, n)


def _record(raw, today, max_age):
    t = str(raw.get("ticker") or "").strip().upper()
    if not t:
        raise ValueError("ticker missing")
    as_of = _date(raw.get("as_of"), "as_of")
    age = (today - as_of).days
    if age < 0:
        raise ValueError(f"as_of {as_of} is in the future")
    if age > max_age:
        raise ValueError(f"stale: read {as_of}, {age} days old (limit {max_age})")
    unit = raw.get("unit")
    if unit not in UNIT_SCALE:
        raise ValueError(f"unit must be one of {sorted(UNIT_SCALE)}, got {unit!r}")
    scale = UNIT_SCALE[unit]
    ccy = str(raw.get("currency") or "")
    if len(ccy) != 3 or not ccy.isalpha():
        raise ValueError(f"currency must be an ISO code, got {ccy!r}")
    years = []
    for i, y in enumerate(raw.get("years") or []):
        end = _date(y.get("fy_end"), f"years[{i}].fy_end")
        years.append(ConsensusYear(
            end.isoformat(),
            _estimate(y.get("revenue"), f"{end} revenue", scale, positive=True),
            _estimate(y.get("ebit"), f"{end} ebit", scale),
            _estimate(y.get("eps"), f"{end} eps", 1.0)))
    if not years:
        raise ValueError("no fiscal years")
    years.sort(key=lambda y: y.fy_end)
    for a, b in zip(years, years[1:]):
        gap = (_date(b.fy_end, "") - _date(a.fy_end, "")).days
        if not YEAR_GAP_DAYS[0] <= gap <= YEAR_GAP_DAYS[1]:
            raise ValueError(f"fiscal years {a.fy_end} and {b.fy_end} are {gap} days apart")
        if a.revenue and b.revenue:
            g = b.revenue.mean / a.revenue.mean - 1
            if not REV_YOY_BAND[0] <= g <= REV_YOY_BAND[1]:
                raise ValueError(f"revenue {a.fy_end} -> {b.fy_end} moves {g:+.0%}, an outlier")
    pt = raw.get("price_target")
    target = None
    if pt:
        vals = {k: _num(pt[k], f"price_target.{k}") for k in ("mean", "median", "low", "high")
                if pt.get(k) is not None}
        if "low" in vals and "high" in vals and not vals["low"] <= vals.get("mean", vals["low"]) <= vals["high"]:
            raise ValueError("price_target: low <= mean <= high fails")
        target = PriceTarget(n=pt.get("n"), **vals)
    src = str(raw.get("source") or "unknown")
    return ConsensusRecord(t, as_of.isoformat(), f"import:{src}", ccy.upper(), tuple(years), target)


def parse_file(doc, today, max_age=MAX_AGE_DAYS):
    """({ticker: ConsensusRecord}, {ticker: reason}). Raises ImportError_ when the
    file itself is not a consensus import."""
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise ImportError_(f"not a {SCHEMA} file")
    good, bad = {}, {}
    for i, raw in enumerate(doc.get("records") or []):
        t = str((raw or {}).get("ticker") or f"#{i}").upper()
        if t in good or t in bad:
            bad[t] = "ticker appears twice in the file"
            good.pop(t, None)
            continue
        try:
            good[t] = _record(raw, today, max_age)
        except ValueError as e:
            bad[t] = str(e)
    return good, bad


def check_against_filings(record, latest_fy, latest_revenue=None, price=None,
                          filer_currency="USD"):
    """None when the record lines up with the filer, else the reason it does not."""
    if record.currency != filer_currency:
        return f"currency {record.currency} is not the filer's {filer_currency}"
    fut = future_years(record, latest_fy)
    if not fut:
        return f"no fiscal year after the last reported one ({latest_fy})"
    if latest_fy:
        gap = (_date(fut[0].fy_end, "") - _date(latest_fy, "")).days
        if not YEAR_GAP_DAYS[0] <= gap <= YEAR_GAP_DAYS[1]:
            return (f"first unreported year ends {fut[0].fy_end}, {gap} days after the last "
                    f"10-K year {latest_fy}: fiscal years do not line up")
    if latest_revenue and fut[0].revenue:
        r = fut[0].revenue.mean / latest_revenue
        if not REV_SCALE_BAND[0] <= r <= REV_SCALE_BAND[1]:
            return (f"next-year revenue is {r:,.3g}x the filed revenue: "
                    f"a unit or currency error, not a forecast")
    if price and fut[0].eps and fut[0].eps.mean > 0:
        pe = price / fut[0].eps.mean
        if not PE_BAND[0] <= pe <= PE_BAND[1]:
            return f"next-year EPS implies a {pe:,.1f}x forward P/E: a unit error"
    return None


class FileImportSource:
    """ConsensusSource over a parsed import file. A ticker the file left out, or
    one it rejected, is a Refusal that says which. `file_error` (Thai) is set when the
    whole file is unusable, so the caller can say so once per row (E145)."""
    name = "import"

    def __init__(self, path, today, max_age=MAX_AGE_DAYS, loader=None, unavailable=None,
                 local_note=None):
        self.path = path
        self.good, self.bad, self.file_error = {}, {}, unavailable
        self.local_note = local_note         # Thai: Drive failed, this is the older local copy
        if unavailable:
            return
        try:
            if loader:
                doc = loader()
            else:
                with open(path, encoding="utf-8") as fh:
                    doc = json.load(fh)
            self.good, self.bad = parse_file(doc, today, max_age)
        except (OSError, ValueError) as e:
            self.file_error = f"ไฟล์ consensus_import.json ใช้ไม่ได้: {str(e)[:160]}"

    def get(self, ticker):
        t = ticker.upper()
        if self.file_error:
            return Refusal(self.name, self.file_error)
        if t in self.bad:
            return Refusal(self.name, f"rejected: {self.bad[t]}")
        if t not in self.good:
            return Refusal(self.name, "not in the import file")
        return self.good[t]


# --------------------------------------------------------------------------- #
#  The file on Drive                                                           #
# --------------------------------------------------------------------------- #
PULL_MIN_SECS = 600          # a refresh of 41 names reads the file once, not 82 times
PULL_FAIL_MIN_SECS = 120     # E198: after a failed read ("error") the next refresh reads again
_state = {"pulled_at": None, "source": None, "key": None,
          "drive": {"status": None, "detail": None, "at": None}}
_lock = threading.Lock()
_read_lock = threading.Lock()   # E198: one read at a time; the other workers wait for its result

REAUTH_DOC = "docs/drive_reauth.md"
# Why there is no usable file, by gdrive_store.read_store_folder_json status. Thai, like
# the other row flags; the row flag reads "ไม่ได้ใช้ consensus import: <this>".
_WHY = {
    "off": "ไม่มีไฟล์ consensus_import.json (ไม่ได้ตั้งค่า Google Drive และไม่มีไฟล์ในเครื่อง)",
    "absent": "ไม่พบ consensus_import.json ในโฟลเดอร์ Google Drive เดียวกับ portfolio.json",
    "no_folder": "หาโฟลเดอร์ของ portfolio.json บน Google Drive ไม่เจอ จึงอ่าน consensus_import.json ไม่ได้",
    "no_scope": ("สิทธิ์ Google Drive ไม่พอ: refresh token ยังไม่มี scope drive.readonly จึงอ่าน "
                 f"consensus_import.json ที่ scheduled task เขียนไม่ได้ — ขอ token ใหม่ตาม {REAUTH_DOC}"),
    "error": "อ่าน consensus_import.json จาก Google Drive ไม่ได้: {detail}",
    "parse": "consensus_import.json บน Google Drive ไม่ใช่ JSON ที่อ่านได้: {detail}",
}


def drive_status():
    """The last Drive read of the import file, for /api/persist: {status, detail, at}."""
    return dict(_state["drive"])


def why_unavailable(status, detail=None):
    """The Thai reason no import file is usable, given the last Drive read status."""
    text = _WHY.get(status) or _WHY["off"]
    return text.format(detail=(detail or "")[:120])


def sync_from_drive(path, name, clock=time.time):
    """Copy the Drive file `name` (in the store's folder, where the scheduled task writes
    it) to `path`, at most every PULL_MIN_SECS (PULL_FAIL_MIN_SECS after a failed read).
    Drive's copy wins: the app never writes this file. No Drive, or no file there, leaves
    `path` as it is; the read's status is kept for drive_status() and for the row flag.

    E198 (live 2026-12-11 15:45Z: NVO and ASML kept "ไม่ได้ใช้ consensus import: ...
    store folder: The read operation timed out" on a refresh whose read succeeded): the
    fetch workers run in parallel and the throttle stamp was set BEFORE the read, so every
    worker but the reader went on at once with the previous refresh's failed status and
    flagged its row with it. The read now holds _read_lock, the others wait for it, and
    the stamp and status are written together after the read."""
    with _read_lock:
        with _lock:
            last, st = _state["pulled_at"], (_state["drive"] or {}).get("status")
            gap = PULL_FAIL_MIN_SECS if st == "error" else PULL_MIN_SECS
            if last is not None and clock() - last < gap:
                return
        from sources import gdrive_store
        doc, status, detail = gdrive_store.read_store_folder_json(name)
        if doc is not None:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            os.replace(tmp, path)
        with _lock:
            _state["drive"] = {"status": status, "detail": detail,
                               "at": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(clock()))}
            _state["pulled_at"] = clock()


def source(path, name, today, max_age=MAX_AGE_DAYS):
    """The FileImportSource for `today`. Parsed once per file version and day. With no
    file on disk it is a source that refuses every ticker with the reason (E145): a
    None here once dropped the import without a word on any row."""
    sync_from_drive(path, name)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    d = _state["drive"]
    key = (path, mtime, today, max_age, d.get("status"), d.get("detail"))
    with _lock:
        if _state["key"] != key:
            _state["source"] = (FileImportSource(path, today, max_age,
                                                 local_note=local_copy_note(d.get("status"), d.get("detail"), mtime))
                                if mtime else
                                FileImportSource(path, today, max_age,
                                                 unavailable=why_unavailable(d.get("status"), d.get("detail"))))
            _state["key"] = key
        return _state["source"]


# Drive statuses after which the file on disk is an older copy, not this read's (E153).
# "off" (no Drive configured) is a local file by design; "ok" just wrote it.
_LOCAL_AFTER = ("absent", "no_folder", "no_scope", "error", "parse")


def local_copy_note(status, detail, mtime):
    """The Thai row flag when the Drive read failed and the local copy is used, else None."""
    if status not in _LOCAL_AFTER or not mtime:
        return None
    saved = time.strftime("%Y-%m-%d", time.gmtime(mtime))
    return (f"consensus import ใช้สำเนาในเครื่อง (บันทึก {saved}) เพราะอ่านจาก Google Drive "
            f"ครั้งนี้ไม่ได้: {why_unavailable(status, detail)}")


def label(record):
    """'consensus จาก Bigdata (นำเข้า 2026-11-29)': who wrote it and when it was read."""
    src = record.source.split(":", 1)[-1]
    who = "Bigdata" if "bigdata" in src.lower() else src
    return f"consensus จาก {who} (นำเข้า {record.as_of})"
