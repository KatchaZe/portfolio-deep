"""
lastgood — reuse a value read live on an earlier refresh when every source fails now.

Rule (user decision 2026-10-21): the latest live value no older than MAX_AGE_DAYS,
always with a flag that names its date and source. Applied to the consensus revenue
path, the forward EPS and the S&P 500 P/E. Past the window the value is not reused,
and the documented fallback of each field applies (historical growth, SEC EPS, the
saved MARKET_PE). Pure: callers pass the previous record in.
"""
import datetime as dt

MAX_AGE_DAYS = 30


def date_of(iso):
    """A date from an ISO string, or None."""
    try:
        return dt.date.fromisoformat(str(iso)[:10])
    except (TypeError, ValueError):
        return None


def age_days(as_of, today=None):
    """Days since an ISO date (YYYY-MM-DD or YYYY-MM-DDT...), or None when unreadable."""
    try:
        d = dt.date.fromisoformat(str(as_of)[:10])
    except (TypeError, ValueError):
        return None
    return ((today or dt.date.today()) - d).days


def usable(as_of, today=None, max_age=MAX_AGE_DAYS):
    a = age_days(as_of, today)
    return a is not None and 0 <= a <= max_age


def consensus_path(prev, ff, today=None):
    """(rows, fields, source, as_of) from the previous facts dict, or None. Reused only
    for the same last reported fiscal year: once a year is reported, the old path's
    year 1 is history, not a forecast."""
    if not isinstance(prev, dict) or not prev.get("rev_growth_path"):
        return None
    as_of = prev.get("consensus_as_of")
    if not usable(as_of, today):
        return None
    last = sorted(ff.revenue_annuals_dated or [], reverse=True)
    was = sorted(prev.get("revenue_annuals_dated") or [], reverse=True)
    if not last or not was or str(last[0][0]) != str(was[0][0]):
        return None
    src = str((prev.get("provenance") or {}).get("rev_growth_path") or "consensus")
    src = src.split("last-good ")[-1].split(" (")[0]
    fields = {k: prev.get(k) for k in ("fwd_growth_y1", "n_analysts", "fwd_growth_near",
                                       "n_analysts_y2", "fwd_growth_far")}
    return prev["rev_growth_path"], fields, src, str(as_of)[:10]


def forward_eps(prev, today=None):
    """(eps, source, as_of) of a previous CONSENSUS forward EPS, or None."""
    if not isinstance(prev, dict) or not prev.get("forward_eps"):
        return None
    src = str((prev.get("provenance") or {}).get("forward_eps") or "")
    if not src.startswith(("consensus", "last-good")):
        return None                      # an SEC-derived EPS is not a consensus to keep
    as_of = prev.get("forward_eps_as_of")
    if not usable(as_of, today):
        return None
    return prev["forward_eps"], src.split("last-good ")[-1].split(" (")[0], str(as_of)[:10]


def market_pe(prev_market, today=None):
    """(pe, as_of) from the previous market overlay when that P/E was read live, or None."""
    val = (prev_market or {}).get("valuation") if isinstance(prev_market, dict) else None
    if not isinstance(val, dict) or not val.get("market_pe"):
        return None
    as_of = val.get("market_pe_live_date") or (prev_market.get("as_of") if val.get("market_pe_live") else None)
    if not usable(as_of, today):
        return None
    return val["market_pe"], str(as_of)[:10]


# --- E167: the last consensus-backed fair value ------------------------------------
# Stored in the facts as fv_consensus_last {value, date, source, shares} on every refresh
# where the row has an analyst path; carried on refreshes without one for up to
# FV_MAX_AGE_DAYS, split-adjusted, then dropped. The engine reads it (deep_v82
# remembered_consensus_fv) only when the row has no consensus.
from domain.engine.deep_v82 import FV_CONSENSUS_MAX_AGE_DAYS as FV_MAX_AGE_DAYS  # noqa: E402
SPLIT_SHARE_JUMP = 1.5      # diluted shares x1.5 or /1.5 with no split history = a split


def remember_consensus_fv(ff, val, today):
    """Store the FV this refresh computed when it had an analyst path. A row without one
    keeps whatever carry_consensus_fv left (or nothing)."""
    from domain.engine.deep_v82 import consensus_growth_path
    fv = getattr(val, "anchor_value", None)
    if not consensus_growth_path(ff) or not fv or fv <= 0:
        return None
    src = str((ff.provenance or {}).get("rev_growth_path") or "consensus")
    ff.fv_consensus_last = {"value": round(float(fv), 4), "date": str(today)[:10], "source": src,
                            "shares": ff.shares_diluted}
    return ff.fv_consensus_last


def carry_consensus_fv(ff, prev, today, splits=None):
    """Copy the previous refresh's record into ff, or drop it. Returns (record or None,
    why-dropped or None). Expired (> FV_MAX_AGE_DAYS) -> dropped. A split after the
    record's date (Yahoo history, [(ex-date, ratio)]) -> value / ratio, shares x ratio. No
    split history and the share count jumped by SPLIT_SHARE_JUMP or more -> dropped: an
    unadjusted per-share value is never used."""
    rec = (prev or {}).get("fv_consensus_last") if isinstance(prev, dict) else None
    ff.fv_consensus_last = None
    if not isinstance(rec, dict) or not rec.get("value"):
        return None, None
    a = age_days(rec.get("date"), today if isinstance(today, dt.date) else date_of(today))
    if a is None or a < 0 or a > FV_MAX_AGE_DAYS:
        return None, f"expired ({rec.get('date')}, {a} days > {FV_MAX_AGE_DAYS})"
    rec = dict(rec)
    day = str(rec.get("date"))[:10]
    if splits is not None:
        after = [(d, r) for d, r in splits if str(d)[:10] > day and r and r > 0]
        for d, r in after:
            rec["value"] = rec["value"] / r
            if rec.get("shares"):
                rec["shares"] = rec["shares"] * r
        if after:
            rec["split_adjusted"] = [[str(d)[:10], r] for d, r in after]
    old, new = rec.get("shares"), ff.shares_diluted
    if old and new and old > 0 and not (1 / SPLIT_SHARE_JUMP < new / old < SPLIT_SHARE_JUMP):
        return None, (f"share count {old / 1e6:,.0f}M -> {new / 1e6:,.0f}M since {day} with no split "
                      f"in the history - an unadjusted per-share value is not reused")
    ff.fv_consensus_last = rec
    return rec, None


def subset(facts):
    """The part of a facts dict the two last-good readers above use: what the
    watchlist keeps between runs (it stores no full facts)."""
    if not isinstance(facts, dict):
        return {}
    out = {k: facts.get(k) for k in ("rev_growth_path", "consensus_as_of", "fwd_growth_y1",
                                     "n_analysts", "fwd_growth_near", "n_analysts_y2",
                                     "fwd_growth_far", "forward_eps", "forward_eps_as_of",
                                     "fv_consensus_last")}
    out["revenue_annuals_dated"] = sorted(facts.get("revenue_annuals_dated") or [], reverse=True)[:1]
    prov = facts.get("provenance") or {}
    out["provenance"] = {k: prov[k] for k in ("rev_growth_path", "forward_eps") if k in prov}
    return out
