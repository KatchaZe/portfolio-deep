"""Writes each holding's signals to s["signal_log"] after a refresh or a daily run."""
import config
from domain import checklist, signal_log


def _row(s, r, spy):
    """One log row from a display row, or None without a dated close."""
    t, v2 = r["ticker"], r.get("momentum_v2") or {}
    if not r.get("price") or not r.get("price_date"):
        return None
    result = (s.get("results") or {}).get(t)
    biz = checklist.business((s.get("facts") or {}).get(t), result)
    return {"d": str(r["price_date"])[:10], "px": r["price"], "spy": spy, "build": config.BUILD,
            "rating": r.get("recommendation"), "action": r.get("action"),
            "biz": biz["level"], "passed": biz["passed"], "gate": checklist.price_gate(result),
            "mom": v2.get("mom_label"), "rank": v2.get("mom_bucket"),
            "stage": (v2.get("stage") or {}).get("stage")}


def record(s):
    """Append today's signals for every holding with a result. Caller holds store.LOCK."""
    from pipeline import portfolio
    market = s.get("market") or {}
    log = s.setdefault("signal_log", {})
    for r in portfolio.view(s)["rows"]:
        if not (s.get("results") or {}).get(r["ticker"]):
            continue
        spy = market.get("spy_close") if str(market.get("as_of") or "")[:10] == r.get("price_date") else None
        row = _row(s, r, spy)
        if row:
            log[r["ticker"]] = signal_log.record(log.get(r["ticker"]), row)
