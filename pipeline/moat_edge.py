"""
A warning when a wide moat is one small move in rates from reading narrow, with the fair value
on the other side. Live 2027-01-02: NVDA, 0.5 point of WACC from a third of its value.
Display only.
"""
import logging

from domain.engine import get_engine
from domain.engine.deep_v82 import moat_read_as, wide_moat_margin
from domain.facts import FinancialFacts
from pipeline.fv_split import _FIELDS

log = logging.getLogger(__name__)
NEAR = 1.0          # points of WACC


def attach(ff, val, rf):
    """key_metrics["moat_edge"] = {points, fv, fv_narrow} on a wide moat within NEAR of the line."""
    km = val.key_metrics or {}
    if ((km.get("labels") or {}).get("moat") or {}).get("value") != "wide" or not km.get("wacc_pct"):
        return
    try:
        gap = wide_moat_margin(ff, km["wacc_pct"] / 100)
        if gap is None or not 0 < gap < NEAR:
            return
        facts = FinancialFacts(**{**{k: v for k, v in ff.to_dict().items() if k in _FIELDS}, "flags": []})
        with moat_read_as("narrow"):
            narrow = get_engine().evaluate(facts, rf=rf).anchor_value
        val.key_metrics = dict(km, moat_edge={"points": round(gap, 2), "fv": val.anchor_value, "fv_narrow": narrow})
    except Exception as e:                      # a warning must not cost the refresh
        log.warning("%s moat edge failed: %s", ff.ticker, e)
