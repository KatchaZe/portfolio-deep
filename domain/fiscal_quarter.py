"""
fiscal_quarter — which fiscal quarter an earnings-surprise row reports. Pure.

FMP's earnings rows carry the REPORT date (UNH 2026-10-13), while Finnhub, AlphaVantage,
Yahoo, the revenue track and the margin track carry the PERIOD END (2026-09-30). Labelled
by its report date the EPS row read Q4'26 beside Q3'26 for REV and MGN (E147). Every row
is put on the period end of the quarter it reports, taken from the filer's own SEC
quarter ends, so a June fiscal year (MSFT) or a 52/53-week year (NVDA 2026-10-25) lands
on its real quarter.
"""
import datetime as dt

SNAP_DAYS = 7          # a row this close to a known period end IS that period (52/53-week drift)
MAX_REPORT_LAG = 100   # quarter end -> earnings release; 10-K filers report Q4 within ~90 days
QUARTER_DAYS = 91


def _d(s):
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _calendar_end_before(r):
    """The last calendar quarter end strictly before date r."""
    ends = [dt.date(y, m, 30 if m in (6, 9) else 31) for y in (r.year - 1, r.year) for m in (3, 6, 9, 12)]
    return max(e for e in ends if e < r)


def _is_calendar_end(x):
    return (x.month, x.day) in ((3, 31), (6, 30), (9, 30), (12, 31))


def period_end(date, period_ends):
    """(the period end `date` stands for, True when it was moved). `period_ends` are the
    filer's SEC quarter ends (any order, ISO strings). None when `date` is not a date."""
    r = _d(date)
    if r is None:
        return None, False
    ends = sorted(x for x in (_d(p) for p in (period_ends or ())) if x)
    near = [e for e in ends if abs((r - e).days) <= SNAP_DAYS]
    if near:
        e = min(near, key=lambda e: abs((r - e).days))
        return e.isoformat(), e != r
    before = [e for e in ends if e < r]
    if before:
        e = before[-1]
        # released before SEC has this quarter: step on a quarter at a time
        while (r - e).days > MAX_REPORT_LAG and e + dt.timedelta(days=QUARTER_DAYS) < r:
            e = e + dt.timedelta(days=QUARTER_DAYS)
        if (r - e).days <= MAX_REPORT_LAG:
            return e.isoformat(), True
        return r.isoformat(), False
    # no SEC quarters (a foreign filer): a calendar quarter end stays, a report date
    # goes to the calendar quarter before it
    if _is_calendar_end(r):
        return r.isoformat(), False
    return _calendar_end_before(r).isoformat(), True


def align(rows, period_ends):
    """Copies of the surprise rows with `quarter` on the fiscal period end; a moved row
    keeps its original date as `reported`. Two rows landing on one quarter keep the
    later report. Idempotent; never mutates its input."""
    out = {}
    order = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        q, moved = period_end(row.get("quarter"), period_ends)
        new = dict(row)
        if q is not None and moved:
            new["quarter"] = q
            new.setdefault("reported", str(row.get("quarter"))[:10])
        key = new.get("quarter")
        if key in out:
            if str(new.get("reported") or key) >= str(out[key].get("reported") or key):
                out[key] = new
            continue
        out[key] = new
        order.append(key)
    return [out[k] for k in order]


def period_ends_of(facts):
    """The filer's quarter ends from stored facts (dict) or FinancialFacts."""
    get = facts.get if isinstance(facts, dict) else (lambda k: getattr(facts, k, None))
    ends = set()
    for k in ("revenue_quarters", "operating_income_quarters", "eps_quarters"):
        v = get(k)
        if isinstance(v, dict):
            ends.update(v)
    return sorted(ends)
