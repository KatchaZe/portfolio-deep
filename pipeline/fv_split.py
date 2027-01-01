"""
Why a fair value moved since the last refresh, in dollars (review 2026-12-31, B1):

    model    this build on the last refresh's facts, riskfree rate and ERP, less the stored FV
    market   the same facts at today's riskfree rate and ERP
    company  today's facts: filings, estimates, price

The three add up to the change. A build that reads the same filing differently moves the
facts, so that part shows under company; the entry's build says when to suspect it.
"""
import dataclasses
import logging

import config
from domain.engine import get_engine
from domain.engine.deep_v82 import priced_at_erp
from domain.facts import FinancialFacts

log = logging.getLogger(__name__)
_FIELDS = {f.name for f in dataclasses.fields(FinancialFacts)}


def basis(rf):
    """What a stored FV was priced on besides its facts."""
    return {"rf": rf, "erp": config.ERP, "build": config.BUILD}


def _fv(facts, rf, erp):
    ff = FinancialFacts(**{**{k: v for k, v in facts.items() if k in _FIELDS}, "flags": []})
    with priced_at_erp(erp):
        return get_engine().evaluate(ff, rf=rf).anchor_value


def split(facts, result, fv_now, now):
    """{from_fv, model, market, company} in dollars, or None when either FV or the basis of
    the last one is missing."""
    fv_then, then = (result or {}).get("anchor_value"), (result or {}).get("fv_basis") or {}
    if not facts or fv_then is None or fv_now is None or then.get("rf") is None:
        return None
    same_market = (then["rf"], then["erp"]) == (now["rf"], now["erp"])
    a = fv_then if then["build"] == now["build"] else _fv(facts, then["rf"], then["erp"])
    b = a if same_market or a is None else _fv(facts, now["rf"], now["erp"])
    if a is None or b is None:
        return None
    return {"from_fv": round(fv_then, 2), "model": round(a - fv_then, 2),
            "market": round(b - a, 2), "company": round(fv_now - b, 2)}


def attach(fetched, prev_facts, prev_results, rf):
    """Put the basis and the split on each new valuation. One failure costs one split."""
    now = basis(rf)
    for t, (_ff, val) in fetched.items():
        val.fv_basis = dict(now)
        try:
            val.fv_basis["split"] = split((prev_facts or {}).get(t), (prev_results or {}).get(t),
                                          val.anchor_value, now)
        except Exception as e:
            log.warning("%s FV split failed: %s", t, e)
