"""R2 (review B8): the realized-performance benchmark is SPY total return. The daily run
stored SPY's close each day, so an ex-dividend drop read as a loss for SPY. The NAV log
now chains a total-return level from the dividend-adjusted series the run fetched, and
the view never mixes price-return and total-return periods without saying so."""
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import _harness
from pipeline import daily, performance


def _no_network(*a, **k):
    raise RuntimeError("offline")


def _store(day):
    import store
    s = copy.deepcopy(store._DEFAULT)
    s["momentum"] = {"A": {"price": 10.0, "price_date": day}}
    store.set_holding(s, "A", 10, 10.0)
    return s


def _run_daily(s, day, dates, closes, dividend_adjusted=True):
    """The real fetch -> commit path, with SPY's series injected and Yahoo cut."""
    orig = daily.spy_series, daily.yahoo.fetch_fx_series, daily.yahoo.fetch_treasury_10y
    daily.spy_series = lambda key: {"dates": dates, "closes": closes,
                                    "dividend_adjusted": dividend_adjusted}
    daily.yahoo.fetch_fx_series = daily.yahoo.fetch_treasury_10y = _no_network
    try:
        fetched = daily.fetch_daily([], fmp_key="")
    finally:
        daily.spy_series, daily.yahoo.fetch_fx_series, daily.yahoo.fetch_treasury_10y = orig
    s["momentum"]["A"]["price_date"] = day
    daily.commit_daily(s, fetched)
    assert s["market"]["as_of"] == day


D = ["2026-10-30", "2026-11-02", "2026-11-03"]


def test_ex_dividend_drop_is_not_a_spy_loss():
    # SPY closes 100 on Nov 2 and pays $1 ex Nov 3, closing 99: gross total return 0%,
    # price -1%; net of the 15% withholding (round 2, C7) SPY keeps $0.85: -0.15%.
    s = _store(D[1])
    _run_daily(s, D[1], D[:2], [100.0, 100.0])
    _run_daily(s, D[2], D, [99.0, 99.0, 99.0])          # Yahoo's adjclose after the ex-date
    v = performance.view(s)
    assert v["spy_pct"] == -0.15 and v["active_pp"] == 0.15, v
    assert v["benchmark"] == "total_return", v
    assert s["performance"]["nav"][-1]["spy"] == 99.0    # the close itself is still logged
    assert "closes" not in str(s["market"]), "the fetched series is not kept in the store"


def test_log_from_before_the_fix_is_back_filled_from_the_fetch():
    s = _store(D[1])
    s["market"] = {"spy_close": 100.0, "as_of": D[1]}
    performance.record(s)                                 # old-style entry: no level
    del s["performance"]["nav"][0]["spy_tr"]
    _run_daily(s, D[2], D, [99.0, 99.0, 99.0])
    v = performance.view(s)
    assert [e.get("spy_tr") for e in s["performance"]["nav"]] == [100.0, 100.0]
    assert v["benchmark"] == "total_return" and v["spy_pct"] == -0.15, v


def test_an_uncovered_old_entry_keeps_price_return_and_says_so():
    # round 2, C6: the entry the fetch covers starts the total-return chain; the period
    # from the uncovered entry stays price return, and the note says from which date
    s = _store("2024-01-02")
    s["market"] = {"spy_close": 100.0, "as_of": "2024-01-02"}
    performance.record(s)
    del s["performance"]["nav"][0]["spy_tr"]              # older than the 2y fetch
    _run_daily(s, D[2], D, [99.0, 99.0, 99.0])
    v = performance.view(s)
    assert [e.get("spy_tr") for e in s["performance"]["nav"]] == [None, 99.0]
    assert v["benchmark"] == "price_return" and v["spy_pct"] == -1.0, v
    assert v["benchmark_tr_from"] == D[2] and D[2] in v["benchmark_note"], v


def test_a_split_only_day_is_repaired_by_the_next_adjusted_fetch():
    s = _store(D[0])
    _run_daily(s, D[0], D[:1], [100.0])
    _run_daily(s, D[1], D[:2], [100.0, 100.0], dividend_adjusted=False)   # Stooq fallback
    assert performance.view(s)["benchmark"] == "price_return"
    _run_daily(s, D[2], D, [99.0, 99.0, 99.0])
    v = performance.view(s)
    assert v["benchmark"] == "total_return" and v["spy_pct"] == -0.15, v


if __name__ == "__main__":
    _harness.cut_network()
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_fix_r2_total_return PASSED")
