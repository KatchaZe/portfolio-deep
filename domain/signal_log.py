"""
What the app said about each holding over time, so its advice can be judged after 3, 6 and
12 months. A row is written when any signal changes and at the first run of each month;
`seen` is the last close on which the row still held. The first row of each month is an
observation: `out` holds its total return after 3, 6 and 12 months less SPY's. Pure: no I/O.

Row: d (close date), px, spy (closes that day, not adjusted), build, rating, action, biz and
passed (domain/checklist.py), gate, mom, rank, stage, seen.
"""
import bisect
import datetime as dt
import statistics

SIGNALS = ("rating", "action", "biz", "passed", "gate", "mom", "rank", "stage")
MAX_ROWS = 600
HORIZONS = {"m3": 91, "m6": 182, "m12": 365}        # calendar days
MAX_GAP = 7                                         # a close older than this is not that day's
GROUPS = (("Checklist: ธุรกิจแข็งแรง", "biz", ("strong",)), ("Checklist: ธุรกิจกลาง", "biz", ("middle",)),
          ("Checklist: ธุรกิจอ่อน", "biz", ("weak",)), ("ราคา: ซื้อเพิ่มได้", "gate", ("ok",)),
          ("ราคา: ถือได้ แต่ยังไม่ควรซื้อเพิ่ม", "gate", ("hold",)), ("ราคา: แพงเกินด่าน", "gate", ("expensive",)),
          ("Action เดิม: BUY หรือ ACCUMULATE", "action", ("BUY", "ACCUMULATE")),
          ("Action เดิม: REDUCE", "action", ("REDUCE",)), ("Rank: Top", "rank", ("Top",)),
          ("Stage 2", "stage", (2,)))


def _same(a, b):
    return all(a.get(k) == b.get(k) for k in SIGNALS)


def record(history, row, max_rows=MAX_ROWS):
    """history + row, oldest first, as a new list. Re-running a close replaces its row; a
    close older than the log is ignored."""
    log = [dict(r) for r in (history or [])]
    if log and row["d"] < log[-1].get("seen", log[-1]["d"]):
        return log
    if log and log[-1]["d"] == row["d"]:
        log.pop()
    last = log[-1] if log else None
    if last and _same(last, row) and last["d"][:7] == row["d"][:7]:
        last["seen"] = row["d"]
    else:
        log.append(dict(row, seen=row["d"]))
    return log[-max_rows:]


def state_on(history, day):
    """The row in force on `day`, or None before the log starts."""
    return next((r for r in reversed(history or []) if r["d"] <= day), None)


def _close_on(series, day):
    """The close on `day` or the last one up to MAX_GAP days before it; None when the series does
    not reach `day` yet."""
    dates = series["dates"]
    i = bisect.bisect_right(dates, day)
    if not i or dates[-1] < day:
        return None
    gap = (dt.date.fromisoformat(day) - dt.date.fromisoformat(dates[i - 1])).days
    return series["closes"][i - 1] if gap <= MAX_GAP else None


def _month_starts(history):
    """The first row of each calendar month."""
    return list({r["d"][:7]: r for r in reversed(history or [])}.values())


def settle(history, series, spy):
    """history with the returns that have come due written into its month-start rows. Once
    written a return stays, so a later price revision does not rewrite the record."""
    log = [dict(r) for r in history or []]
    for r in _month_starts(log):
        start = _close_on(series, r["d"]), _close_on(spy, r["d"])
        for name, days in HORIZONS.items():
            if name in (r.get("out") or {}) or not all(start):
                continue
            day = (dt.date.fromisoformat(r["d"]) + dt.timedelta(days=days)).isoformat()
            end = _close_on(series, day), _close_on(spy, day)
            if all(end):
                r["out"] = dict(r.get("out") or {}, **{name: round(end[0] / start[0] - end[1] / start[1], 4)})
    return log


def summary(log, holdings):
    """{since, groups: [{label, now, m3, m6, m12, done}]}: per group the holdings in it on their
    last row, and the mean return over SPY of every observation that has come due, {n, mean, beat}.
    `done` once a group has 12-month results; before that nothing is concluded."""
    log = log or {}
    held = [log[t][-1] for t in holdings or {} if log.get(t)]
    seen = [r for h in log.values() for r in _month_starts(h)]
    groups = []
    for label, key, values in GROUPS:
        g = {"label": label, "now": sum(r.get(key) in values for r in held)}
        for name in HORIZONS:
            got = [r["out"][name] for r in seen if r.get(key) in values and name in (r.get("out") or {})]
            g[name] = {"n": len(got), "mean": round(statistics.mean(got), 4),
                       "beat": sum(x > 0 for x in got)} if got else None
        groups.append(dict(g, done=bool(g["m12"])))
    return {"since": min((h[0]["d"] for h in log.values() if h), default=None), "groups": groups}
