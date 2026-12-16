"""
Bigdata.com quarterly statements for foreign filers, imported from Drive (2026-12-16).

A 20-F/40-F filer's SEC base is its last annual report: its quarters arrive as 6-K with
no XBRL. Alpha Vantage's quarterly statements filled that gap, but its free 25 calls a
day were spent before the statements on 2026-12-14 and -15 (ASML, NVO and TSM fell back
to a 12-month-old base). The weekly Claude scheduled task that writes consensus_import.json
now also writes quarterly_import.json: per non-US ticker, the last 8 quarters as the
Bigdata.com tearsheet reports them (its statements are FMP's). This file is the primary
quarterly source; Alpha Vantage is the fallback and, when its cache has the same quarter,
the cross-check.

Schema `quarterly-import/1`:
    {"schema": "quarterly-import/1", "generated_at": ISO, "records": [
      {"ticker", "as_of": "YYYY-MM-DD", "source": "bigdata.com(fmp)", "currency": "EUR",
       "unit": "millions", "quarters": [{"period_end": "YYYY-MM-DD", <FIELDS>...}]}]}

`to_av_shape` turns a record into the three dicts alphavantage.parse_quarters returns, so
pipeline.quarterly.build calibrates and applies it exactly as it does Alpha Vantage's.
"""
import datetime as dt
import json
import os
import threading
import time

SCHEMA = "quarterly-import/1"
UNIT_SCALE = {"units": 1.0, "thousands": 1e3, "millions": 1e6, "billions": 1e9}
FRESH_DAYS = 9          # a weekly file; older still serves (STALE_MAX_DAYS), flagged
STALE_MAX_DAYS = 100    # one quarter plus the reporting lag (user decision 2026-12-16)

# import field -> (statement, Alpha Vantage field)
FIELDS = {
    "revenue": ("inc", "totalRevenue"), "operating_income": ("inc", "operatingIncome"),
    "net_income": ("inc", "netIncome"), "income_before_tax": ("inc", "incomeBeforeTax"),
    "income_tax": ("inc", "incomeTaxExpense"), "interest_expense": ("inc", "interestExpense"),
    "rnd_expense": ("inc", "researchAndDevelopment"),
    "cfo": ("cf", "operatingCashflow"), "capex": ("cf", "capitalExpenditures"),
    "dep_amort": ("cf", "depreciationDepletionAndAmortization"),
    "cash": ("bs", "cashAndCashEquivalentsAtCarryingValue"),
    "short_term_investments": ("bs", "shortTermInvestments"),
    "total_debt": ("bs", "shortLongTermDebtTotal"), "long_term_debt": ("bs", "longTermDebt"),
    "short_term_debt": ("bs", "shortTermDebt"), "equity": ("bs", "totalShareholderEquity"),
    "total_assets": ("bs", "totalAssets"),
}


def _date(s):
    return dt.date.fromisoformat(str(s)[:10])


def parse(doc, today, max_age=STALE_MAX_DAYS):
    """({ticker: record}, {ticker: reason}). A record keeps its age in `age_days`."""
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
            quarters = {}
            for q in raw.get("quarters") or []:
                end = _date(q["period_end"]).isoformat()
                if end in quarters:
                    raise ValueError(f"period {end} twice")
                row = {}
                for k in FIELDS:
                    v = q.get(k)
                    if isinstance(v, bool) or (v is not None and not isinstance(v, (int, float))):
                        raise ValueError(f"{end} {k} is not a number")
                    if v is not None:
                        row[k] = float(v) * scale
                if not (row.get("revenue") or 0) > 0:
                    raise ValueError(f"{end} has no revenue")
                quarters[end] = row
            if len(quarters) < 4:
                raise ValueError("fewer than 4 quarters")
            if t in out:
                raise ValueError("ticker twice")
            out[t] = {"ticker": t, "as_of": raw["as_of"], "age_days": age, "currency": ccy,
                      "source": str(raw.get("source") or "bigdata.com"), "quarters": quarters}
        except (KeyError, TypeError, ValueError) as e:
            why[t or "?"] = str(e)
            out.pop(t, None)
    return out, why


def to_av_shape(record):
    """(inc, bs, cf): {period_end: {Alpha Vantage field: value, 'currency': ccy}}."""
    shaped = {"inc": {}, "bs": {}, "cf": {}}
    for end, row in record["quarters"].items():
        for name, (stmt, key) in FIELDS.items():
            if name in row:
                v = row[name]
                if name in ("capex", "interest_expense"):
                    v = abs(v)
                shaped[stmt].setdefault(end, {"currency": record["currency"]})[key] = v
    return shaped["inc"], shaped["bs"], shaped["cf"]


def ttm(record, field):
    """Sum of the newest four quarters' `field`, or None (cross-check E)."""
    q = sorted(record["quarters"].items(), reverse=True)[:4]
    vals = [r.get(field) for _, r in q]
    return None if len(vals) < 4 or any(v is None for v in vals) else sum(vals)


PULL_MIN_SECS = 600
_lock = threading.Lock()
_state = {"at": None, "key": None, "parsed": ({}, {})}


def load(path, name, today, clock=time.time):
    """{ticker: record} from the Drive file (cached at `path`); {} when there is none.
    Same pattern as fundamentals_import.load."""
    from sources import gdrive_store
    with _lock:
        if _state["at"] is None or clock() - _state["at"] >= PULL_MIN_SECS:
            try:
                doc, _status, _ = gdrive_store.read_store_folder_json(name)
            except Exception:
                doc = None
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
                _state["parsed"] = parse(json.load(fh), today)
            _state["key"] = key
        return _state["parsed"][0]
