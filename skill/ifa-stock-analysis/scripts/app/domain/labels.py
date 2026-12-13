"""
The card's quality labels (D26 / D27, audit 2026-12-12): six separate readings in place of
one composite score, Morningstar-style. Display only: the rating reads the margin of safety
and its uncertainty bands, with one gate (ROIC < WACC -> at most HOLD), never these.

    moat              the one moat class (deep_v82.moat_class), with its note
    uncertainty       the rating the MoS bands were read on (one notch up without consensus)
    capital           capital allocation: incremental ROIC vs WACC, earnings quality, SBC
    health            financial health: Damodaran's synthetic rating band for the coverage
    growth            revenue growth, always beside whether it earns its cost of capital
    trend             operating trend: the 5-year op-margin and FCF directions

Each label is {"value", "text", "src"}; src says whose rule it is ("Damodaran" when the
cut-off is his, "app" when the app set it). Pure: no I/O.
"""

# Damodaran's synthetic rating (large non-financial firms): coverage >= 4.25 is A- or
# better, < 1.75 is B or worse (the SYNTH_SPREAD table in deep_v82)
HEALTH_GOOD_COVERAGE = 4.25
HEALTH_WEAK_COVERAGE = 1.75
# app rules for capital allocation
CAP_INC_POOR = -0.05             # incremental ROIC this far below WACC reads poor
SBC_POOR_PCT = 10.0              # SBC above this % of revenue reads poor (the app's SEVERE line)
SBC_GOOD_PCT = 5.0


def _lab(value, text, src):
    return {"value": value, "text": text, "src": src}


def moat(cls, note):
    th = {"wide": "กว้าง", "narrow": "แคบ", "none": "ไม่มี"}
    if cls is None:
        return _lab(None, "วัดไม่ได้ (ประวัติไม่ถึง 4 ปีติดกัน)", "app")
    return _lab(cls, f"Moat {th[cls]} · {note or ''}".strip(" ·"), "app")


def uncertainty(unc):
    u = unc or {}
    r = u.get("rating")
    if not r or r == "Unrated":
        return _lab(None, "ไม่มีช่วงมูลค่า", "app")
    why = f" (เลื่อนจาก {u['bumped_from']}: {u.get('bumped_by')})" if u.get("bumped_from") else ""
    return _lab(r, f"ความไม่แน่นอน {r}{why} · BUY ต้องการ MoS ≥ {u.get('add_min_mos', 0)*100:.0f}%",
                "Morningstar")


def capital(inc_roic, wacc, eq_verdict, sbc_pct):
    """good: every measured part is good (new capital earns at least its cost, clean
    earnings, SBC under 5% of revenue). poor: new capital earns 5pp or more under its
    cost, or two of the warnings together (that, low earnings quality, SBC above 10% of
    revenue). Unmeasured parts are skipped; with none measured the value is None."""
    parts, bad, good = [], 0, 0
    if inc_roic is not None and wacc is not None:
        d = inc_roic - wacc
        parts.append(f"ROIC เงินลงทุนใหม่ {inc_roic*100:.0f}% vs WACC {wacc*100:.1f}%")
        bad += d < CAP_INC_POOR
        good += d >= 0
    if eq_verdict:
        parts.append(f"คุณภาพกำไร {eq_verdict}")
        bad += eq_verdict == "LOW"
        good += eq_verdict == "CLEAN"
    if sbc_pct is not None:
        parts.append(f"SBC {sbc_pct:.1f}% ของรายได้")
        bad += sbc_pct >= SBC_POOR_PCT
        good += sbc_pct < SBC_GOOD_PCT
    if not parts:
        return _lab(None, "ไม่มีข้อมูล", "app")
    # poor: new capital destroys value, or two warning signs together; one warning alone
    # (NVDA's accruals while sales double) is noted, not a verdict
    inc_poor = inc_roic is not None and wacc is not None and inc_roic - wacc < CAP_INC_POOR
    v = "poor" if (inc_poor or bad >= 2) else "good" if good == len(parts) else "standard"
    th = {"good": "ดี", "standard": "ปกติ", "poor": "แย่"}[v]
    return _lab(v, f"การจัดสรรทุน {th} · " + " · ".join(parts), "app")


def health(coverage, debt, net_debt_ebitda):
    if not debt:
        return _lab("strong", "สุขภาพการเงิน ดี · ไม่มีหนี้", "Damodaran")
    if coverage is None:
        return _lab(None, "ไม่มีข้อมูลดอกเบี้ย", "Damodaran")
    v = ("strong" if coverage >= HEALTH_GOOD_COVERAGE else
         "weak" if coverage < HEALTH_WEAK_COVERAGE else "standard")
    th = {"strong": "ดี", "standard": "ปกติ", "weak": "อ่อน"}[v]
    nd = f" · หนี้สุทธิ/EBITDA {net_debt_ebitda:.1f}×" if net_debt_ebitda is not None else ""
    return _lab(v, f"สุขภาพการเงิน {th} · EBIT/ดอกเบี้ย {coverage:.1f}× (synthetic rating "
                   f"{'A- ขึ้นไป' if v == 'strong' else 'B ลงไป' if v == 'weak' else 'BBB-B+'}){nd}",
                "Damodaran")


def growth(g_1y, g_3y, roic, wacc):
    if g_1y is None and g_3y is None:
        return _lab(None, "ไม่มีข้อมูลรายได้", "Damodaran")
    g = g_3y if g_3y is not None else g_1y
    adds = (roic is not None and wacc is not None and roic > wacc)
    v = "value_creating" if (adds and g > 0) else "value_destroying" if (not adds and g > 0) else "flat"
    tail = ("สร้างมูลค่า (ROIC > WACC)" if adds else "ไม่สร้างมูลค่า (ROIC ≤ WACC: ยิ่งโตยิ่งเสีย)"
            if roic is not None else "ไม่ทราบ ROIC")
    span = "3 ปี" if g_3y is not None else "1 ปี"
    return _lab(v, f"รายได้โต {g*100:+.1f}%/ปี ({span}) · {tail}", "Damodaran")


def trend(rows):
    by = {r.get("key"): r for r in (rows or [])}
    om, fcf = by.get("op_margin"), by.get("fcf")
    dirs = [r.get("direction") for r in (om, fcf) if r and r.get("n", 0) >= 3]
    if not dirs:
        return _lab(None, "ประวัติไม่ถึง 3 ปี", "app")
    v = ("improving" if all(d == "up" for d in dirs) or (dirs.count("up") and "down" not in dirs)
         else "declining" if "down" in dirs and "up" not in dirs else "stable")
    th = {"up": "ขึ้น", "down": "ลง", "flat": "ทรงตัว"}
    parts = []
    if om and om.get("n", 0) >= 3:
        parts.append(f"op margin {th.get(om.get('direction'), '–')} ({om['n']} ปี)")
    if fcf and fcf.get("n", 0) >= 3:
        parts.append(f"FCF {th.get(fcf.get('direction'), '–')} ({fcf['n']} ปี)")
    lab = {"improving": "ดีขึ้น", "stable": "ทรงตัว", "declining": "แย่ลง"}[v]
    return _lab(v, f"แนวโน้มผลประกอบการ {lab} · " + " · ".join(parts), "app")
