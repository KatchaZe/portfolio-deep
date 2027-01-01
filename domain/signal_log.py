"""
What the app said about each holding over time, so its advice can be judged after 3, 6 and
12 months. A row is written when any signal changes and at the first run of each month;
`seen` is the last close on which the row still held. Pure: no I/O.

Row: d (close date), px, spy (closes that day, not adjusted), build, rating, action, biz and
passed (domain/checklist.py), gate, mom, rank, stage, seen.
"""
SIGNALS = ("rating", "action", "biz", "passed", "gate", "mom", "rank", "stage")
MAX_ROWS = 600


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
