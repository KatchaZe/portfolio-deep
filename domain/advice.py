"""
advice — Damodaran-style ACTION synthesis for one display row (Thai).

Combines every signal already shown on the stock card into one actionable
recommendation, following the framework's hierarchy:
  1. VALUE first  (upside vs anchor FV; pre-profit -> RevDCF expectations check)
  2. QUALITY      (ROIC-WACC spread = moat; earnings quality = trust the numbers)
  3. TIMING       (momentum composite as entry timing, S9 crash guard: no BUY in RISK-OFF)
Numbers + Narrative: price is what you pay, value is what you get (S13/S19);
momentum only schedules the entry, it never overrides value (S9).

Pure function on the row dict — no network, no store. Unit-testable offline.
"""


def _fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def build(row):
    """row: a display-row dict (portfolio_view / analyze_row). Returns a short
    Thai action paragraph, or "" when there is not enough data to say anything."""
    try:
        return _build(row)
    except Exception:                      # advice must NEVER break a row
        return ""


# Bands on the margin of safety (V - P) / V: the cut-offs the engine's P-score used for
# this row's uncertainty rating (domain/engine/uncertainty.py), so the advice line and
# the score cannot disagree. Unrated rows keep 40 / 15 / -15 / -40.
MOS_GOOD, MOS_BAD = 15.0, -15.0          # the Unrated edges
_VALUE_TEXT = (("ราคาต่ำกว่า Fair Value มาก", "ส่วนเผื่อกว้าง"),
               ("ต่ำกว่า Fair Value", "มีส่วนเผื่อความปลอดภัย"),
               ("ใกล้ Fair Value", "ราคาสมเหตุสมผล"),
               ("สูงกว่า Fair Value", "จ่ายแพงกว่ามูลค่า"),
               ("แพงกว่า Fair Value มาก", "เสี่ยง de-rating"))


def _bands_pct(row):
    """(5, 4, 3, 2) MoS edges in percent for this row."""
    b = ((row or {}).get("uncertainty") or {}).get("bands_pct")
    return tuple(b) if b and len(b) == 4 else (40.0, MOS_GOOD, MOS_BAD, -40.0)


def _value_text(row, mos):
    edges = _bands_pct(row)
    return next((t for e, t in zip(edges, _VALUE_TEXT) if mos >= e), _VALUE_TEXT[-1])


def mos_from_upside(up):
    """(V - P) / V from (V - P) / P, both in percent."""
    return up / (100.0 + up) * 100.0 if up is not None and up > -100 else None
_REV_EASE = {"Plausible": "อยู่ในวิสัยที่ทำได้", "Ambitious": "ท้าทาย",
             "Aggressive": "ตึงมาก", "Exceptional": "แทบเป็นไปไม่ได้"}
_EQ_TEXT = {"CLEAN": "งบไว้ใจได้ (EQ CLEAN)",
            "REVIEW": "งบมีจุดต้องตาม (EQ REVIEW)",
            "LOW": "คุณภาพกำไรต่ำ (EQ LOW) — อย่าเชื่อ EPS ตรง ๆ"}
_BULLISH = ("Strong", "Positive")
_BEARISH = ("Weak", "Negative")


def _value_clause(row, up, implied):
    mos = _row_mos(row, up)
    if mos is not None:
        net_up = _fnum(row.get("net_upside_pct"))
        basis = f", net หลังภาษี/ค่าเทรด {net_up:+.0f}%" if net_up is not None else ""
        head, verdict = _value_text(row, mos)
        rated = (row.get("uncertainty") or {}).get("rating")
        if rated and rated != "Unrated":
            verdict += f" · ความไม่แน่นอน {rated}"
        return f"มูลค่า: {head} (MoS {mos:+.0f}% ของมูลค่า · upside {up:+.0f}%{basis}) — {verdict}"
    if implied is not None:
        actual = _fnum(row.get("rev_actual_1y"))
        cmp_txt = f" เทียบที่ทำได้จริงล่าสุด {actual:+.0f}%/ปี" if actual is not None else ""
        ease = _REV_EASE.get(row.get("rev_verdict"), "ประเมินยาก")
        # a profitable company lands here when FV inputs are missing, not because it
        # loses money, so "pre-profit" only when it really has no profit
        tagv = "ตีมูลค่าเป็นตัวเลขไม่ได้" if row.get("profitable") else "pre-profit"
        return f"มูลค่า ({tagv}): ตลาด price-in การเติบโต ~{implied:.0f}%/ปี 10 ปี{cmp_txt} — {ease}"
    return None


def _quality_clause(spread, eq):
    q = []
    if spread is not None:
        if spread >= 10:
            q.append(f"moat แข็งแรง (ROIC-WACC {spread:+.0f}pp)")
        elif spread >= 0:
            q.append(f"สร้างมูลค่าเหนือทุนเล็กน้อย (spread {spread:+.0f}pp)")
        else:
            q.append(f"ทำลายมูลค่า (ROIC ต่ำกว่า WACC {spread:.0f}pp)")
    if eq in tuple(_EQ_TEXT):              # tuple: == membership, so an unhashable eq is no error
        q.append(_EQ_TEXT[eq])
    return ("คุณภาพ: " + " · ".join(q)) if q else None


def _timing_clause(mom, crash):
    """Momentum only schedules the entry; it never overrides value (S9)."""
    if crash:
        return "จังหวะ: ตลาด RISK-OFF — ไม่นับ momentum บวกเป็นแรงหนุน (S9 crash guard) ทยอยได้ แต่อย่าไล่ราคา"
    if mom in _BULLISH:
        return "จังหวะ: momentum สนับสนุน — ทยอยเข้าได้"
    if mom in _BEARISH:
        return "จังหวะ: momentum อ่อน — ไม่ต้องรีบ ตั้งรอโซนล่างของ range"
    return None


# The one Action vocabulary. The card's Action cell shows the key, the advice line
# the text, so the two cannot disagree. First matching rule in `_action` wins.
ACTIONS = {
    "BUY": "ซื้อ/เพิ่มน้ำหนักแบบแบ่งไม้ — ถูก×ดี×จังหวะหนุน ครบทั้งสามเงื่อนไข",
    "ACCUMULATE": "ทยอยสะสม (DCA) — มูลค่ากับคุณภาพผ่าน แต่ใช้ momentum เลือกจังหวะเข้า",
    "WATCH": "ถูกแต่คุณภาพไม่ผ่าน — รอหลักฐานงบดีขึ้นก่อน (value trap risk)",
    "NO ADD": "ธุรกิจดีแต่ราคาแพง — ถือของเดิม ไม่เพิ่ม รอ pullback เข้าโซน Fair Value",
    "REDUCE": "แพงและพื้นฐานไม่เด่น — พิจารณาลดน้ำหนัก/ไม่เข้าใหม่",
    "HOLD": "ถือ — พื้นฐานผ่านเกณฑ์ รอราคาหรือข้อมูลใหม่ก่อนขยับ",
    "HOLD?": "ถือ/รอข้อมูลเพิ่ม — สัญญาณยังไม่ชัดพอจะขยับ",
}


def _action(good_value, bad_value, good_quality, good_mom, moat_ok, has_parts):
    """`good_mom` is False for every name in a RISK-OFF market, so none reads BUY there and
    all that pass value and quality read ACCUMULATE alike (user decision 2026-12-24: the
    2026-11-14 backtests found that pausing buys below the 200-day line cost return and
    hardly cut drawdown). `moat_ok`: the engine's moat class is wide or narrow (D5); it
    takes the place of the DEEP composite (>= 3.5 / >= 3), retired with it (D26)."""
    if good_value and good_quality and good_mom:
        return "BUY"
    if good_value and good_quality:
        return "ACCUMULATE"
    if good_value:
        return "WATCH"
    if bad_value and (good_quality or moat_ok):
        return "NO ADD"
    if bad_value:
        return "REDUCE"
    if good_quality or moat_ok:
        return "HOLD"
    if has_parts:
        return "HOLD?"
    return None


# The DEEP recommendation is the rating; the Action is when and how to act on it, so
# it may never point the other way. Each rating lists the Actions it allows, and the
# one an Action outside the list falls back to.
_ALLOWED = {
    "BUY": ({"BUY", "ACCUMULATE", "WATCH", "NO ADD", "HOLD", "HOLD?"}, "HOLD"),
    "HOLD / Accumulate": ({"ACCUMULATE", "WATCH", "NO ADD", "HOLD", "HOLD?", "REDUCE"},
                          "ACCUMULATE"),
    "HOLD": ({"WATCH", "NO ADD", "HOLD", "HOLD?", "REDUCE"}, "HOLD"),
    "SELL / AVOID": ({"REDUCE"}, "REDUCE"),
    # no rating = no view to act on: keep the weight (B1)
    "NOT RATED": ({"HOLD", "HOLD?", "WATCH"}, "HOLD"),
}


def align(reco, act):
    """(Action, note): `act` kept when the DEEP rating allows it, else its fallback."""
    allowed, fallback = _ALLOWED.get(reco, (None, None))
    if act is None or allowed is None or act in allowed:
        return act, None
    return fallback, f"DEEP {reco} → {act} ปรับเป็น {fallback}"


def _row_mos(row, up):
    m = _fnum(row.get("mos_pct"))
    return m if m is not None else mos_from_upside(up)


def _decide(row):
    """(clauses shown on the advice line, Action key or None)."""
    up = _fnum(row.get("upside_pct"))
    implied = _fnum(row.get("rev_implied_cagr"))
    spread = _fnum((row.get("key_metrics") or {}).get("spread_pct"))
    eq = row.get("eq_verdict")
    v2 = row.get("momentum_v2") or {}
    mom = v2.get("mom_label")
    crash = v2.get("crash_guard") is True
    rev_verdict = row.get("rev_verdict")

    parts = [c for c in (_value_clause(row, up, implied), _quality_clause(spread, eq),
                         _timing_clause(mom, crash)) if c]
    # Value is judged on the same evidence the value clause shows: the upside to the
    # anchor when there is one, the reverse-DCF verdict ONLY when there is not. Reading
    # both let a "Plausible" RevDCF turn MSFT (-34%) and AVGO (-66%) into a buy right
    # after the clause said they were expensive.
    mos = _row_mos(row, up)
    if mos is not None:
        # same edges as the P-score's `x >= t` bands: exactly -15% is still fair
        _, good, bad, _ = _bands_pct(row)
        good_value, bad_value = mos >= good, mos < bad
    else:
        good_value = implied is not None and rev_verdict == "Plausible"
        bad_value = rev_verdict in ("Aggressive", "Exceptional")
    act = _action(
        good_value=good_value,
        bad_value=bad_value,
        # an unmeasured spread is not a passing one (the engine caps such rows at HOLD)
        good_quality=spread is not None and spread >= 0 and eq != "LOW",
        good_mom=mom in _BULLISH and not crash,
        moat_ok=((((row.get("key_metrics") or {}).get("labels") or {}).get("moat") or {}).get("value")
                 in ("wide", "narrow")),
        has_parts=bool(parts))
    act, note = align(row.get("recommendation"), act)
    if note:
        parts.append(note)
    return parts, act


def action(row):
    """The Action key for the card cell (a key of ACTIONS), or None."""
    try:
        return _decide(row)[1]
    except Exception:
        return None


def _build(row):
    parts, act = _decide(row)
    if act is None:
        return ""
    return " | ".join(parts + ["Action: " + ACTIONS[act]])
