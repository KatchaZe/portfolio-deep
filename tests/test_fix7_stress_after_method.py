"""Round 7 (live check 2026-12-20): "Stress worst after" reads the episodes the way
"Severe drawdown now" does.

Now = hypothetical scenarios + historical episodes REPLAYED on what each holding did.
After = the same scenarios + the episodes as beta x market. The live desk showed -54.7%
after vs -49.4% now, a gap that came from the method, not the trades. After now replays
the proposed book on the same window returns, so an unchanged book reads the same."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import risk as riskeng
from pipeline import risk_report
from tests._harness import check, run_suite

W = {"AAA": 0.5, "BBB": 0.3, "CCC": 0.2}
BETAS = {"AAA": 1.6, "BBB": 1.2, "CCC": 0.8}
SECT = {"AAA": "Technology", "BBB": "Healthcare", "CCC": "Consumer Defensive"}
# what the names actually did: much milder than their betas say in 2008
GOT = {"gfc_2008": {"AAA": -0.35, "BBB": -0.25, "CCC": -0.10},
       "covid_2020": {"AAA": -0.30, "BBB": -0.28, "CCC": -0.15}}
COV = [[0.09, 0.02, 0.01], [0.02, 0.05, 0.01], [0.01, 0.01, 0.03]]


def _now():
    rows = riskeng.stress_test(W, BETAS, SECT) + riskeng.historical_replay(W, GOT, BETAS, SECT)
    return min(r["loss_pct"] for r in rows)


def test_unchanged_book_reads_the_same_now_and_after():
    reb = {"no_trade": False, "proposed_weights": dict(W), "cash_pct_after": 0.0}
    after = risk_report._after_rebalance(reb, list(W), COV, BETAS, SECT, {}, GOT)
    check(after["stress_worst_pct"] == _now(), "same book, same method, same number",
          (after["stress_worst_pct"], _now()))


def test_beta_version_would_have_differed():
    beta = min(r["loss_pct"] for r in riskeng.stress_test(W, BETAS, SECT)
               + riskeng.stress_test(W, BETAS, SECT, scenarios=riskeng.HISTORICAL))
    check(beta < _now(), "the old beta x market read was deeper on this book (the live gap)", (beta, _now()))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fix7_stress_after_method PASSED")
