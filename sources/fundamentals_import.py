"""
Bigdata.com filed-statement history, imported as a cross-check on SEC (D36, audit 2026-12-13).

The weekly Claude scheduled task that writes consensus_import.json also writes
fundamentals_import.json to the store's Drive folder: per ticker, the last fiscal years'
revenue, operating income, interest expense, total debt, cash and equity as the Bigdata.com
tearsheet reports them (its statements are FMP's, so the useful comparison is against the
SEC filing, not against the app's own FMP reads).

    SEC is primary. A filed fiscal year the import also has is compared field by field; a
    difference above DISAGREE_PCT is flagged on the card and SEC's number stays.
    The import fills only what SEC lacks, labelled: a year SEC does not have yet (a 20-F
    filer between filings) and a debt SEC reads as zero (an IFRS bond tag not mapped).

Schema `fundamentals-import/1`:
    {"schema": "fundamentals-import/1", "generated_at": ISO, "records": [
      {"ticker", "as_of": "YYYY-MM-DD", "source": "bigdata.com(fmp)", "currency": "TWD",
       "unit": "billions", "years": [{"fy_end": "YYYY-MM-DD", "revenue", "operating_income",
       "interest_expense", "total_debt", "cash", "equity"}]}]}
Pure parsing and comparison; the Drive read reuses consensus_import's reader.
"""
import datetime as dt
import json
import os
import threading
import time

SCHEMA = "fundamentals-import/1"
UNIT_SCALE = {"units": 1.0, "thousands": 1e3, "millions": 1e6, "billions": 1e9}
MAX_AGE_DAYS = 100            # filed figures do not age: the quarterly file's limit
DISAGREE_PCT = 2.0            # filed numbers: two sources of the same filing should agree
MATCH_DAYS = 6                # a fiscal-year end matches within a week (52/53-week filers)
FIELDS = ("revenue", "operating_income", "interest_expense", "total_debt", "cash", "equity")
LABEL = {"revenue": "รายได้", "operating_income": "กำไรจากการดำเนินงาน", "interest_expense": "ดอกเบี้ยจ่าย",
         "total_debt": "หนี้รวม", "cash": "เงินสด", "equity": "ส่วนผู้ถือหุ้น"}


def _date(s):
    return dt.date.fromisoformat(str(s)[:10])


def parse(doc, today, max_age=MAX_AGE_DAYS):
    """{ticker: record} of the usable records; a record too old, in no known unit or with
    a malformed year is left out (the reasons in the second value)."""
    out, why = {}, {}
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return out, {"*": "schema is not " + SCHEMA}
    for raw in doc.get("records") or []:
        t = str(raw.get("ticker") or "").upper()
        try:
            age = (today - _date(raw["as_of"])).days
            if age < 0 or age > max_age:
                raise ValueError(f"as_of {raw['as_of']} is {age} days old")
            scale = UNIT_SCALE[raw["unit"]]
            ccy = str(raw["currency"]).upper()
            if len(ccy) != 3:
                raise ValueError("currency")
            years = {}
            for y in raw.get("years") or []:
                end = _date(y["fy_end"]).isoformat()
                years[end] = {k: float(y[k]) * scale for k in FIELDS if y.get(k) is not None}
            if not years or t in out:
                raise ValueError("no years" if not years else "ticker twice")
            out[t] = {"ticker": t, "as_of": raw["as_of"], "source": str(raw.get("source") or "bigdata"),
                      "currency": ccy, "years": years}
        except (KeyError, ValueError, TypeError) as e:
            why[t or "?"] = str(e)[:80]
    return out, why


def _match(date, dates):
    d0 = _date(date)
    best = min(dates, key=lambda d: abs((_date(d) - d0).days), default=None)
    return best if best is not None and abs((_date(best) - d0).days) <= MATCH_DAYS else None


def _pct(a, b):
    return abs(a - b) / abs(b) * 100 if b else (0.0 if not a else 100.0)


def crosscheck(ff, record, fx=None):
    """Compare `record` with the SEC series on `ff`, fill the gaps SEC leaves, and return
    the Thai flag lines. `fx` converts the record's currency to the facts' when they
    share one rate (1.0 for the same currency); None (a foreign filer whose SEC series are
    the filing's own USD translation) reads each year's rate off that year's filing:
    SEC revenue / imported revenue, so levels are compared within one filing and a
    filled debt is translated at its own year's rate. A year SEC lacks uses the latest
    such rate (labelled). Mutates ff's dated series only to ADD a missing year or a
    zero debt."""
    flags, filled, disagree = [], [], []
    oi = {d: v for d, v in (ff.operating_income_annuals_dated or [])}
    rev = {d: v for d, v in (ff.revenue_annuals_dated or [])}
    ic = dict(ff.ic_components_dated or {})
    last_fx = fx
    for end, raw in sorted(record["years"].items()):
        d_rev, d_oi, d_ic = _match(end, rev), _match(end, oi), _match(end, ic)
        rate = fx
        if rate is None and d_rev is not None and rev.get(d_rev) and raw.get("revenue"):
            rate = rev[d_rev] / raw["revenue"]
        rate = rate if rate is not None else last_fx
        if rate is None:
            continue
        last_fx = rate
        y = {k: v * rate for k, v in raw.items()}
        implied = fx is None
        for key, d, sec in (("revenue", d_rev, rev), ("operating_income", d_oi, oi)):
            if implied and key == "revenue":
                continue                  # the rate was read off revenue: it agrees by construction
            if key in y and d is not None and sec.get(d) is not None:
                p = _pct(y[key], sec[d])
                if p > DISAGREE_PCT:
                    disagree.append(f"FY{end[:4]} {LABEL[key]} ต่าง {p:.1f}%")
        if d_ic is not None and isinstance(ic.get(d_ic), dict):
            comp = dict(ic[d_ic])
            for key, ck in (("cash", "cash"), ("equity", "equity"), ("total_debt", "debt")):
                if key not in y or comp.get(ck) is None:
                    continue
                if ck == "debt" and not comp.get(ck) and y[key] > 0:
                    comp["debt"] = y[key]
                    comp["lt_source"] = f"bigdata ({record['source']})"
                    filled.append(f"FY{end[:4]} หนี้รวม (SEC อ่านได้ 0)")
                    continue
                p = _pct(y[key], comp[ck])
                if p > DISAGREE_PCT:
                    disagree.append(f"FY{end[:4]} {LABEL[key]} ต่าง {p:.1f}%")
            ic[d_ic] = comp
        new_year = d_rev is None and d_oi is None and d_ic is None
        # the import has no line for it: capital beside equity stays as the last filed year has it
        beside = next(((ic[d] or {}).get("beside_equity") for d in sorted(ic, reverse=True) if d < end), None)
        if new_year and {"revenue", "operating_income", "equity", "cash"} <= set(y):
            rev[end], oi[end] = y["revenue"], y["operating_income"]
            ic[end] = {"equity": y["equity"], "cash": y["cash"], "debt": y.get("total_debt") or 0,
                       "lt_source": f"bigdata ({record['source']})",
                       **({"beside_equity": beside} if beside else {})}
            filled.append(f"FY{end[:4]} ทั้งปี (SEC ยังไม่มี" + (", แปลงด้วยอัตราจากงบปีก่อน)" if implied else ")"))
    if filled:
        ff.revenue_annuals_dated = sorted(rev.items(), reverse=True)
        ff.operating_income_annuals_dated = sorted(oi.items(), reverse=True)
        ff.ic_components_dated = ic
        ff.provenance["fundamentals_import"] = f"{record['source']} {record['as_of']}"
        flags.append(f"เติมจาก Bigdata ({record['source']}, {record['as_of']}): " + "; ".join(filled))
    if disagree:
        flags.append(f"งบ SEC กับ Bigdata ({record['source']}) ไม่ตรงกันเกิน {DISAGREE_PCT:.0f}% "
                     f"(ใช้ตัวเลข SEC): " + "; ".join(disagree[:6]))
    return flags


# --- the file: Drive copy -> local cache, read at most every PULL_MIN_SECS ---------------
PULL_MIN_SECS = 600
_state = {"at": None, "key": None, "parsed": ({}, {})}
_lock = threading.Lock()


def load(path, name, today, max_age=MAX_AGE_DAYS, clock=time.time):
    """{ticker: record} from the Drive file (cached at `path`); {} when there is none."""
    from sources import gdrive_store
    with _lock:
        if _state["at"] is None or clock() - _state["at"] >= PULL_MIN_SECS:
            doc, status, _ = gdrive_store.read_store_folder_json(name)
            if doc is not None:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(doc, fh)
            _state["at"] = clock()
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return {}
        key = (mtime, today)
        if _state["key"] != key:
            with open(path, encoding="utf-8") as fh:
                _state["parsed"] = parse(json.load(fh), today, max_age)
            _state["key"] = key
        return _state["parsed"][0]
