"""
Fair-value tracking: one entry per holding per refresh day, so the app can test its own
valuations (D16, audit 2026-12-12 P-01).

    entry(result, price, day, build)  the FV, the method, the price, the model inputs and the
                                      dollar split of the move (pipeline/fv_split.py)
    record(history, e)                append, one entry per day (a same-day refresh replaces)
    explain(prev, cur)                which inputs moved, and whether the FV move is unexplained
    summary(history, today)           latest, the change over 30 / 90 days, the gap trend

An FV that moves JUMP_PCT or more between two entries while no input in INPUTS moved past
its tolerance and the method held is "unexplained": the classic silent error (a unit, a
period or a fallback that changed under the same inputs). Pure: no I/O.
"""
import datetime as dt

MAX_ENTRIES = 260          # about a year of trading days
JUMP_PCT = 10.0            # |FV change| that needs an explanation
# input -> (key in entry["inputs"], tolerance, kind): "pp" absolute in percentage points,
# "rel" relative change in percent
INPUTS = {
    "g1": ("growth_y1", 0.5, "pp"),
    "g_stable": ("g_stable", 0.25, "pp"),
    "margin_now": ("margin_now", 0.5, "pp"),
    "margin_target": ("margin_target", 0.5, "pp"),
    "s2c": ("sales_to_capital", 5.0, "rel"),
    "wacc": ("wacc", 0.25, "pp"),
    "wacc_stable": ("wacc_stable", 0.25, "pp"),
    "roic_stable": ("roic_stable", 0.5, "pp"),
    "tax": ("tax_now", 1.0, "pp"),
    "revenue": ("revenue", 3.0, "rel"),
    "shares": ("shares", 2.0, "rel"),
    "net_debt": ("net_debt", 5.0, "rel"),
    "p_survival": ("p_survival", 2.0, "pp"),
}
INPUT_LABEL = {"g1": "growth ปีที่ 1", "g_stable": "g ระยะยาว", "margin_now": "margin วันนี้",
               "margin_target": "margin เป้า", "s2c": "sales-to-capital", "wacc": "WACC",
               "wacc_stable": "WACC ระยะยาว", "roic_stable": "ROIC ระยะยาว", "tax": "ภาษี",
               "revenue": "รายได้ TTM", "shares": "จำนวนหุ้น", "net_debt": "หนี้สุทธิ",
               "p_survival": "โอกาสรอด"}


def _r(x, nd=4):
    return None if x is None else round(float(x), nd)


def _pct(x):
    """A decimal rate as percent (0.081 -> 8.1)."""
    return None if x is None else round(float(x) * 100, 3)


def entry(result, price, day, build=None, shares=None, revenue=None):
    """One history entry from a stored valuation result (engine output dict). Rates are kept
    in percent, levels as they are. None when the row holds neither an FV nor any input."""
    v = result or {}
    fv = v.get("anchor_value")
    km = v.get("key_metrics") or {}
    dcf = v.get("dcf") or {}
    ip = dcf.get("inputs") or {}
    path = ip.get("growth_path") or []
    inputs = {
        "growth_y1": _pct(path[0] if path else ip.get("g_high")),
        "g_stable": _pct(ip.get("g_stable")),
        "margin_now": _pct(ip.get("margin_now")),
        "margin_target": _pct(ip.get("margin_target")),
        "sales_to_capital": _r(ip.get("sales_to_capital"), 3),
        "wacc": _pct(ip.get("wacc")) if ip.get("wacc") is not None else km.get("wacc_pct"),
        "wacc_stable": (_pct(ip.get("wacc_stable")) if ip.get("wacc_stable") is not None
                        else km.get("terminal_wacc_pct")),
        "roic_stable": (_pct(ip.get("roic_stable")) if ip.get("roic_stable") is not None
                        else km.get("terminal_roic_pct")),
        "tax_now": _pct(ip.get("tax_now")),
        "revenue": _r(revenue, 0),
        "shares": _r(shares, 0),
        "net_debt": (_r((dcf.get("firm_value") or 0) - (dcf.get("equity_value") or 0), 0)
                     if dcf.get("firm_value") is not None and dcf.get("equity_value") is not None
                     else None),
        "p_survival": None,
    }
    yd = v.get("young_dcf") or {}
    yi = yd.get("inputs") or {}
    if yi and not ip:                   # a young company: its own model's inputs, already in %
        inputs.update(growth_y1=yi.get("g_high_pct"), margin_now=yi.get("current_margin_pct"),
                      margin_target=yi.get("target_margin_pct"),
                      sales_to_capital=_r(yi.get("sales_to_capital"), 3),
                      wacc=yi.get("wacc_pct", inputs["wacc"]),
                      roic_stable=yi.get("roic_stable_pct", inputs["roic_stable"]),
                      p_survival=_pct(yd.get("p_survival")))
    basis = v.get("fv_basis") or {}
    if fv is None and not any(x is not None for x in inputs.values()):
        return None
    return {"date": str(day)[:10], "fv": _r(fv, 2), "fv_scored": _r(km.get("fv_scored"), 2),
            "price": _r(price, 2), "method": v.get("anchor_method"),
            "rating": v.get("recommendation"), "company_type": v.get("company_type"),
            "build": build, "inputs": inputs, "picks": driver_picks(dcf),
            "rf": _pct(basis.get("rf")), "erp": _pct(basis.get("erp")), "split": basis.get("split")}


DRIVER_NAME = {"growth": "growth", "margin": "margin", "s2c": "sales-to-capital", "roic": "terminal ROIC",
               "acq": "acquirer story (E5)"}


def driver_picks(dcf):
    """{driver: source} for the value drivers the user picked away from the default
    (plan step 4), so a jump that a pick caused is explained, never "unexplained"."""
    drv = ((dcf or {}).get("sources") or {}).get("drivers") or {}
    return {d: x["used"] for d, x in drv.items() if x.get("used") and x.get("used") != x.get("default")}


def _same_day_split(first, second):
    """The day's split when a second refresh replaces the first: measured from the FV before
    the day, so the parts add up. None when either refresh has none."""
    if not first or not second:
        return None
    return {"from_fv": first["from_fv"],
            **{k: round(first[k] + second[k], 2) for k in ("model", "market", "company")}}


def record(history, e, max_entries=MAX_ENTRIES):
    """history + e, oldest first, one entry per date (a same-day refresh replaces), at most
    max_entries. Returns a new list; the input is not changed."""
    if not e:
        return list(history or [])
    today = next((h for h in (history or []) if h.get("date") == e["date"]), None)
    if today:
        e = dict(e, split=_same_day_split(today.get("split"), e.get("split")))
    out = [h for h in (history or []) if h.get("date") != e["date"]]
    out.append(e)
    out.sort(key=lambda h: h.get("date") or "")
    return out[-max_entries:]


CLASS_CHANGE_DAYS = 90     # D39: how long the card keeps saying the class changed


def class_change(history, today, days=CLASS_CHANGE_DAYS):
    """{from, to, since} when the newest entry's company_type differs from the one before
    it, and that change was no more than `days` ago; else None. Entries without a
    company_type (recorded before D39) are skipped, never read as a change."""
    typed = [h for h in (history or []) if h.get("company_type")]
    for i in range(len(typed) - 1, 0, -1):
        a, b = typed[i - 1], typed[i]
        if a["company_type"] != b["company_type"]:
            if typed[-1]["company_type"] != b["company_type"]:
                return None
            age = (dt.date.fromisoformat(str(today)[:10])
                   - dt.date.fromisoformat(b["date"][:10])).days
            return ({"from": a["company_type"], "to": b["company_type"], "since": b["date"]}
                    if age <= days else None)
    return None


def _moved(name, a, b):
    """(moved, text) for one input between two entries."""
    _, tol, kind = INPUTS[name]
    if a is None and b is None:
        return False, None
    if a is None or b is None:
        return True, f"{INPUT_LABEL[name]} {'หาย' if b is None else 'เพิ่งมี'}"
    if kind == "pp":
        d = b - a
        return abs(d) >= tol, f"{INPUT_LABEL[name]} {a:.2f}% → {b:.2f}% ({d:+.2f} จุด)"
    if a == 0:
        return b != 0, f"{INPUT_LABEL[name]} 0 → {b:,.3g}"
    d = (b - a) / abs(a) * 100
    return abs(d) >= tol, f"{INPUT_LABEL[name]} {d:+.1f}%"


def explain(prev, cur):
    """{fv_change_pct, drivers: [text], method_changed, unexplained} between two entries.
    unexplained: |FV change| >= JUMP_PCT with no driver and the same method."""
    if not prev or not cur:
        return None
    a, b = prev.get("fv"), cur.get("fv")
    chg = (b - a) / a * 100 if (a and b and a > 0) else None
    pi, ci = prev.get("inputs") or {}, cur.get("inputs") or {}
    drivers = []
    for name, (key, _, _) in INPUTS.items():
        moved, text = _moved(name, pi.get(key), ci.get(key))
        if moved:
            drivers.append(text)
    pa, pc = prev.get("picks") or {}, cur.get("picks") or {}
    for d in sorted(set(pa) | set(pc)):
        if pa.get(d) != pc.get(d):
            drivers.append(f"คุณเปลี่ยนแหล่ง {DRIVER_NAME.get(d, d)}: "
                           f"{pa.get(d) or 'ค่าตั้งต้น'} → {pc.get(d) or 'ค่าตั้งต้น'}")
    method_changed = prev.get("method") != cur.get("method")
    ta, tb = prev.get("company_type"), cur.get("company_type")
    if ta and tb and ta != tb:              # D39: a class change is a driver, never silent
        drivers.insert(0, f"กลุ่มโมเดลเปลี่ยน {ta} → {tb}")
    if method_changed:
        drivers.insert(0, f"วิธีประเมินเปลี่ยน {prev.get('method')} → {cur.get('method')}")
    if (a is None) != (b is None):
        drivers.insert(0, "FV หาย" if b is None else "FV เพิ่งมี")
    unexplained = bool(chg is not None and abs(chg) >= JUMP_PCT and not drivers)
    return {"from": prev.get("date"), "to": cur.get("date"),
            "fv_change_pct": None if chg is None else round(chg, 1),
            "drivers": drivers, "method_changed": method_changed, "unexplained": unexplained,
            "split": cur.get("split")}


def _gap(e):
    """(FV - price) / FV, the margin of safety of one entry, or None."""
    fv, p = e.get("fv"), e.get("price")
    return (fv - p) / fv if (fv and fv > 0 and p) else None


def _at_or_before(history, day):
    best = None
    for h in history:
        if (h.get("date") or "") <= day:
            best = h
    return best


def summary(history, today=None):
    """The Performance tab's row for one ticker: latest entry, the FV and price change over
    30 and 90 days, the gap then and now, whether the gap closed, and the last unexplained
    jump. None for an empty history."""
    hs = [h for h in (history or []) if h.get("date")]
    if not hs:
        return None
    last = hs[-1]
    t = dt.date.fromisoformat(str(today or last["date"])[:10])
    out = {"date": last["date"], "fv": last.get("fv"), "price": last.get("price"),
           "method": last.get("method"), "rating": last.get("rating"),
           "mos_pct": None if _gap(last) is None else round(_gap(last) * 100, 1),
           "n": len(hs), "first_date": hs[0]["date"]}
    for days in (30, 90):
        then = _at_or_before(hs, (t - dt.timedelta(days=days)).isoformat())
        key = f"d{days}"
        if then is None or then is last:
            out[key] = None
            continue
        g0, g1 = _gap(then), _gap(last)
        out[key] = {
            "date": then["date"],
            "fv_change_pct": (round((last["fv"] / then["fv"] - 1) * 100, 1)
                              if (then.get("fv") and last.get("fv")) else None),
            "price_change_pct": (round((last["price"] / then["price"] - 1) * 100, 1)
                                 if (then.get("price") and last.get("price")) else None),
            "mos_then_pct": None if g0 is None else round(g0 * 100, 1),
            # the gap closed when |MoS| shrank: price moved toward value, or value toward price
            "gap_closed": None if (g0 is None or g1 is None) else abs(g1) < abs(g0),
        }
    moves = [explain(a, b) for a, b in zip(hs, hs[1:])]
    out["last_move"] = moves[-1] if moves else None
    jumps = [m for m in moves if m and m["unexplained"]]
    out["unexplained"] = jumps[-1] if jumps else None
    out["unexplained_n"] = len(jumps)
    out["series"] = [[h["date"], h.get("fv"), h.get("price")] for h in hs]
    return out


def book_summary(fv_history, holdings, today=None):
    """{rows: [summary + ticker] for current holdings, closed gaps over 90 days, the names
    with an unexplained jump}. Names that left the book keep their history, not shown."""
    rows = []
    for t in sorted(holdings or []):
        s = summary((fv_history or {}).get(t), today)
        if s:
            rows.append(dict(s, ticker=t))
    closed = [r["d90"]["gap_closed"] for r in rows if r.get("d90") and r["d90"]["gap_closed"] is not None]
    return {"rows": rows,
            "gap_closed_90d": {"closed": sum(closed), "of": len(closed)} if closed else None,
            "unexplained_names": [r["ticker"] for r in rows if r.get("unexplained")],
            "jump_pct": JUMP_PCT}
