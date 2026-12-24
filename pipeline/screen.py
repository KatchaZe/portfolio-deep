"""
Damodaran S13 (Passive Screeners) + S19 (GARP): names the market prices below value
that are also good businesses. The rating's ROIC gate also holds: a name rated HOLD or
below by it is not a candidate.

D12 (audit 2026-12-12): a GARP candidate is a name with a moat (the engine's one moat
class, D5: wide or narrow) whose margin of safety is at least the MoS its uncertainty
asks for to BUY. It reads the same two things the card shows (moat label, MoS against
its bands), not the old Economics + Price subscores, which double-counted quality (a
moat already lifts fair value, and so the Price score). Pure helpers.
"""
from domain.engine.contract import BUY_SIDE

MOAT_ORDER = {"wide": 2, "narrow": 1, "none": 0}


def item(ticker, v, price, **extra):
    """One screen row from a stored result: moat class, MoS and the MoS its uncertainty
    asks for, the gap between them (pp), and the D12 candidate flag."""
    v = v or {}
    km = v.get("key_metrics") or {}
    moat = ((km.get("labels") or {}).get("moat") or {}).get("value")
    fv = v.get("anchor_value")
    mos = (fv - price) / fv if (fv and fv > 0 and price) else None
    req = (v.get("uncertainty") or {}).get("add_min_mos")
    gap = round((mos - req) * 100, 1) if (mos is not None and req is not None) else None
    miss = [w for w, x in (("moat วัดไม่ได้", moat), ("ไม่มี fair value", mos), ("ไม่มีช่วงความไม่แน่นอน", req)) if x is None]
    return {"ticker": ticker, **extra, "moat": moat,
            "mos_pct": None if mos is None else round(mos * 100, 1),
            "req_mos_pct": None if req is None else round(req * 100, 1), "gap_pp": gap,
            # the rating's own quality gate (ROIC* below WACC -> at most HOLD) applies here
            # too: a name the card holds back is not a GARP candidate (ORCL, ELV)
            "candidate": bool(moat in ("wide", "narrow") and gap is not None and gap >= 0
                              and v.get("recommendation") in BUY_SIDE),
            "unscreenable": " + ".join(miss) if miss else None,
            "recommendation": v.get("recommendation")}


def rank(items):
    """Candidates first, then the rest, each by MoS gap (largest first); names that
    cannot be placed are KEPT, last, with the reason (a screen that drops names cannot
    be told apart from one that found them unattractive)."""
    def key(x):
        return (x["unscreenable"] is not None, not x["candidate"],
                -(x["gap_pp"] if x["gap_pp"] is not None else -1e9), x.get("ticker") or "")
    return sorted(items, key=key)
