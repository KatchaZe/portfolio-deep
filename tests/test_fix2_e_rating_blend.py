"""Round 2, review C12: no $5B cliff between Damodaran's small- and large-firm tables.

The table switched on live market cap at $5B, so the spread, the WACC and the fair value
jumped as the price crossed it (AMCX's stored facts: $21.21 at $4.99B, $22.53 at $5.01B).
Now the small table holds at or below $4B, the large at or above $6B, and the two spreads
are blended in a straight line in between."""
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.engine import deep_v82 as E           # noqa: E402
from domain.facts import FinancialFacts           # noqa: E402
from tests._harness import check, cut_network     # noqa: E402

cut_network()
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
F = set(FinancialFacts.__dataclass_fields__)


def test_blend_endpoints_and_midpoint():
    sr = E.synthetic_rating
    small, large = E.RATING_SPREAD["A-"], E.RATING_SPREAD["A"]     # coverage 5.0x
    check(sr(5.0, 4e9)[:2] == ("A-", small), "at $4B: the small-firm table", str(sr(5.0, 4e9)))
    check(sr(5.0, 6e9)[:2] == ("A", large), "at $6B: the large-firm table", str(sr(5.0, 6e9)))
    mid = sr(5.0, 5e9)
    check(abs(mid[1] - (small + large) / 2) < 1e-9, "at $5B: half of each spread", str(mid))
    q = sr(5.0, 4.5e9)
    check(abs(q[1] - (0.75 * small + 0.25 * large)) < 1e-9, "at $4.5B: 75% small, 25% large", str(q))
    spreads = [sr(5.0, m)[1] for m in (3.9e9, 4e9, 4.5e9, 4.99e9, 5.01e9, 5.5e9, 6e9, 6.1e9)]
    check(all(a >= b for a, b in zip(spreads, spreads[1:])), "the spread never rises with size",
          str(spreads))
    check(abs(sr(5.0, 4.99e9)[1] - sr(5.0, 5.01e9)[1]) < 2e-5, "no step at $5B",
          f"{sr(5.0, 4.99e9)[1]} vs {sr(5.0, 5.01e9)[1]}")
    note = E.wacc_true(0.045, 1.2, 5e9, 2e9, 0, 0.21, 0.2e9, 1.0e9)[3]
    check("50% small-firm / 50% large-firm" in note, "the Kd note names the blend", note)


def _fv(path, mcap):
    with open(os.path.join(HERE, path), encoding="utf-8") as fh:
        d = json.load(fh)
    kw = {k: v for k, v in d.items() if k in F}
    kw.update(flags=[], market_cap=mcap)
    with contextlib.redirect_stdout(io.StringIO()):
        return E.DeepV82Engine().evaluate(FinancialFacts(**kw), rf=0.045).anchor_value


def test_fair_value_smooth_across_5b():
    for path in ("round_k3/AMCX.json", "scenarios/LOAR.json", "round_k5/LYV.json"):
        lo, hi = _fv(path, 4.99e9), _fv(path, 5.01e9)
        check(lo and hi and abs(hi - lo) / lo < 0.01,
              f"{path}: fair value moves < 1% from $4.99B to $5.01B of market cap", f"{lo} -> {hi}")
        check(hi <= lo, f"{path}: a larger market cap does not raise the value there", f"{lo} -> {hi}")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX2 E C12 RATING BLEND OK")
