"""D39 (2026-12-14): a cyclical's margin target stays its own through-cycle median (no
moat convergence); a short or acquisition-broken window is shown beside the FV, never in
it; a model-class change is said on the card instead of smoothed."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from domain import fv_track
from domain.engine import deep_v82 as E


def _e(day, ct, fv=100.0):
    return {"date": day, "fv": fv, "method": "FCFF DCF", "company_type": ct, "inputs": {}}


def test_class_change_is_reported_for_90_days_then_dropped():
    h = [_e("2026-12-01", "standard"), _e("2026-12-10", "cyclical")]
    assert fv_track.class_change(h, "2026-12-14") == {"from": "standard", "to": "cyclical",
                                                      "since": "2026-12-10"}
    assert fv_track.class_change(h, "2027-03-31") is None


def test_no_change_and_untyped_history_are_not_changes():
    assert fv_track.class_change([_e("2026-12-01", "standard"), _e("2026-12-10", "standard")],
                                 "2026-12-14") is None
    old = {"date": "2026-11-01", "fv": 90.0, "method": "FCFF DCF", "inputs": {}}
    assert fv_track.class_change([old, _e("2026-12-10", "cyclical")], "2026-12-14") is None


def test_change_back_and_forth_reports_the_latest():
    h = [_e("2026-11-01", "standard"), _e("2026-11-20", "cyclical"), _e("2026-12-10", "standard")]
    assert fv_track.class_change(h, "2026-12-14")["to"] == "standard"


def test_explain_names_the_class_change_as_a_driver():
    out = fv_track.explain(_e("2026-12-01", "standard", 100), _e("2026-12-10", "cyclical", 140))
    assert out["drivers"][0].startswith("กลุ่มโมเดลเปลี่ยน") and not out["unexplained"]


def test_entry_records_company_type():
    e = fv_track.entry({"anchor_value": 10, "company_type": "cyclical"}, 9, "2026-12-14")
    assert e["company_type"] == "cyclical"


class _Cyc:
    def __init__(self, years, short, normal=0.082):
        self.margin_years, self.short_window, self.normal_margin = years, short, normal


class _F:
    industry_margin = 0.0232


def test_cross_check_shown_for_short_window_and_never_changes_the_target(monkeypatch):
    monkeypatch.setattr(E, "cycle_of", lambda f: _Cyc(6, True))
    monkeypatch.setattr(E, "_organic_years", lambda f: [])
    cc = E.cycle_cross_check(_F())
    assert cc["short"] and cc["years"] == 6 and cc["industry_margin_pct"] == 2.32
    assert "FV ไม่เปลี่ยน" in cc["text"] and "8.2%" in cc["text"]


def test_cross_check_shown_for_acquisition_years(monkeypatch):
    monkeypatch.setattr(E, "cycle_of", lambda f: _Cyc(9, False))
    monkeypatch.setattr(E, "_organic_years", lambda f: [("2024-12-31", 0.3, True, 1),
                                                        ("2023-12-31", 0.05, False, 1)])
    assert E.cycle_cross_check(_F())["acq_years"] == ["2024"]


def test_no_cross_check_for_a_full_clean_window_or_a_non_cyclical(monkeypatch):
    monkeypatch.setattr(E, "_organic_years", lambda f: [("2024-12-31", 0.05, False, 1)])
    monkeypatch.setattr(E, "cycle_of", lambda f: _Cyc(10, False))
    assert E.cycle_cross_check(_F()) is None
    monkeypatch.setattr(E, "cycle_of", lambda f: None)
    assert E.cycle_cross_check(_F()) is None


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_d39_cyclical PASSED")
