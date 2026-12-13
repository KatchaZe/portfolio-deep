"""test_screen — Damodaran S13/S19 GARP (D12, audit 2026-12-12). Pure/offline.

A candidate has a moat (the engine's class, wide or narrow) AND a margin of safety at
least what its uncertainty asks for to BUY. Defects each check would catch: a no-moat
name passing on price alone; a moat name passing below its required MoS; a name with a
missing input dropped or given an invented gap; candidates not ranked first."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import screen  # noqa: E402


def _v(moat, fv, req):
    return {"anchor_value": fv, "uncertainty": {"add_min_mos": req},
            "key_metrics": {"labels": {"moat": {"value": moat}}}, "recommendation": "BUY"}


def test_candidate_needs_moat_and_required_mos():
    a = screen.item("A", _v("narrow", 100.0, 0.10), 85.0)      # MoS 15% >= 10%
    b = screen.item("B", _v("none", 100.0, 0.10), 50.0)        # cheap, no moat
    c = screen.item("C", _v("wide", 100.0, 0.20), 90.0)        # moat, MoS 10% < 20%
    assert a["candidate"] is True and a["gap_pp"] == 5.0, a
    gated = screen.item("G", dict(_v("narrow", 100.0, 0.10), recommendation="HOLD"), 85.0)
    assert gated["candidate"] is False, gated              # the rating's ROIC gate holds here too
    assert b["candidate"] is False, b
    assert c["candidate"] is False and c["gap_pp"] == -10.0, c


def test_missing_inputs_are_kept_and_named():
    d = screen.item("D", _v(None, 100.0, 0.10), 80.0)
    e = screen.item("E", _v("wide", None, 0.10), 80.0)
    assert d["unscreenable"] == "moat วัดไม่ได้" and d["candidate"] is False, d
    assert e["unscreenable"] == "ไม่มี fair value" and e["gap_pp"] is None, e


def test_rank_candidates_first_then_gap():
    rows = [screen.item("X", _v("none", 100.0, 0.10), 60.0),    # gap +30, not candidate
            screen.item("Y", _v("narrow", 100.0, 0.10), 85.0),  # candidate +5
            screen.item("Z", _v(None, 100.0, 0.10), 80.0),      # unscreenable
            screen.item("W", _v("wide", 100.0, 0.10), 70.0)]    # candidate +20
    assert [r["ticker"] for r in screen.rank(rows)] == ["W", "Y", "X", "Z"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ALL test_screen PASSED")
