"""
Damodaran's reality check on a story (D37, audit 2026-12-13): the revenue the DCF reaches
in its last explicit year, as a share of the market it sells into.

    market today   the Damodaran industry's total revenue (US SEC filers, the peer panel's
                   industry_share). Calendar years first; when that reading warns, the big
                   rivals' last twelve months replace their calendar year, so a market that
                   has grown since (chips in 2026) is not read a year late
    rivals' growth that total WITHOUT the target, compounded over the panel's years (the
                   target's own surge must not grow its market), never below the DCF's
                   stable growth rate; the text says when that floor is what is used
    share in yr N  DCF revenue in year N / (rivals today x (1 + growth)^N + that revenue)

A warning when the share more than doubles (SHARE_X) and ends at SHARE_FLOOR or more, or ends
above SHARE_MAX after rising SHARE_RISE: the story needs that much more of the market. A firm
that already holds the share its story asks for (GOOGL, 62% to 64%) is not warned about. The
market is US SEC filers only, so a firm whose rivals list abroad (NVDA vs TSMC, Samsung) reads
a share above its global one: the check is a prompt to look, not a verdict. Display only.
Pure: no I/O.
"""

SHARE_X = 2.0
SHARE_MAX, SHARE_RISE = 0.50, 0.10
SHARE_FLOOR = 0.05      # below this end share a doubling is a small firm growing, not a story to check
RIVAL_COVER, RIVAL_MAX = 0.90, 12       # the rivals read on twelve months: this much of their revenue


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


def big_rivals(industry_share, target_cik):
    """CIKs of the largest rivals, most revenue first, until RIVAL_COVER of it or RIVAL_MAX."""
    rows = [(m.get("revenue_now") or 0, m["cik"]) for m in ((industry_share or {}).get("chart") or {}).get("members") or []
            if m.get("cik") and m["cik"] != target_cik]
    total, got, out = sum(r for r, _ in rows), 0.0, []
    for rev, cik in sorted(rows, reverse=True):
        if got >= RIVAL_COVER * total or len(out) >= RIVAL_MAX:
            break
        out.append(cik)
        got += rev
    return out


def check(dcf, industry_share, revenue_annuals_dated, g_stable, industry=None, revenue_ttm=None, rivals_ttm=None):
    """{share_now, share_end, year, market_now, market_end, growth, warn, text} or None.
    `revenue_ttm` and `rivals_ttm` {cik: revenue} put today on the last twelve months; a rival
    missing from it keeps its calendar year."""
    path = (dcf or {}).get("path") or []
    sh = industry_share or {}
    if not path or not sh.get("target_share"):
        return None
    ser = _series(sh, revenue_annuals_dated)
    if not ser:
        return None
    ys = sorted(ser)
    total, rivals = ser[ys[-1]]
    own, clock = total - rivals, f"ปีงบ CY{ys[-1]}"
    if revenue_ttm and rivals_ttm:
        filed = {m.get("cik"): m.get("revenue_now") or 0 for m in (sh.get("chart") or {}).get("members") or []}
        rivals += sum(v - filed.get(c, 0) for c, v in rivals_ttm.items())
        own, clock = revenue_ttm, f"จาก 12 เดือนล่าสุดของคู่แข่งรายใหญ่ {len(rivals_ttm)} ราย"
    share_now = own / (own + rivals)
    growth = None
    if len(ys) >= 3 and ser[ys[0]][1] > 0:
        growth = (ser[ys[-1]][1] / ser[ys[0]][1]) ** (1 / (ys[-1] - ys[0])) - 1
    floor = g_stable or 0.0
    g = max(floor if growth is None else growth, floor)
    last = path[-1]
    n = last.get("year") or len(path)
    market_end = rivals * (1 + g) ** n + last["revenue"]
    if market_end <= 0:
        return None
    share_end = last["revenue"] / market_end
    warn = (share_end > SHARE_X * share_now and share_end >= SHARE_FLOOR
            or share_end > SHARE_MAX and share_end - share_now >= SHARE_RISE)
    grow = f"{g*100:.1f}%/ปี"
    if growth is None or growth < g:
        grow += " ซึ่งเป็นค่าขั้นต่ำ" + ("" if growth is None else f" วัดจริงได้ {growth*100:.1f}%")
    text = (f"DCF ต้องการให้ครองตลาด {industry or 'อุตสาหกรรมนี้'} {share_end*100:.0f}% ในปีที่ {n} "
            f"(วันนี้ {share_now*100:.0f}%) ถ้าคู่แข่งโตรวม {grow} · รายได้วันนี้นับ{clock} "
            f"เฉพาะบริษัทที่ยื่นงบกับ SEC")
    if warn:
        text = "⚠ " + text
    return {"share_now": round(share_now, 4), "share_end": round(share_end, 4), "year": n,
            "market_now": round(own + rivals, 0), "market_end": round(market_end, 0),
            "growth": round(g, 4), "growth_measured": None if growth is None else round(growth, 4),
            "ttm": bool(revenue_ttm and rivals_ttm), "warn": bool(warn), "text": text,
            "src": "Damodaran (story vs market size); market = Damodaran industry, US SEC filers"}
