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
MAX_AGE_DAYS = 7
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
    one it rejected, is a Refusal that says which."""
    name = "import"

    def __init__(self, path, today, max_age=MAX_AGE_DAYS, loader=None):
        self.path = path
        try:
            if loader:
                doc = loader()
            else:
                with open(path, encoding="utf-8") as fh:
                    doc = json.load(fh)
            self.good, self.bad = parse_file(doc, today, max_age)
            self.file_error = None
        except (OSError, ValueError) as e:
            self.good, self.bad, self.file_error = {}, {}, str(e)[:160]

    def get(self, ticker):
        t = ticker.upper()
        if self.file_error:
            return Refusal(self.name, f"import file unusable: {self.file_error}")
        if t in self.bad:
            return Refusal(self.name, f"rejected: {self.bad[t]}")
        if t not in self.good:
            return Refusal(self.name, "not in the import file")
        return self.good[t]


# --------------------------------------------------------------------------- #
#  The file on Drive                                                           #
# --------------------------------------------------------------------------- #
PULL_MIN_SECS = 600          # a refresh of 41 names reads the file once, not 82 times
_state = {"pulled_at": None, "source": None, "key": None}
_lock = threading.Lock()


def sync_from_drive(path, name, clock=time.time):
    """Copy the Drive file `name` (in the store's folder, where the scheduled task writes
    it) to `path`, at most every PULL_MIN_SECS. Drive's copy wins: the app never writes
    this file. No Drive, or no file there, leaves `path` as it is."""
    with _lock:
        if _state["pulled_at"] is not None and clock() - _state["pulled_at"] < PULL_MIN_SECS:
            return
        _state["pulled_at"] = clock()
    from sources import gdrive_store
    doc = gdrive_store.drive_pull_json(name)
    if doc is None:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    os.replace(tmp, path)


def source(path, name, today, max_age=MAX_AGE_DAYS):
    """The FileImportSource for `today`, or None when no import file exists. Parsed once
    per file version and day."""
    sync_from_drive(path, name)
    try:
        key = (path, os.path.getmtime(path), today, max_age)
    except OSError:
        return None
    with _lock:
        if _state["key"] != key:
            _state["source"], _state["key"] = FileImportSource(path, today, max_age), key
        return _state["source"]


def label(record):
    """'consensus จาก Bigdata (นำเข้า 2026-11-29)': who wrote it and when it was read."""
    src = record.source.split(":", 1)[-1]
    who = "Bigdata" if "bigdata" in src.lower() else src
    return f"consensus จาก {who} (นำเข้า {record.as_of})"
