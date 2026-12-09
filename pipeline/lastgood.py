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


# data-quality warns that put the fair value's own level in doubt; the other warns are
# structural and the row is rated on the same FV today (pristine store: interim_not_used on
# NVO / ASML / TSM, sec_filing_missing on TSM, gap_invested_capital on AVGO / CELH - gating on
# them would leave 5 of 14 rated consensus holdings, NVO among the K9 residual, with no memory)
FV_DOUBT_WARNS = ("stale_financials", "no_fiscal_year")


def remember_block_reason(ff, val):
    """Why this refresh's FV must not become the remembered value (E171), or None. Only a
    value the app itself stands behind is kept: a NOT RATED row, a primary FV flagged as an
    outlier against the other methods, a data-quality block, or a warn in FV_DOUBT_WARNS
    leaves the previous record in place."""
    from domain.engine.deep_v82 import consensus_growth_path, NOT_RATED
    fv = getattr(val, "anchor_value", None)
    if not consensus_growth_path(ff):
        return "no analyst path"
    if not fv or fv <= 0:
        return "no fair value"
    if getattr(val, "recommendation", None) == NOT_RATED:
        return "NOT RATED"
    if ((getattr(val, "key_metrics", None) or {}).get("fv_outlier") or {}).get("flag"):
        return "fair value flagged as an outlier against the other methods"
    from pipeline import dataquality
    for d in dataquality.assess(ff):
        if d["severity"] == "block" or (d["severity"] == "warn" and d["code"] in FV_DOUBT_WARNS):
            return f"data quality {d['severity']}: {d['code']}"
    return None


def remember_consensus_fv(ff, val, today):
    """Store the FV this refresh computed on an analyst path (after the outlier mark: the
    callers are commit_fundamentals and watchlist.analyze_row). Dated with the consensus
    read date (consensus_as_of: today for a live read, the original read for a last-good
    path, E172), so the 180 days run from the live read. Carries the engine build (kept on a
    build change, E171). A blocked refresh keeps whatever carry_consensus_fv left."""
    import config
    if remember_block_reason(ff, val):
        return None
    fv = val.anchor_value
    src = str((ff.provenance or {}).get("rev_growth_path") or "consensus")
    day = str(ff.consensus_as_of or today)[:10]
    # computed_on: the refresh that computed the value, so every split up to it is already
    # in the value and the share count (E175); unc_rating: the consensus model's uncertainty
    # rating, which P's bands use while the record is in force (E176); young_unc_w: the
    # young-DCF cap weight, the floor of the no-consensus one while the record is in force
    ff.fv_consensus_last = {"value": round(float(fv), 4), "date": day, "source": src,
                            "shares": ff.shares_diluted, "build": config.BUILD,
                            "computed_on": str(today)[:10],
                            "unc_rating": (getattr(val, "uncertainty", None) or {}).get("rating"),
                            # E186: the young-DCF Price-cap weight the consensus model applied
                            "young_unc_w": (getattr(val, "key_metrics", None) or {}).get("young_uncertain_w")}
    return ff.fv_consensus_last


def carry_consensus_fv(ff, prev, today, splits=None):
    """Copy the previous refresh's record into ff, or drop it. Returns (record or None,
    why-dropped or None). Expired (> FV_MAX_AGE_DAYS after its consensus date) -> dropped.
    Each split in the Yahoo history ([(ex-date, ratio)]) dated after the record and on or
    before today is applied ONCE: value / ratio, shares x ratio, and the split is listed in
    split_adjusted, which later carries read so they never apply it again (E170). Diluted
    shares off the record's by SPLIT_SHARE_JUMP or more after that -> dropped: an
    unadjusted per-share value is never used."""
    rec = (prev or {}).get("fv_consensus_last") if isinstance(prev, dict) else None
    ff.fv_consensus_last = None
    if not isinstance(rec, dict) or not rec.get("value"):
        return None, None
    tday = today if isinstance(today, dt.date) else date_of(today)
    a = age_days(rec.get("date"), tday)
    if a is None:
        return None, f"unreadable record date ({rec.get('date')!r})"
    if a < 0 or a > FV_MAX_AGE_DAYS:
        return None, f"expired ({str(rec.get('date'))[:10]}, {a} days > {FV_MAX_AGE_DAYS})"
    rec = dict(rec)
    day = str(rec.get("date"))[:10]
    # splits on or before the refresh that computed the value are already in it (E175): a
    # last-good path read before a split is dated with that read, not with the computation
    ref = str(rec.get("computed_on") or day)[:10]
    done = [[str(d)[:10], float(r)] for d, r in (rec.get("split_adjusted") or [])]
    seen = {(d, round(r, 4)) for d, r in done}          # rounded: a re-fetched 1.2500000001 is 1.25
    if splits is not None:
        for d, r in splits:
            d = str(d)[:10]
            if not r or r <= 0 or d <= ref or (tday and d > tday.isoformat()) or (d, round(float(r), 4)) in seen:
                continue
            rec["value"] = rec["value"] / r
            if rec.get("shares"):
                rec["shares"] = rec["shares"] * r
            done.append([d, float(r)])
            seen.add((d, round(float(r), 4)))
    if done:
        rec["split_adjusted"] = done
    old, new = rec.get("shares"), ff.shares_diluted
    if old and new and old > 0 and not (1 / SPLIT_SHARE_JUMP < new / old < SPLIT_SHARE_JUMP):
        return None, (f"share count {old / 1e6:,.0f}M -> {new / 1e6:,.0f}M since {day} not explained "
                      f"by the split history - an unadjusted per-share value is not reused")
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
