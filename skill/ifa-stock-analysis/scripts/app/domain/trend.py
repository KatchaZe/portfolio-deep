"""
trend — the 5-year performance strip (T5). Pure; no network, no config, no I/O.

Answers one question per row: *is this getting better year after year, or was last
year a good year?* Every DEEP subscore is a one- or two-period snapshot, so a company
whose free cash flow has fallen four years running scores exactly like one whose FCF is
compounding, as long as the latest ratio looks the same.

Five rows, in the order Damodaran reads a business:

    revenue      -> is demand growing
    gross margin -> pricing power (can it charge more than it costs to make)
    op margin    -> operating leverage (does scale reach the bottom line)
    FCF          -> does the accounting profit become owner cash
    ROIC         -> the moat itself: return on capital vs its cost, year by year

TWO RULES THIS MODULE EXISTS TO ENFORCE
---------------------------------------
1. **Align on the fiscal-year DATE, never on list position.** SEC tags cover different
   spans of history — MSFT files GrossProfit for 18 years and revenue for 10 — so
   `gross_profit_annuals[i] / revenue_annuals[i]` would divide FY2025 profit by FY2017
   revenue and call it a margin. Every series here arrives dated and is joined on the
   date.

2. **Show only years where BOTH legs are filed.** A ratio built from a half-filed year
   is worse than a missing point, because a gap is visible and a wrong point is not.
   Each row therefore reports `n`, how many years it actually found, and the UI
   prints it.

Everything is derived from SEC 10-K figures, so the values are the audited GAAP ones,
not the adjusted numbers a company presents on its earnings call.
"""
import datetime as dt

from domain.facts import DEFAULT_TAX_RATE, blended_tax_rate

# how far apart the first and last point must be before a row is called a trend
CAGR_FLAT_PCT = 2.0        # revenue / FCF: |CAGR| <= 2%/yr reads as flat
MARGIN_FLAT_PP = 1.0       # margins / ROIC: |change| <= 1pp over the window reads as flat
# ΔIC must be this fraction of the starting capital base before incremental ROIC means
# anything. Below it the denominator is noise and the ratio explodes.
MIN_IC_DELTA_FRAC = 0.05
MAX_YEARS = 5
INC_MIN_YEARS = 3   # year-ends an incremental-ROIC window needs: two years of new capital (E71, E75)


def _pairs(dated):
    """[[FY_end, value], …] -> {FY_end: value}, ignoring malformed rows."""
    out = {}
    for item in dated or []:
        try:
            d, v = item[0], item[1]
        except (TypeError, IndexError):
            continue
        if isinstance(d, str) and isinstance(v, (int, float)):
            out[d] = float(v)
    return out


def year_before(end, ends, tol_days=25):
    """The quarter-end ~365 days before `end` (within ±tol_days), or None.
    Matches by date (not position) so a gap in the quarterly series can't pair
    the wrong quarters."""
    try:
        target = dt.date.fromisoformat(end) - dt.timedelta(days=365)
    except Exception:
        return None
    best, gap = None, tol_days + 1
    for e in ends:
        if e == end:
            continue
        try:
            g = abs((dt.date.fromisoformat(e) - target).days)
        except Exception:
            continue
        if g <= tol_days and g < gap:
            gap, best = g, e
    return best


def _window(dates, years=MAX_YEARS):
    """The most recent CONSECUTIVE run of fiscal-year ends, at most `years` long,
    OLDEST first (left-to-right on a chart).

    Contiguity is the point. AVGO files no long-term debt tag for FY2022-24, so those
    years drop out of the invested-capital series and a plain "last five available"
    window returned 2018, 2019, 2020, 2021, 2025 — which a sparkline then draws as one
    smooth line, turning a three-year hole into apparent continuity and a 4-year jump
    into a 1-year step. A trend across a gap is not a trend. Walk back from the newest
    year and stop at the first break; the row then honestly reports how few years it has."""
    ds = sorted(dates, reverse=True)
    if not ds:
        return []
    run = [ds[0]]
    for d in ds[1:]:
        try:
            if int(run[-1][:4]) - int(d[:4]) != 1:
                break
        except (TypeError, ValueError):
            break
        run.append(d)
        if len(run) >= years:
            break
    return list(reversed(run))


FY_STEP_DAYS = (330, 400)        # consecutive fiscal-year ends, 52/53-week years included


def _window_by_date(dates, years=MAX_YEARS):
    """_window with contiguity measured in DAYS between consecutive year ends instead of
    calendar-year numbers. A 52/53-week filer's FY2024 can end 2025-01-03 (EXEL) and its
    FY2022 2023-01-01 beside FY2023's 2023-12-31 (JNJ): the year numbers skip or repeat
    while the fiscal years are contiguous. A real filing gap (> 400 days) still breaks it."""
    ds = sorted(dates, reverse=True)
    if not ds:
        return []
    run = [ds[0]]
    for d in ds[1:]:
        try:
            gap = (dt.date.fromisoformat(run[-1][:10]) - dt.date.fromisoformat(d[:10])).days
        except (TypeError, ValueError):
            break
        if not FY_STEP_DAYS[0] <= gap <= FY_STEP_DAYS[1]:
            break
        run.append(d)
        if len(run) >= years:
            break
    return list(reversed(run))


def _cagr_pct(points):
    """Compound annual growth across the window, oldest->newest. None unless the
    starting value is positive: a CAGR out of zero or a loss is not a growth rate,
    it is a division by something that has no scale."""
    if len(points) < 2:
        return None
    first, last = points[0]["v"], points[-1]["v"]
    n = len(points) - 1
    if first is None or last is None or first <= 0 or last <= 0:
        return None
    return round(((last / first) ** (1.0 / n) - 1) * 100, 1)


def _delta(points):
    """Newest minus oldest value across the window, None below 2 points."""
    return round(points[-1]["v"] - points[0]["v"], 1) if len(points) >= 2 else None


def _direction(summary, flat_band):
    if summary is None:
        return None
    if summary > flat_band:
        return "up"
    if summary < -flat_band:
        return "down"
    return "flat"


def _row(key, label, unit, points, summary, summary_label, flat_band, note=None,
         summary_unit="pp"):
    """`summary_unit` is the unit of the SUMMARY, not of the row. The ROIC row's summary
    is a return on added capital ("%"), not a change in ROIC ("pp"); only the backend
    knows which it computed, so it says so."""
    return {"key": key, "label": label, "unit": unit,
            "points": points, "n": len(points),
            "summary": summary, "summary_label": summary_label,
            "summary_unit": summary_unit,
            "direction": _direction(summary, flat_band), "note": note}


def _money_row(key, label, series, years, note=None):
    pts = [{"fy": d[:4], "end": d, "v": series[d]} for d in _window(series, years) if d in series]
    return _row(key, label, "money", pts, _cagr_pct(pts), "CAGR", CAGR_FLAT_PCT, note,
                summary_unit="%")          # a growth RATE


def _margin_row(key, label, num, den, years, note=None):
    """Margin per year = numerator / denominator, joined on the fiscal-year date.
    Years where either side is missing, or revenue is not positive, are dropped."""
    common = [d for d in _window(sorted(set(num) & set(den)), years) if den[d] > 0]
    pts = [{"fy": d[:4], "end": d, "v": round(num[d] / den[d] * 100, 1)} for d in common]
    return _row(key, label, "pct", pts, _delta(pts), "Δ 5y", MARGIN_FLAT_PP, note,
                summary_unit="pp")         # a CHANGE in margin


def free_cash_flow(cfo_dated, capex_dated, sbc_dated=None):
    """FCF = cash from operations - capital expenditure - stock-based compensation.

    Both of the first two legs are required. Capex alone would understate FCF for a
    year the company did not file it, which is the direction that flatters — and the
    only reason to look at FCF at all is that it is harder to flatter than earnings.

    SBC is deducted because it is a real expense (Damodaran) and CFO adds it back as a
    non-cash item by construction, so "CFO - capex" hands the cost back to the company
    (AXON's reported $0.1B FCF is -$0.5B once SBC is charged). This is not a double
    count with the forward-EPS dilution charge: that adjusts a non-GAAP EPS with SBC
    removed, this adjusts a cash aggregate with SBC added back.

    `sbc_dated` is optional: a year the filer does not tag SBC is left unadjusted
    rather than dropped, and the caller states which basis it got."""
    cfo, capex = _pairs(cfo_dated), _pairs(capex_dated)
    sbc = _pairs(sbc_dated) if sbc_dated else {}
    return {d: cfo[d] - capex[d] - (sbc.get(d) or 0.0) for d in set(cfo) & set(capex)}


def gross_profit(gross_dated, revenue_dated, cost_dated):
    """Filed gross profit where the company reports the subtotal; revenue - cost of
    revenue where it does not (ABBV and much of pharma file the cost line only).
    Never mixes the two within one series — a switch mid-history would put a
    definitional break in the middle of the trend."""
    filed = _pairs(gross_dated)
    if len(filed) >= 2:
        return filed, "filed GrossProfit"
    rev, cost = _pairs(revenue_dated), _pairs(cost_dated)
    derived = {d: rev[d] - cost[d] for d in set(rev) & set(cost) if rev[d] > 0}
    if len(derived) >= 2:
        return derived, "derived: revenue - cost of revenue"
    return {}, "not filed"


def roic_series(oi_dated, ic_components, tax_rate):
    """ROIC per fiscal year = NOPAT / invested capital, both measured at the same
    year-end.

    Tax is held at the CURRENT effective rate across the whole window rather than
    recomputed per year. Two reasons: the per-year pretax tag is missing for many
    filers (MSFT files 6 years against 18 of operating income), and a constant rate
    keeps the SHAPE of the series about the business instead of about tax law — the
    same argument the FX conversion already makes for a constant spot rate. Absolute
    levels for older years are therefore approximate; the trend is not.

    Years where invested capital is <= 0 are dropped, not floored: a company whose
    cash exceeds debt plus equity has no meaningful denominator, and inventing one is
    what REV-2 removed from the engine."""
    oi = _pairs(oi_dated)
    out = {}
    for d, comp in (ic_components or {}).items():
        if d not in oi or not isinstance(comp, dict):
            continue
        eq, cash, debt = comp.get("equity"), comp.get("cash"), comp.get("debt") or 0
        if eq is None or cash is None:
            continue
        ic = debt + eq + (comp.get("beside_equity") or 0) - cash
        if ic > 0:
            out[d] = {"roic": oi[d] * (1 - tax_rate) / ic * 100, "nopat": oi[d] * (1 - tax_rate), "ic": ic}
    return out


def asset_light_years(oi_dated, ic_components):
    """{fiscal-year end: earned} for the years invested capital (debt + equity - cash)
    is zero or negative (CELH FY2022-24, cash above debt + equity): roic_series drops
    them (no denominator). earned = positive operating income: the business earns on no
    net capital, a year the moat test counts as beating the cost of capital; a loss
    year still counts, as one that did not (D29, audit 2026-12-13)."""
    oi = _pairs(oi_dated)
    out = {}
    for d, comp in (ic_components or {}).items():
        if d not in oi or not isinstance(comp, dict) or oi[d] is None:
            continue
        eq, cash, debt = comp.get("equity"), comp.get("cash"), comp.get("debt") or 0
        if eq is not None and cash is not None and debt + eq + (comp.get("beside_equity") or 0) - cash <= 0:
            out[d] = oi[d] > 0
    return out


def incremental_window(roic_map, years=MAX_YEARS):
    """The window incremental ROIC is measured over: the newest contiguous run of at
    most `years` year-ends, starting at the first year with positive NOPAT in it
    (E71). Starting in a loss year refuses the measure (see incremental_roic_pct), so
    without the trim more history could remove a real penalty: AXON's window moved
    back to the loss year FY2021 and its capital added FY2022-25 went unscored.
    Returns [] when fewer than INC_MIN_YEARS year-ends remain."""
    win = _window(roic_map, years=years)
    while win and roic_map[win[0]]["nopat"] <= 0:
        win = win[1:]
    return win if len(win) >= INC_MIN_YEARS else []


def incremental_roic_pct(roic_map, dates):
    """Return on the capital added ACROSS the window: ΔNOPAT / ΔIC.

    Damodaran's point is that average ROIC is a legacy number — it is dominated by
    capital deployed years ago — so a business losing its moat keeps reporting a
    healthy ROIC long after new investment has stopped earning. The incremental figure
    is what the LATEST capital earns, and it turns first.

    Measured across the whole window rather than year by year on purpose: a single
    year's ΔIC can be near zero (or negative, after buybacks), and dividing by it
    produces four-digit nonsense. Returns None when the capital
    base barely moved, because then there is no incremental return to speak of."""
    if len(dates) < 2:
        return None, "ต้องมีอย่างน้อย 2 ปี"
    a, b = roic_map.get(dates[0]), roic_map.get(dates[-1])
    if not a or not b:
        return None, "ข้อมูลทุนไม่ครบ"
    d_ic, d_nopat = b["ic"] - a["ic"], b["nopat"] - a["nopat"]
    if d_ic <= a["ic"] * MIN_IC_DELTA_FRAC:
        return None, "ฐานทุนแทบไม่เปลี่ยน — วัดผลตอบแทนของทุนใหม่ไม่ได้"
    # Incremental ROIC assumes the extra profit came from the extra capital. From a
    # loss-making start the numerator is dominated by fixing the old business (HIMS:
    # NOPAT -99.9M -> +91.7M on +49.5M capital read as "387%"), the same reason
    # _cagr_pct refuses a non-positive start.
    if a["nopat"] <= 0:
        return None, ("NOPAT ตั้งต้นติดลบ — กำไรที่เพิ่มมาจากการพลิกขาดทุน "
                      "ไม่ใช่ผลตอบแทนของทุนที่ใส่เพิ่ม")
    return round(d_nopat / d_ic * 100, 1), None


def _is_current(points, latest_fy, max_lag_years=1):
    """A row may only appear if its newest point is close to the newest fiscal year in
    the strip. ORCL tags CostOfRevenue for four years ending 2018 — deriving a gross
    margin from it produced a perfectly real row reading "2017: 60.9% · 2018: 61.7%"
    inside a panel headed "5 ปีล่าสุด". Old data presented as current is worse than no
    data, because nothing on screen says it is eight years stale."""
    if not points or not latest_fy:
        return False
    try:
        return int(latest_fy) - int(points[-1]["fy"]) <= max_lag_years
    except (TypeError, ValueError):
        return False


def _get(f, name, default=None):
    """Read a field from a FinancialFacts object or the dict the store round-trips.
    portfolio_view reads JSON while analyze_row holds the object, and a watchlist row
    and a holding row must show the SAME strip."""
    if isinstance(f, dict):
        v = f.get(name, default)
    else:
        v = getattr(f, name, default)
    return default if v is None else v


def _tax_rate(f):
    """Effective tax rate from either shape, with FinancialFacts' own 0-60% guard."""
    if not isinstance(f, dict):
        return f.tax_rate
    r, w = blended_tax_rate(f.get("income_before_tax"), f.get("tax_expense"), f.get("revenue"))
    if w > 0:
        return r
    return f.get("tax_rate") if isinstance(f.get("tax_rate"), (int, float)) else DEFAULT_TAX_RATE


def _revenue_row(rev, years):
    if len(rev) >= 2:
        return _money_row("revenue", "รายได้", rev, years)
    return None


def _gross_margin_row(f, rev, years):
    gp, gp_src = gross_profit(_get(f, "gross_profit_annuals_dated"),
                              _get(f, "revenue_annuals_dated"),
                              _get(f, "cost_of_revenue_annuals_dated"))
    if gp and rev:
        return _margin_row("gross_margin", "Gross margin", gp, rev, years, note=gp_src)
    return None


def _op_margin_row(oi, rev, years):
    if oi and rev:
        return _margin_row("op_margin", "Op margin", oi, rev, years,
                           note="EBIT ตามงบ (GAAP) — บริษัทอาจประกาศเป็น adjusted")
    return None


def _fcf_row(f, years):
    sbc = _get(f, "sbc_annuals_dated")
    fcf = free_cash_flow(_get(f, "cfo_annuals_dated"), _get(f, "capex_annuals_dated"), sbc)
    if len(fcf) < 2:
        return None
    note = ("CFO − capex − SBC (SBC เป็นค่าใช้จ่ายจริง — CFO บวกกลับไว้)"
            if sbc else "CFO − capex (ยังไม่หัก SBC — filer ไม่ได้แท็กไว้)")
    return _money_row("fcf", "Free cash flow", fcf, years, note=note)


def _roic_row(f, years):
    """The headline is the INCREMENTAL return when it can be measured, because that is
    the moat signal; the sparkline still shows the level. Otherwise the change in level,
    so the row is never blank."""
    rmap = roic_series(_get(f, "operating_income_annuals_dated"),
                       _get(f, "ic_components_dated", {}), _tax_rate(f))
    if len(rmap) < 2:
        return None
    win = _window(rmap, years)
    pts = [{"fy": d[:4], "end": d, "v": round(rmap[d]["roic"], 1)} for d in win]
    inc_win = incremental_window(rmap, years)
    inc, why = (incremental_roic_pct(rmap, inc_win) if inc_win
                else (None, "มีปีที่ NOPAT เป็นบวกไม่ถึง %d ปีติดกัน" % INC_MIN_YEARS))
    if inc is None:
        return _row("roic", "ROIC", "pct", pts, _delta(pts), "Δ 5y", MARGIN_FLAT_PP,
                    note=f"incremental ROIC: {why}",
                    summary_unit="pp")  # fell back to the CHANGE in level
    row = _row("roic", "ROIC", "pct", pts, inc, "ทุนใหม่", MARGIN_FLAT_PP,
               note=f"เส้น = ROIC รายปี · ตัวเลข = ผลตอบแทนของทุนที่ใส่เพิ่ม {len(inc_win)} ปีนี้",
               summary_unit="%")   # a RETURN on the capital added, not a delta
    # new capital vs the legacy average: the comparison Damodaran cares about
    row["vs_average_pp"] = round(inc - pts[-1]["v"], 1)
    return row


def _lag_months(as_of, today):
    if not as_of:
        return None
    try:
        ref = today or dt.date.today()
        return round((ref - dt.date.fromisoformat(as_of)).days / 30.44, 1)
    except (TypeError, ValueError):
        return None


def _period(rows, years, today):
    """Which fiscal years the strip covers, and how far TTM has moved past them.

    Every figure is a 10-K FISCAL YEAR while the valuation beside it runs on TTM (AVGO's
    strip says $63.9B revenue next to a card valuing $75.5B). A TTM strip was rejected:
    ASML, NVO and TSM file no quarters to SEC, and TTM margins would be stitched from
    quarters, the clock-mixing fault this repo removed. The backend states the period so
    a test can check it, instead of the dashboard deriving it."""
    n_max = max(r["n"] for r in rows)
    ends = sorted({p["end"] for r in rows for p in r["points"]})
    as_of = ends[-1] if ends else None
    return {"years": n_max,
            "source": "SEC 10-K (GAAP)",
            "as_of": as_of,                       # fiscal-year END of the newest point
            "fy_from": ends[0][:4] if ends else None,
            "fy_to": as_of[:4] if as_of else None,
            "lag_months": _lag_months(as_of, today),
            "partial": any(r["n"] < min(years, n_max) for r in rows)}


def build(f, years=MAX_YEARS, today=None):
    """Facts (object or stored dict) -> the trend strip. Returns {} when nothing at
    all could be built, so a caller can simply not render the section."""
    rev = _pairs(_get(f, "revenue_annuals_dated"))
    oi = _pairs(_get(f, "operating_income_annuals_dated"))
    # every row's staleness is measured against the newest income-statement year
    latest = max((d[:4] for d in list(rev) + list(oi)), default=None)
    candidates = (_revenue_row(rev, years), _gross_margin_row(f, rev, years),
                  _op_margin_row(oi, rev, years), _fcf_row(f, years), _roic_row(f, years))
    rows = [r for r in candidates
            if r is not None and r["n"] >= 2 and _is_current(r["points"], latest)]
    if not rows:
        return {}
    return {"rows": rows, **_period(rows, years, today)}
