"""
Damodaran S1 + S42 (the Grand Finale): an investment philosophy must fit YOU, and
mixing conflicting philosophies (value vs momentum/trading) needs a governing layer.
This reads a user profile and reports what philosophy the portfolio is ACTUALLY
running, plus a fit check. Pure logic over the portfolio rows + a profile dict.
"""
import json

DEFAULT_PROFILE = {"horizon": "long", "role": "value-first",
                   "tax_status": "taxable", "risk_aversion": "medium"}
# (value-leaning, momentum-leaning) -> the philosophy the portfolio is running
_RUNNING = {(True, True): "value + momentum (blended)",
            (True, False): "value / quality (DEEP-led)",
            (False, True): "momentum / trend-led",
            (False, False): "mixed / unclear"}


def load(path):
    """Load the user's philosophy profile (JSON), merged onto defaults. Never raises."""
    try:
        with open(path, encoding="utf-8") as fh:
            return {**DEFAULT_PROFILE, **(json.load(fh) or {})}
    except Exception:
        return dict(DEFAULT_PROFILE)


VALUE_LEAN_PCT = 50   # [JUDG]


def assess(rows, profile):
    """What philosophy is the portfolio running, and does it fit `profile`?
    Pure. Returns {running, value_pct, strong_momentum_pct, garp_candidates,
    fit_ok, profile, notes}.

    Value lean (D26, audit 2026-12-12; was the average DEEP composite >= 3.5): at least
    VALUE_LEAN_PCT of the names are priced below value by the rating's own test (BUY or
    HOLD / Accumulate: MoS at or above the middle band its uncertainty sets)."""
    n = len(rows) or 1
    strong_mom = sum(1 for r in rows
                     if (r.get("momentum_v2") or {}).get("mom_label") in ("Strong", "Positive"))
    garp = sum(1 for r in rows if (r.get("garp") or {}).get("candidate"))
    mom_pct = round(strong_mom / n * 100)
    value_pct = round(sum(1 for r in rows if r.get("recommendation") in ("BUY", "HOLD / Accumulate")) / n * 100)

    value_lean = value_pct >= VALUE_LEAN_PCT
    momentum_lean = mom_pct >= 60
    running = _RUNNING[(value_lean, momentum_lean)]

    role = (profile.get("role") or "")
    mismatch = (("value" in role and momentum_lean and not value_lean) or
                ("momentum" in role and value_lean and not momentum_lean))
    notes = []
    if profile.get("tax_status") == "taxable" and momentum_lean:
        notes.append("momentum-led + taxable → ระวัง turnover/ภาษี (S6)")
    if mismatch:
        notes.append(f"พอร์ตจริงเอียงไป '{running}' แต่ profile ตั้ง '{role}' — ทบทวนความสอดคล้อง (S42)")
    return {"running": running, "value_pct": value_pct, "strong_momentum_pct": mom_pct,
            "garp_candidates": garp, "fit_ok": not mismatch, "profile": profile, "notes": notes}
