"""R3 (review B9): the rebalance band scales with the target. trigger = min(2pp, 25% of
the target), destination = trigger x 0.875 (Vanguard's 200 / 175 ratio), and no band
trade smaller than 0.5% of the portfolio is proposed."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.risk import targets as T

SIZING = [{"ticker": t, "hard_max_pct": 100.0} for t in ("X", "A", "B")]
VALUE = {t: {"rating": "BUY", "mos": 0.05, "add_min_mos": 0.05, "uncertainty": "Low"}
         for t in ("A", "B")}            # X has no fair value: it keeps its 92%
COV = [[0.04 if i == j else 0.0 for j in range(3)] for i in range(3)]


def _rows(a, b):
    out = T.targets(["X", "A", "B"], COV, {"X": 0.92, "A": a, "B": b}, VALUE, SIZING,
                    total_value=100000)
    return {r["ticker"]: r for r in out["rows"]}, out


def test_small_target_trades_past_a_quarter_of_itself():
    by, _ = _rows(0.055, 0.025)                  # targets 4% each, drift +-1.5pp
    assert by["A"]["target_pct"] == 4.0 and by["B"]["target_pct"] == 4.0, by
    assert by["A"]["action"] == "SELL" and by["A"]["trade_usd"] == -625, by["A"]   # to 4.875%
    assert by["B"]["action"] == "BUY" and by["B"]["trade_usd"] == 625, by["B"]     # to 3.125%
    assert by["A"]["band_pp"][0] == 1.0, by["A"]                # 25% of 4%


def test_large_target_keeps_the_2pp_cap():
    assert [round(x, 6) for x in T.band(0.40)] == [0.02, 0.0175]
    assert [round(x, 6) for x in T.band(0.04)] == [0.01, 0.00875]


def test_a_trade_under_half_a_percent_to_the_edge_goes_to_target():
    by, _ = _rows(0.051, 0.029)                  # drift +-1.1pp: past 1pp, edge trade 0.225pp
    for t in ("A", "B"):                         # round 2 (C4): back to target, 1.1pp
        assert by[t]["action"] != "HOLD" and abs(by[t]["trade_pct"]) == 1.1, by[t]
        assert by[t]["below_min_trade"] is False, by[t]


def test_a_large_holding_just_past_2pp_goes_back_to_target():
    out = T.targets(["A", "B"], [[0.04, 0.0], [0.0, 0.04]], {"A": 0.521, "B": 0.479},
                    VALUE, SIZING, total_value=100000)
    by = {r["ticker"]: r for r in out["rows"]}
    assert by["A"]["target_pct"] == 50.0 and by["A"]["drift_pp"] == 2.1, by["A"]
    assert by["A"]["action"] == "SELL" and by["A"]["trade_usd"] == -2100, by["A"]


def test_label_states_the_rule():
    _, out = _rows(0.04, 0.04)
    assert out["band_label"] == ("band = min(2%, 25% ของ target) → กลับ 87.5% ของ band"
                                 " (Vanguard 200/175) · กลับขอบ band ไม่ถึง 0.5% ของพอร์ต → กลับถึง target"), out["band_label"]


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix_r3_bands PASSED")
