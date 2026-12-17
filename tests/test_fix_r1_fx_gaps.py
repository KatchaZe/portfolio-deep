"""R1 (review A7): the USD/THB series feeding the risk report may have gaps. A None
series, a None point or a point with no close is skipped before counting, so the
report still builds and the Correlation tab gets only real closes."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import risk_report
from tests.test_risk_report import _store, _fake_provider


def _build(fetch_fx):
    payload, _ = risk_report.build(_store(["AAA", "BBB", "CCC"]), "", 0, 250, 20.0, 1.0, False,
                                   fetch_returns=_fake_provider({}), fetch_long=lambda t: {},
                                   fetch_fx=fetch_fx)
    assert payload["status"] == "ok"
    return payload["correlation"]


def test_none_series_builds_without_fx():
    assert "fx_usdthb" not in _build(lambda: None)


def test_gaps_are_skipped_and_as_of_is_the_last_real_close():
    pts = [{"d": "2026-10-22", "v": 32.41}, None, {"d": "2026-10-24", "v": 32.55},
           {"d": "2026-10-26", "v": None}, {"d": "2026-10-27", "v": 32.6}, None]
    fx = _build(lambda: pts)["fx_usdthb"]
    assert fx["as_of"] == "2026-10-27"
    assert fx["points"] == [{"d": "2026-10-22", "v": 32.41}, {"d": "2026-10-24", "v": 32.55},
                            {"d": "2026-10-27", "v": 32.6}]


def test_gaps_do_not_count_toward_the_minimum():
    pts = [{"d": "2026-10-22", "v": 32.41}, None, {"d": "2026-10-24", "v": None},
           {"d": "2026-10-27", "v": 32.6}]
    assert "fx_usdthb" not in _build(lambda: pts)


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix_r1_fx_gaps PASSED")
