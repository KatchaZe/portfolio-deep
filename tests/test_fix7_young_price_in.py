"""Round 7 (live check 2026-12-20): a row the young DCF anchors reads its price-in from
the same model.

HIMS showed a young-company fair value of $17.87 against a price of $13.31 (MoS +25.5%),
and right under it "no growth rate justifies this price". The price-in came from the
FCFF reverse DCF, which charges growth at a ROIC fading to the terminal one, so it said
the opposite of the value above it. Now the price-in solves the young model itself:
at the price equal to the young value, the implied 10-year CAGR is the model's own."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.engine import young_dcf as Y
from domain.engine.deep_v82 import DeepV82Engine
from domain.facts import FinancialFacts
from tests._harness import check, run_suite
from tests.test_young_dcf import PREPROFIT, RF


def _val(price):
    return DeepV82Engine().evaluate(FinancialFacts("YOUNGCO", **dict(PREPROFIT, price=price)), rf=RF)


def test_price_in_uses_the_young_model():
    v = _val(PREPROFIT["price"])
    check(v.anchor_method.startswith("Young-Company"), "fixture is young-anchored", v.anchor_method)
    rd = v.reverse_dcf
    check(rd.get("model") == "young" and rd.get("implied_cagr_pct") is not None,
          "price-in solved on the young model", rd)
    check(not [x for x in v.flags if "RevDCF" in x],
          "no flags left over from the FCFF reverse DCF", v.flags)


def test_price_at_the_young_value_implies_the_models_own_growth():
    v = _val(PREPROFIT["price"])
    fv = v.young_dcf["failure_adjusted_per_share"]
    d = v.young_dcf["model"]
    rows = Y.going_concern(d)["rows"]
    own = ((rows[-1]["revenue"] / d["current_revenue"]) ** 0.1 - 1) * 100
    at_fv = _val(fv).reverse_dcf["implied_cagr_pct"]
    check(abs(at_fv - own) < 0.5, "price = young value -> implied CAGR = the model's own", (at_fv, own))


def test_cheaper_price_implies_less_growth():
    lo = _val(PREPROFIT["price"] * 0.5).reverse_dcf["implied_cagr_pct"]
    hi = _val(PREPROFIT["price"] * 2.0).reverse_dcf["implied_cagr_pct"]
    check(lo < hi, "the price-in moves with the price", (lo, hi))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_fix7_young_price_in PASSED")
