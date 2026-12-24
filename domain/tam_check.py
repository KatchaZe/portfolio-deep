"""
Damodaran's reality check on a story (D37, audit 2026-12-13): the revenue the DCF reaches
in its last explicit year, as a share of the market it sells into.

    market today   the Damodaran industry's total revenue (US SEC filers, the peer panel's
                   industry_share: the target's revenue / its share, both of the fiscal
                   year SEC files under that calendar year)
    rivals' growth that total WITHOUT the target, compounded over the panel's years (the
                   target's own surge must not grow its market), never below the DCF's
                   stable growth rate
    share in yr N  DCF revenue in year N / (rivals today x (1 + growth)^N + that revenue)

A warning when the implied share is above SHARE_MAX, or more than SHARE_X times today's
once it reaches SHARE_FLOOR: the story needs that much more of the market. The market is
US SEC filers only, so a firm whose rivals list abroad (NVDA vs TSMC, Samsung) reads a
share above its global one: the check is a prompt to look, not a verdict. Display only.
Pure: no I/O.
"""

SHARE_X = 2.0
SHARE_MAX = 0.50
SHARE_FLOOR = 0.05      # below this end share a doubling is a small firm growing, not a story to check


def _series(sh, revenue_annuals_dated):
    """{year: (market total, market without the target)} where both are known.

    A share's year is SEC's frame (NVDA's CY2025 is the fiscal year ended 2026-01-25), so
    the revenue is matched on that fiscal year's end date, never on the date's own year."""
    by_end = {str(d): v for d, v in revenue_annuals_dated or []}
    ends = sh.get("target_frames_end") or {}
    out = {}
    for y, s in (sh.get("target_share") or {}).items():
        r = by_end.get(str(ends.get(y)))
        if s and s > 0 and r:
            total = r / s
            out[int(y)] = (total, total - r)
    return out


def check(dcf, industry_share, revenue_annuals_dated, g_stable, industry=None):
    """{share_now, share_end, year, market_now, market_end, growth, warn, text} or None."""
    path = (dcf or {}).get("path") or []
    sh = industry_share or {}
    if not path or not sh.get("target_share"):
        return None
    ser = _series(sh, revenue_annuals_dated)
    if not ser:
        return None
    y1 = max(ser)
    total_now, rivals_now = ser[y1]
    share_now = 1 - rivals_now / total_now
    ys = sorted(ser)
    growth = None
    if len(ys) >= 3 and ser[ys[0]][1] > 0:
        growth = (ser[ys[-1]][1] / ser[ys[0]][1]) ** (1 / (ys[-1] - ys[0])) - 1
    g = max(growth if growth is not None else (g_stable or 0.0), g_stable or 0.0)
    last = path[-1]
    n = last.get("year") or len(path)
    market_end = rivals_now * (1 + g) ** n + last["revenue"]
    if market_end <= 0:
        return None
    share_end = last["revenue"] / market_end
    warn = share_end > SHARE_MAX or (share_now > 0 and share_end > SHARE_X * share_now
                                     and share_end >= SHARE_FLOOR)
    text = (f"ปีที่ {n} ของ DCF รายได้ ${last['revenue']/1e9:,.0f}B = ส่วนแบ่ง {share_end*100:.0f}% "
            f"ของตลาด {industry or 'อุตสาหกรรม'} เฉพาะบริษัทที่ยื่นงบกับ SEC (วันนี้ {share_now*100:.0f}%, บริษัทอื่นโตรวม "
            f"{g*100:.1f}%/ปี จาก CY{ys[0]}-CY{ys[-1]})")
    if warn:
        text = "⚠ story ต้องการส่วนแบ่งตลาดเพิ่มมาก: " + text
    return {"share_now": round(share_now, 4), "share_end": round(share_end, 4), "year": n,
            "market_now": round(total_now, 0), "market_end": round(market_end, 0),
            "growth": round(g, 4), "growth_measured": None if growth is None else round(growth, 4),
            "warn": bool(warn), "text": text,
            "src": "Damodaran (story vs market size); market = Damodaran industry, US SEC filers"}
