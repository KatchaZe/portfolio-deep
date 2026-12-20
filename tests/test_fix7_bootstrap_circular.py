"""Round 7 (live check 2026-12-20): the bootstrap draws every day equally often.

Blocks used to start only at days 0..n-block with no wrap, so the first and last
block-1 days were drawn less than the rest. After demeaning, the sampled mean was no
longer zero: a window that rose at its edges and fell in the middle (the live book,
n=131) showed a median of -10.8% over 1 year where only the volatility drag (about -2%)
belongs. Blocks now wrap around the end (circular block bootstrap)."""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from tests._harness import check, run_suite


def _edges_up_middle_down(seed=1):
    r = random.Random(seed)
    up = lambda k: [0.004 + r.gauss(0, 0.012) for _ in range(k)]
    return up(30) + [-0.003 + r.gauss(0, 0.012) for _ in range(71)] + up(30)


def test_uneven_drift_does_not_move_the_median():
    rs = _edges_up_middle_down()
    b = riskeng.bootstrap_var(rs, 1.0)
    # zero expected return: median ~ -sigma^2/2 over the year (sigma ~ 19.7%) ~ -1.9%
    check(-4.0 < b["median_pct"] < 0.0, "median is the volatility drag only, not the window's drift", b)


def test_rotating_the_window_gives_the_same_median():
    rs = _edges_up_middle_down()
    a = riskeng.bootstrap_var(rs, 1.0)["median_pct"]
    rot = rs[60:] + rs[:60]          # same days, moved round the circle
    b = riskeng.bootstrap_var(rot, 1.0)["median_pct"]
    check(abs(a - b) < 1.5, "where the drift sits in the window no longer matters", (a, b))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fix7_bootstrap_circular PASSED")
