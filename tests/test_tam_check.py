"""test_tam_check — the market-size check pairs a share with the revenue it was measured
on, and never asks for more than the whole market.

2026-12-24: the revenue was looked up by the calendar year of the fiscal-year END, the
share by SEC's frame year. For NVDA (year ends in January) CY2025's share met the revenue
of the year before, so one industry read $337B on NVDA's card and $558B on AVGO's, and
NVDA's story "needed" 300% of its market. Offline."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import tam_check                                   # noqa: E402
from tests._harness import run_suite                           # noqa: E402

MARKET = {2021: 300e9, 2022: 330e9, 2023: 360e9, 2024: 420e9, 2025: 560e9}
JAN = {2021: 27e9, 2022: 27e9, 2023: 61e9, 2024: 130e9, 2025: 216e9}      # ends the next January
OCT = {2021: 27e9, 2022: 33e9, 2023: 36e9, 2024: 52e9, 2025: 64e9}


def _share(rev, end):
    return {"target_share": {str(y): rev[y] / MARKET[y] for y in rev},
            "target_frames_end": {str(y): end(y) for y in rev}}


def _dated(rev, end):
    return [[end(y), rev[y]] for y in sorted(rev, reverse=True)]


def _dcf(revenue):
    return {"path": [{"year": 12, "revenue": revenue}]}


def _jan(y):
    return f"{y + 1}-01-25"


def _oct(y):
    return f"{y}-10-31"


def test_two_members_of_one_industry_read_one_market():
    a = tam_check.check(_dcf(1000e9), _share(JAN, _jan), _dated(JAN, _jan), 0.045)
    b = tam_check.check(_dcf(200e9), _share(OCT, _oct), _dated(OCT, _oct), 0.045)
    assert a["market_now"] == b["market_now"] == 560e9, (a["market_now"], b["market_now"])
    assert a["share_now"] == round(216 / 560, 4) and b["share_now"] == round(64 / 560, 4), (a, b)


def test_a_share_is_never_above_the_whole_market():
    huge = tam_check.check(_dcf(50_000e9), _share(JAN, _jan), _dated(JAN, _jan), 0.045)
    assert 0.9 < huge["share_end"] < 1.0 and huge["warn"], huge


def test_end_share_is_the_firm_over_the_firm_and_its_rivals():
    r = tam_check.check(_dcf(1000e9), _share(JAN, _jan), _dated(JAN, _jan), 0.045)
    rivals_growth = ((560 - 216) / (300 - 27)) ** (1 / 4) - 1
    rivals_end = (560 - 216) * (1 + rivals_growth) ** 12
    assert abs(r["share_end"] - 1000 / (1000 + rivals_end)) < 1e-3, r


def test_a_year_without_its_own_revenue_is_left_out_not_borrowed():
    sh = _share(JAN, _jan)
    assert tam_check.check(_dcf(1e12), sh, [["2025-10-31", 999e9]], 0.045) is None
    sh["target_frames_end"] = {}
    assert tam_check.check(_dcf(1e12), sh, _dated(JAN, _jan), 0.045) is None


if __name__ == "__main__":
    run_suite(globals(), "ALL test_tam_check OK")
