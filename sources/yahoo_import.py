"""
Yahoo's analyst estimates as the user's PC read them, for a refresh Yahoo refuses.

Yahoo answers Render with 429 on most refreshes (2026-12-29: all 25 names), so the fresh
years 1-2 the model wants never arrived. tools/webull_sync.py asks once per name, twice a
week, from the user's PC and writes yahoo_consensus.json to Drive. A live answer always
wins; this file only stands in for a failed one, named with its date in a flag.

Schema `yahoo-consensus/1`:
    {"schema": "yahoo-consensus/1", "generated_at": ISO, "records": {
      "ASML": {"as_of": "YYYY-MM-DD", "result": {quoteSummary modules in KEEP}}}}

Price, market cap, beta and share count are not in it: those move daily and the app has
fresher sources, so a stale one must never fill them.
"""
import datetime as dt
import json
import logging
import os
import threading
import time

from pipeline.lastgood import MAX_AGE_DAYS

log = logging.getLogger("portfolio.yahoo_import")

SCHEMA = "yahoo-consensus/1"
KEEP = {"earningsTrend": None, "earningsHistory": None, "defaultKeyStatistics": ("forwardEps",),
        "financialData": ("financialCurrency",), "price": ("currency",)}
PULL_MIN_SECS = 600
_lock = threading.Lock()
_state = {"at": None, "doc": None}


def trim(result):
    """The modules and fields of KEEP only."""
    return {m: (result[m] if keys is None else {k: result[m][k] for k in keys if k in result[m]})
            for m, keys in KEEP.items() if isinstance(result.get(m), dict)}


def record(doc, ticker, today):
    """(result, as_of) for the ticker, or None: not in the file, unreadable, or older than
    the 30 days any last live consensus serves."""
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None
    rec = (doc.get("records") or {}).get(ticker)
    try:
        as_of = str(rec["as_of"])[:10]
        age = (today - dt.date.fromisoformat(as_of)).days
        result = trim(rec["result"])
    except (KeyError, TypeError, ValueError):
        return None
    return (result, as_of) if 0 <= age <= MAX_AGE_DAYS and result.get("earningsTrend") else None


def _read(name):
    from sources import gdrive_store
    return gdrive_store.read_own_json(name)


def load(path, name, clock=time.time, read=_read):
    """The file from Drive (asked at most every 10 minutes), else the copy kept at `path`."""
    with _lock:
        if _state["at"] is None or clock() - _state["at"] >= PULL_MIN_SECS:
            _state["at"] = clock()
            doc = read(name)
            try:
                if doc is not None:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "w", encoding="utf-8") as fh:
                        json.dump(doc, fh)
                else:
                    with open(path, encoding="utf-8") as fh:
                        doc = json.load(fh)
            except (OSError, ValueError):
                pass
            _state["doc"] = doc
        return _state["doc"]


def stand_in(live, ticker, today, doc_of):
    """`live` (yahoo.fetch_consensus's answer) when it carries a result, else the file's
    record in the same shape plus "_read_on" and "_why"; else `live` unchanged."""
    if (live.get("quoteSummary") or {}).get("result"):
        return live
    try:
        got = record(doc_of(), ticker, today)
    except Exception as e:                      # a Drive problem is not a refresh failure
        log.warning("yahoo import unavailable: %s", e)
        got = None
    if not got:
        return live
    return {"quoteSummary": {"result": [got[0]]}, "_read_on": got[1], "_why": live.get("_error") or "no result"}
