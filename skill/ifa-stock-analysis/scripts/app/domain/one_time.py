"""Normalize TTM operating income for one-time charges before anything values it.

Damodaran values the operating income a business will keep earning, so charges that
describe the past, not the run-rate, come out of EBIT first:

  impairment        a write-down of capital already spent; no cash leaves this year and
                    the investment was counted when it was made. Always added back.
  restructuring     added back only when it does not recur. A charge filed in 3 of the
  acquired IPR&D    last 4 fiscal years at > 1% of revenue is how the firm operates
                    (Damodaran: a "one-time" charge every year is an operating expense).
                    A recurring charge that spikes above SPIKE_MULTIPLE x its own 4-year
                    median share of revenue has only the excess over that 3x added back
                    (E120, E126): 3x the median is what the firm's own run-rate can
                    explain, the rest is the deal, and the add-back rises from 0 (GILD
                    TTM acquired IPR&D $12.71B, 41% of revenue, vs a ~3.9% median:
                    Arcellx, Tubulis, Ouro in Q2 2026).
  one-time gain     the mirror (E79): a gain the filer's own lines put inside operating
                    income (sec_edgar.GAIN_TAGS) comes out, under the same recurrence rule
                    and the same cap.

Measured 2026-10-19 on PFE: impairments 4.94B and restructuring 1.09B sat inside a
10.8% margin, and its FCFF DCF read $0.76 a share. The reported figure is kept in
`operating_income_gaap`. Pure apart from the FinancialFacts it edits.
"""
RECURRING_YEARS, RECURRING_OF, RECURRING_MIN_SHARE = 3, 4, 0.01
# a guard on what a mis-tagged concept could do: the add-back never exceeds this share
# of revenue
MAX_ADDBACK_SHARE = 0.25
# the charges were deducted for tax, so the add-back comes back taxed at the marginal
# rate they saved (Damodaran's US marginal rate, sources.damodaran.MARGINAL_TAX_US)
ADDBACK_TAX_RATE = 0.25
# E120/E126: a recurring charge above this multiple of its own median share of revenue
# (the newest RECURRING_OF fiscal years) is a spike; only the excess over this multiple
# is added back, and the total add-back still stops at MAX_ADDBACK_SHARE of revenue
SPIKE_MULTIPLE = 3.0


def _recurs(dated, revenue_dated):
    rev = {d: v for d, v in (revenue_dated or [])}
    years = sorted(((d, v) for d, v in (dated or []) if d in rev and rev[d]),
                   reverse=True)[:RECURRING_OF]
    hits = sum(1 for d, v in years if v and v / rev[d] > RECURRING_MIN_SHARE)
    return hits >= RECURRING_YEARS


def _median_share(dated, revenue_dated):
    """Median of value / revenue over the newest RECURRING_OF fiscal years, or None."""
    import statistics
    rev = {d: v for d, v in (revenue_dated or [])}
    years = sorted(((d, v) for d, v in (dated or []) if d in rev and rev[d]),
                   reverse=True)[:RECURRING_OF]
    shares = [max(0.0, v or 0.0) / rev[d] for d, v in years]
    return statistics.median(shares) if shares else None


def spike_excess(value, revenue, median_share):
    """The part of a recurring charge above SPIKE_MULTIPLE x its run-rate (median share
    x revenue): max(0, value - 3 x run-rate). It rises from 0 at 3x with the charge (E126:
    excess over 1x once past 3x jumped from 0 to 2x the run-rate, +$2.38B GILD EBIT for a
    +$40M charge)."""
    if not value or value <= 0 or not revenue or revenue <= 0 or median_share is None:
        return 0.0
    return max(0.0, value - SPIKE_MULTIPLE * median_share * revenue)


def _gain(ff):
    """The TTM one-time gain to take out of EBIT (0.0 when none), flagging why not."""
    g = getattr(ff, "gain_ttm", None)
    if not g or g <= 0:
        return 0.0
    if _recurs(getattr(ff, "gain_annuals_dated", None), ff.revenue_annuals_dated):
        ff.flags.append(f"gain ${g/1e9:.2f}B kept in EBIT: it recurs (filed in {RECURRING_YEARS}+ "
                        f"of the last {RECURRING_OF} years), so it is operating income")
        return 0.0
    return g


def normalize_operating_income(ff):
    """Add the non-recurring charges back to ff.operating_income and take the
    non-recurring gains out (E79). Returns the net adjustment (0.0 when nothing applies)."""
    oi, rev = ff.operating_income, ff.revenue
    if oi is None or not rev or rev <= 0:
        return 0.0
    parts = []
    if ff.impairment_ttm and ff.impairment_ttm > 0:
        parts.append(("impairment", ff.impairment_ttm))
    for name, ttm, dated in (("restructuring", ff.restructuring_ttm, ff.restructuring_annuals_dated),
                             ("acquired IPR&D", ff.acquired_iprd_ttm, ff.acquired_iprd_annuals_dated)):
        if not ttm or ttm <= 0:
            continue
        if _recurs(dated, ff.revenue_annuals_dated):
            med = _median_share(dated, ff.revenue_annuals_dated)
            ex = spike_excess(ttm, rev, med)
            if ex > 0:
                ff.flags.append(f"{name} ${ttm/1e9:.2f}B recurs but spikes "
                                f"{ttm/(med*rev):.1f}x its {RECURRING_OF}-year median "
                                f"({med:.1%} of revenue): ${(ttm-ex)/1e9:.2f}B kept in EBIT "
                                f"({SPIKE_MULTIPLE:.0f}x the run-rate), the ${ex/1e9:.2f}B "
                                f"excess added back")
                parts.append((name + f" above {SPIKE_MULTIPLE:.0f}x its median", ex))
                continue
            ff.flags.append(f"{name} ${ttm/1e9:.2f}B kept in EBIT: it recurs (filed in "
                            f"{RECURRING_YEARS}+ of the last {RECURRING_OF} years), so it is "
                            f"an operating cost")
            continue
        parts.append((name, ttm))
    total = sum(v for _, v in parts)
    gain = _gain(ff)
    if total <= 0 and gain <= 0:
        return 0.0
    capped = min(total, MAX_ADDBACK_SHARE * rev)
    taken = min(gain, MAX_ADDBACK_SHARE * rev)
    net = capped - taken
    ff.operating_income_gaap = oi
    ff.set("operating_income", oi + net,
           (ff.provenance.get("operating_income") or "sec")
           + (" + one-time add-back" if capped else "") + (" - one-time gain" if taken else ""))
    words = [f"+${v/1e9:.2f}B {n}" for n, v in parts] + ([f"-${taken/1e9:.2f}B one-time gain"] if taken else [])
    ff.flags.append("EBIT normalized: " + " ".join(words)
                    + (f" (capped at {MAX_ADDBACK_SHARE:.0%} of revenue)" if capped < total or taken < gain else "")
                    + f" -> margin {oi/rev:.1%} to {(oi+net)/rev:.1%}")
    return net


def annual_addbacks(f):
    """{fiscal-year end: net add-back} under the TTM rules, per year: that year's
    impairment always, restructuring and acquired IPR&D when the series does not recur
    (only a spike's excess over the median when it does, E120), the sum capped at MAX_ADDBACK_SHARE of that year's revenue; less that year's
    non-recurring gain inside EBIT (E79), capped the same way. Negative for a gain year."""
    rev = {d: v for d, v in (f.revenue_annuals_dated or [])}
    parts = [dict(f.impairment_annuals_dated or [])]
    for dated in (f.restructuring_annuals_dated, f.acquired_iprd_annuals_dated):
        if not dated:
            continue
        if not _recurs(dated, f.revenue_annuals_dated):
            parts.append(dict(dated))
        else:
            # the same spike rule as the TTM (E120), on one median for every year
            med = _median_share(dated, f.revenue_annuals_dated)
            parts.append({d: spike_excess(v, rev.get(d), med) for d, v in dated})
    gains = getattr(f, "gain_annuals_dated", None)
    gains = {} if not gains or _recurs(gains, f.revenue_annuals_dated) else dict(gains)
    out = {}
    for d, r in rev.items():
        total = sum(max(0.0, p.get(d) or 0.0) for p in parts)
        gain = max(0.0, gains.get(d) or 0.0)
        if (total > 0 or gain > 0) and r and r > 0:
            out[d] = min(total, MAX_ADDBACK_SHARE * r) - min(gain, MAX_ADDBACK_SHARE * r)
    return out


# E134: a quarter's add-back is its share of the add-back of a trailing year: the
# quarters ending within WINDOW_DAYS up to and including the window's end
WINDOW_DAYS = 300


def _window(dates, end):
    from datetime import date
    e = date.fromisoformat(str(end)[:10])
    return [d for d in dates if 0 <= (e - date.fromisoformat(str(d)[:10])).days <= WINDOW_DAYS]


def window_addbacks(f, end):
    """{quarter: net add-back} for the quarters of the trailing year ending at `end`
    (E134). The year's add-back follows the TTM rule on the sums of its quarters: an
    impairment always; restructuring and acquired IPR&D in full when the series does not
    recur, only the excess over 3x the 4-year median share of the year's revenue when it
    does (E120, E126); the sum capped at MAX_ADDBACK_SHARE of the year's revenue; less a
    one-time gain when the TTM's gain was taken out (E79), capped the same way. That
    add-back is then allocated to the quarters in proportion to each quarter's eligible
    charge (a recurring series: its own excess over 3x the median share of that quarter's
    revenue), so the quarters sum to the year's add-back and a quarter never gets more
    than it was charged. K4 capped each quarter at 25% of its own revenue: GILD's Q2 2026
    kept $9.6B of its $12.04B IPR&D and read -108% while the TTM added $7.75B back."""
    rq = getattr(f, "revenue_quarters", None) or {}
    qs = [d for d in _window([d for d in rq if rq.get(d)], end)]
    if not qs:
        return {}
    R = sum(rq[d] for d in qs)
    if R <= 0:
        return {}
    ann = f.revenue_annuals_dated
    series = [(dict(getattr(f, "impairment_quarters", None) or {}), None)]
    for q, dated in ((getattr(f, "restructuring_quarters", None), f.restructuring_annuals_dated),
                     (getattr(f, "acquired_iprd_quarters", None), f.acquired_iprd_annuals_dated)):
        if q:
            series.append((dict(q), _median_share(dated, ann) if _recurs(dated, ann) else None))
    alloc = {d: 0.0 for d in qs}
    parts = []
    for q, med in series:
        v = {d: max(0.0, q.get(d) or 0.0) for d in qs}
        if med is None:
            total, wts = sum(v.values()), v
        else:
            total = spike_excess(sum(v.values()), R, med)
            wts = {d: spike_excess(v[d], rq[d], med) for d in qs}
            if total > 0 and sum(wts.values()) <= 0:
                wts = v
        parts.append((total, wts))
    total = sum(t for t, _ in parts)
    if total > 0:
        scale = min(total, MAX_ADDBACK_SHARE * R) / total
        for t, wts in parts:
            sw = sum(wts.values())
            if t > 0 and sw > 0:
                for d in qs:
                    alloc[d] += t * wts[d] / sw * scale
    gains = getattr(f, "gain_quarters", None) or {}
    if gains and getattr(f, "gain_ttm", None) and not _recurs(getattr(f, "gain_annuals_dated", None), ann):
        g = {d: max(0.0, gains.get(d) or 0.0) for d in qs}
        G = sum(g.values())
        if G > 0:
            taken = min(G, MAX_ADDBACK_SHARE * R)
            for d in qs:
                alloc[d] -= taken * g[d] / G
    return {d: v for d, v in alloc.items() if v}


def quarter_addbacks(f):
    """{quarter end: net add-back} (E130, E134). A quarter inside the TTM window (the
    trailing year ending at the newest quarter) takes its share of that window's
    add-back; an older quarter its share of the add-back of the trailing year it ends,
    so the year-ago quarter is adjusted as the newest quarter of its own TTM. A fiscal
    Q4 is FY - 9M, so a year-end impairment lands in it. The trend test compared filed
    quarters before E130: ABBV read "up" because its Q3 2025 carried $2.68B of acquired
    IPR&D, AMCX's derived Q4 2025 its year-end impairment."""
    rq = getattr(f, "revenue_quarters", None) or {}
    ds = sorted(d for d in rq if rq.get(d))
    if not ds:
        return {}
    out = dict(window_addbacks(f, ds[-1]))
    inside = set(_window(ds, ds[-1]))
    for d in ds:
        if d not in inside:
            v = window_addbacks(f, d).get(d)
            if v:
                out[d] = v
    return out
