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


MIN_REPORT_LAG = 10    # a release this soon after a PROJECTED end reports the quarter before it
N_PROJECTED = 8


def _is_month_end(x):
    return (x + dt.timedelta(days=1)).day == 1


def _month_end_after(e, months=3):
    """The month end `months` after month end e (ORCL 2026-08-31 -> 2026-11-30)."""
    y, m = divmod(e.year * 12 + (e.month - 1) + months + 1, 12)
    return dt.date(y, m + 1, 1) - dt.timedelta(days=1)


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def projected_ends(ends, n=N_PROJECTED):
    """The filer's next `n` quarter ends after its last SEC end, from its own calendar
    (E181, F61): month-end filers (calendar quarters, ORCL's May year) step three month
    ends at a time; a filer
    with a year of history repeats each quarter's length from a year earlier (COST
    12/12/12/16 weeks: Q4 = 05-10 + 112 = 2026-08-30, not 05-10 + 91 = 08-09), a 53-week
    year's extra week dropped (E189);
    with less history, its median quarter gap (QUARTER_DAYS when it has one end)."""
    ends = sorted(set(ends))
    if not ends:
        return []
    if all(_is_month_end(e) for e in ends[-4:]):
        out = [_month_end_after(ends[-1])]
        while len(out) < n:
            out.append(_month_end_after(out[-1]))
        return out
    seq = list(ends)
    if len(seq) >= 5:
        # E189 (K10 verify 3): each quarter repeats the length of the same quarter a year
        # earlier, not a median fiscal-year length (367.5 days after AAPL's 53-week FY23 put
        # every projection 3-4 days late). A 53-week year's extra week is dropped: when
        # the same quarter two years back is a week shorter, that length is used; with one
        # year of history, a 14-week (98-day) quarter counts as 91 days.
        while len(seq) < len(ends) + n:
            k = len(seq)
            last = (seq[k - 4] - seq[k - 5]).days               # the same quarter a year back
            two = (seq[k - 8] - seq[k - 9]).days if k >= 9 else None
            if two is not None and 6 <= last - two <= 8:
                last = two
            elif two is None and 97 <= last <= 99:
                last -= 7
            seq.append(seq[-1] + dt.timedelta(days=last))
        return seq[len(ends):]
    gaps = [(b - a).days for a, b in zip(seq, seq[1:])][-8:]
    step = dt.timedelta(days=round(_median(gaps)) if gaps else QUARTER_DAYS)
    return [ends[-1] + step * (k + 1) for k in range(n)]


def period_end(date, period_ends, report_dated=True):
    """(the period end `date` stands for, True when it was moved). `period_ends` are the
    filer's SEC quarter ends (any order, ISO strings). None when `date` is not a date.
    Quarters SEC has not filed yet are the filer's projected ends (projected_ends: its
    own quarter lengths, E181), not fixed 91-day steps. With `report_dated=False` (Yahoo,
    Finnhub, Alpha Vantage, the SEC-built tracks) a date within SNAP_DAYS of a projected
    end is that period end, released before its 10-Q/10-K, and stays (E156: LLY's Q4 row
    2026-12-31 was read as a report date and overwrote the real Q3; F61: two unfiled
    quarters put the 12-31 row on 09-29, a second Q3). Any other date goes through the
    report-date rule: the latest known or projected end before it, within MAX_REPORT_LAG
    (a projected end only from MIN_REPORT_LAG days on). Finnhub dates a fiscal quarter by
    the calendar quarter end after it (ORCL's 2026-08-31 quarter reads 2026-09-30)."""
    r = _d(date)
    if r is None:
        return None, False
    ends = sorted(x for x in (_d(p) for p in (period_ends or ())) if x)
    near = [e for e in ends if abs((r - e).days) <= SNAP_DAYS]
    if near:
        e = min(near, key=lambda e: abs((r - e).days))
        return e.isoformat(), e != r
    proj = projected_ends(ends)
    if not report_dated and any(abs((r - p).days) <= SNAP_DAYS for p in proj):
        return r.isoformat(), False
    cands = [e for e in ends if e < r] + [p for p in proj if (r - p).days >= MIN_REPORT_LAG]
    if cands:
        e = max(cands)
        if (r - e).days <= MAX_REPORT_LAG:
            return e.isoformat(), True
        return r.isoformat(), False
    # no SEC quarters (a foreign filer): a calendar quarter end stays, a report date
    # goes to the calendar quarter before it
    if _is_calendar_end(r):
        return r.isoformat(), False
    return _calendar_end_before(r).isoformat(), True


def align(rows, period_ends, report_dated=True):
    """Copies of the surprise rows with `quarter` on the fiscal period end; a moved row
    keeps its original date as `reported`. Two rows landing on one quarter keep the
    later report. `report_dated` says the rows carry the REPORT date (FMP); period-end
    rows only snap (E156). A row that already carries `reported` was aligned before and
    stays on its quarter (an FMP row stepped onto a quarter SEC has not filed yet read
    as a report date again on the next pass). Idempotent; never mutates its input."""
    out = {}
    order = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        q, moved = period_end(row.get("quarter"), period_ends,
                              report_dated=report_dated and not row.get("reported"))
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


# --------------------------------------------------------------------------- #
#  Quarter labels (E159, K7b-verify F4)                                        #
# --------------------------------------------------------------------------- #
# The card labelled a period end by chaining from the OLDEST date it showed (qlabMap):
# COST read Q1'26 / Q3'26 when its oldest shown quarter was 2026-05-10, and two ends a
# few days apart shifted every later label by one. A label now depends only on its own
# date and the filer's SEC fiscal-year ends: the quarter's place in its fiscal year
# (quarters before the year end, by days / 91.31) counted back from the calendar quarter
# that holds the year's last 45 days, the rule qlab uses for a single date.
YEAR_DAYS = 365
LABEL_SNAP_DAYS = 10


def _cal_index(d):
    b = d - dt.timedelta(days=45)
    return b.year * 4 + (b.month - 1) // 3


def _year_ends(annual_ends, lo, hi):
    """The filer's fiscal-year ends, extended a year at a time to cover [lo, hi]."""
    ends = sorted({x for x in (_d(a) for a in (annual_ends or ())) if x})
    if not ends:
        return []
    while ends[0] > lo:
        ends.insert(0, ends[0] - dt.timedelta(days=YEAR_DAYS))
    while ends[-1] < hi + dt.timedelta(days=LABEL_SNAP_DAYS):
        ends.append(ends[-1] + dt.timedelta(days=YEAR_DAYS))
    return ends


def quarter_label(date, annual_ends):
    """"Q3'26" for a period end, from its own fiscal quarter; None when `date` is not a
    date or the filer has no dated fiscal-year end (the card then falls back to qlab)."""
    r = _d(date)
    if r is None:
        return None
    ends = _year_ends(annual_ends, r, r)
    fye = next((e for e in ends if e >= r - dt.timedelta(days=LABEL_SNAP_DAYS)), None)
    if fye is None:
        return None
    n = min(3, max(0, round((fye - r).days / 91.31)))
    i = _cal_index(fye) - n
    return f"Q{i % 4 + 1}'{str(i // 4)[2:]}"


def quarter_labels(dates, annual_ends):
    """{period end: label} for every date that has one."""
    out = {}
    for q in dates or ():
        lab = quarter_label(q, annual_ends)
        if lab:
            out[str(q)[:10]] = lab
    return out
