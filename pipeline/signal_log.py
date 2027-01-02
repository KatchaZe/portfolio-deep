"""Writes each holding's signals to s["signal_log"] after a refresh or a daily run."""
import config
from domain import signal_log


def _row(r, spy):
    """One log row from a display row, or None without a dated close."""
    v2, c = r.get("momentum_v2") or {}, r["checklist"]
    if not r.get("price") or not r.get("price_date"):
        return None
    return {"d": str(r["price_date"])[:10], "px": r["price"], "spy": spy, "build": config.BUILD,
            "rating": r.get("recommendation"), "action": r.get("action"),
            "biz": c["level"], "passed": c["passed"], "gate": c["gate"],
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
        row = _row(r, spy)
        if row:
            log[r["ticker"]] = signal_log.record(log.get(r["ticker"]), row)


def settle(s, series, spy):
    """Fill in the returns whose 3, 6 or 12 months are now up. `series` {ticker: {dates, closes}}
    and `spy` are dividend- and split-adjusted closes of this daily run."""
    log = s.get("signal_log") or {}
    if not (spy or {}).get("dividend_adjusted"):
        return                                  # a price-only SPY would flatter every holding
    for t, h in log.items():
        if series.get(t):
            log[t] = signal_log.settle(h, series[t], spy)


def view(s):
    return signal_log.summary(s.get("signal_log"), s.get("holdings"))
