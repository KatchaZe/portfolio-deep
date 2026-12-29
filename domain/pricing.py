"""Which close the valuation runs on: the last COMPLETED session (the project's T-1 rule).
A live quote or a session's partial daily bar moves through the session; a fair value
tested against it changes by the hour. Before the New York close that is the previous
session's close; from SESSION_DONE on, today's. (Until 2026-12-29 today's bar waited for
midnight in New York, so a morning run in Bangkok, hours after the close, still got the
session before.)

Yahoo stamps a daily bar at the session open (13:30/14:30 UTC), so the UTC date of the
timestamp is the New York trading date. Pure: `today` is injectable."""
import datetime as dt

try:
    from zoneinfo import ZoneInfo
    _NY = ZoneInfo("America/New_York")
except Exception:                     # tzdata missing (bare Windows Python)
    _NY = dt.timezone(dt.timedelta(hours=-5))


def ny_today(now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    return now.astimezone(_NY).strftime("%Y-%m-%d")


# 16:00 close plus half an hour for the closing auction and the delayed feeds. A half day
# (13:00 close) waits for the same time: no holiday calendar, and never a partial bar.
SESSION_DONE = dt.time(16, 30)


def session_cut(now=None):
    """The first date (NY, ISO) whose bar is not a finished session yet."""
    now = now or dt.datetime.now(dt.timezone.utc)
    today = ny_today(now)
    if now.astimezone(_NY).time() < SESSION_DONE:
        return today
    return (dt.date.fromisoformat(today) + dt.timedelta(days=1)).isoformat()


def cut_for(ticker, now=None):
    """session_cut, except a coin (BTC-USD): it trades around the clock and its day ends
    at midnight UTC, so its bar waits for the New York date to pass."""
    return ny_today(now) if str(ticker or "").upper().endswith("-USD") else session_cut(now)


def lags(dates, now=None):
    """True when a series misses the last weekday that should have closed: the source had
    not published it yet, or that day was a holiday (which cannot be told apart here)."""
    cut = session_cut(now)
    day = dt.date.fromisoformat(cut) - dt.timedelta(days=1)
    while day.weekday() > 4:
        day -= dt.timedelta(days=1)
    done = [str(d)[:10] for d in dates or [] if str(d)[:10] < cut]
    return not done or max(done) < day.isoformat()


def completed_bars(closes, dates, today=None, *others):
    """Drop the bars dated `today` (default: session_cut) or later. Returns (closes, dates, *others) cut to
    the same length; series without dates are returned unchanged."""
    if not closes or not dates or len(dates) != len(closes):
        return (closes, dates, *others)
    today = today or session_cut()
    n = len(closes)
    while n and str(dates[n - 1])[:10] >= today:
        n -= 1
    return (closes[:n], dates[:n], *[o[:n] if o is not None else o for o in others])


def t1_close(closes, dates, today=None):
    """(close, date) of the last finished session, else (None, None)."""
    c, d = completed_bars(closes, dates, today)[:2]
    return (float(c[-1]), str(d[-1])[:10]) if c else (None, None)
