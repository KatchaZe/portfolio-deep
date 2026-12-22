"""domain/stage.py: Weinstein stage on weekly bars built from daily ones (plan 5b, phase A).

Synthetic daily paths on business days: a long rise reads Stage 2, a long fall Stage 4,
a flat stretch after a fall Stage 1 and after a rise Stage 3. Also the weekly bars, the
partial week, the Mansfield RS sign and the breakout volume check."""
import datetime as dt
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import stage as S
from tests._harness import check, run_suite


def _days(n, end=dt.date(2026, 12, 18)):          # a Friday
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= dt.timedelta(days=1)
    return out[::-1]


def _path(legs, start=100.0, wiggle=0.004):
    """legs: [(days, daily drift)]; a small sine keeps it from being a straight line."""
    c, out = start, []
    for n, mu in legs:
        for i in range(n):
            c *= 1 + mu + wiggle * math.sin(len(out) / 3.0)
            out.append(c)
    return out


def _run(legs, vols=None, market=None):
    cl = _path(legs)
    ds = _days(len(cl))
    return S.compute(cl, ds, vols, market)


def test_the_four_stages():
    up = _run([(500, 0.0), (300, 0.002)])
    check(up["stage"] == 2, "a long rise is Stage 2", str(up))
    down = _run([(500, 0.0), (300, -0.002)])
    check(down["stage"] == 4, "a long fall is Stage 4", str(down))
    base = _run([(400, -0.002), (250, 0.0)])
    check(base["stage"] == 1, "flat after a fall is Stage 1", str(base))
    top = _run([(400, 0.002), (250, 0.0)])
    check(top["stage"] == 3, "flat after a rise is Stage 3", str(top))


def test_slip_under_a_rising_average_is_stage_3():
    r = _run([(500, 0.002), (12, -0.012)])
    check(r["stage"] == 3 and "หลุดใต้" in r["reasons"][0], "price under a still-rising line", str(r["reasons"]))


def test_since_and_history():
    r = _run([(500, -0.002), (300, 0.002)])
    check(r["stage"] == 2 and 1 <= r["since_weeks"] <= S.HISTORY_WEEKS, "since counts the current run", str(r["since_weeks"]))
    check(len(r["history"]) == S.HISTORY_WEEKS and r["history"][-1] == 2, "one stage per week, newest last")


def test_short_history_says_why():
    r = _run([(150, 0.001)])
    check(r["stage"] is None and "ต้องมีอย่างน้อย" in r["reason"], "fewer than 40 weeks: no stage, a reason", str(r))


def test_weekly_bars_and_partial_week():
    ds = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"]
    w = S.weekly([1, 2, 3, 4, 5, 6, 7], ds, [10] * 7)
    check(w["closes"] == [5] and w["volumes"] == [50.0] and w["dropped_partial"],
          "Mon-Tue of a new week is dropped; last close and summed volume per week", str(w))
    w2 = S.weekly([1, 2, 3, 4], ds[:4], [10] * 4)
    check(w2["closes"] == [4] and not w2["dropped_partial"], "a week ending Thursday (holiday) counts", str(w2))
    w3 = S.weekly([1, 2], ["2026-12-19", "2026-12-20"], None)
    check(w3["closes"] == [2] and w3["volumes"] == [None], "a 7-day asset's Sunday ends its week; no volume is None", str(w3))


def test_mansfield_sign():
    mk = _path([(800, 0.0005)], wiggle=0.002)
    ds = _days(800)
    strong = S.compute(_path([(800, 0.0015)]), ds, None, {"closes": mk, "dates": ds})
    weak = S.compute(_path([(800, -0.0005)]), ds, None, {"closes": mk, "dates": ds})
    check(strong["rs_mansfield_pct"] > 0 and weak["rs_mansfield_pct"] < 0, "beats SPY > 0, lags < 0",
          str((strong["rs_mansfield_pct"], weak["rs_mansfield_pct"])))


def test_breakout_volume():
    legs = [(400, -0.001), (300, 0.0), (20, 0.004)]
    cl = _path(legs, wiggle=0.0015)
    ds = _days(len(cl))
    lo = S.compute(cl, ds, [1e6] * len(cl))
    vols = [1e6] * len(cl)
    i = len(cl) - 20
    for k in range(i, len(cl)):
        vols[k] = 3e6
    hi = S.compute(cl, ds, vols)
    check(hi["breakout"] and hi["breakout"]["vol_ok"] is True, "a breakout on 3x volume passes", str(hi["breakout"]))
    check(lo["breakout"] is None or lo["breakout"]["vol_ok"] is False, "flat volume does not pass", str(lo["breakout"]))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_stage PASSED")
