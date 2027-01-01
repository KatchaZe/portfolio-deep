"""
The pre-buy checklist: is the business good, and does the price allow adding. Two separate
answers, never one combined verdict (the 2013-2025 test found that the price gate cancels
the business filter). Display only: it moves no fair value, rating or target.

Rules and evidence: Project docs backtest-2026-12-30-dashboard-values-rules and
backtest-2026-12-31-card-elements-rules. Pure: no I/O.
"""
FCF_MIN = 0.08           # (CFO - capex - SBC) / revenue; the test's median company 0.078
EARNINGS_QUALITY_MIN = 0.04   # (CFO - net income) / total assets; the median company 0.041
STRONG_FROM = 2          # passes out of three


def _ratio(num, den):
    return num / den if num is not None and den and den > 0 else None


def values(facts, result):
    """{moat, fcf, earnings_quality}: a moat label and two decimals; None = no data."""
    f, labels = facts or {}, ((result or {}).get("key_metrics") or {}).get("labels") or {}
    cfo, capex, ni = f.get("cfo"), f.get("capex"), f.get("net_income")
    fcf = None if cfo is None or capex is None else cfo - capex - (f.get("sbc") or 0)
    return {"moat": (labels.get("moat") or {}).get("value"),
            "fcf": _ratio(fcf, f.get("revenue")),
            "earnings_quality": _ratio(None if cfo is None or ni is None else cfo - ni,
                                       f.get("total_assets"))}


def business(facts, result):
    """{level, passed, known, values, passes}. level is strong / middle / weak, or None when
    the missing values could change it. A financial firm has no level: the test left them out."""
    v = values(facts, result)
    passes = {"moat": None if v["moat"] is None else v["moat"] == "wide",
              "fcf": None if v["fcf"] is None else v["fcf"] > FCF_MIN,
              "earnings_quality": (None if v["earnings_quality"] is None
                                   else v["earnings_quality"] > EARNINGS_QUALITY_MIN)}
    known = [p for p in passes.values() if p is not None]
    n, missing = sum(known), len(passes) - len(known)
    if (result or {}).get("company_type") == "financial":
        level = None
    elif n >= STRONG_FROM:
        level = "strong"
    elif missing:
        level = None
    else:
        level = "middle" if n else "weak"
    return {"level": level, "passed": n, "known": len(known), "values": v, "passes": passes}


def price_gate(result):
    """ok = adding is not blocked; expensive = rated SELL (may be held, not added to);
    unrated = no rating, so adding is blocked too."""
    rating = str((result or {}).get("recommendation") or "")
    if rating.startswith("SELL"):
        return "expensive"
    return "ok" if rating and rating != "NOT RATED" else "unrated"
