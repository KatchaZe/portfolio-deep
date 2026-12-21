"""
Stage Analysis (Stan Weinstein, Secrets for Profiting in Bull and Bear Markets, 1988)
on weekly bars built from the app's adjusted daily closes. Phase A of plan item 5b:
a READOUT beside the momentum composite. It changes no Action, fair value or target.

    Stage 1 Basing     the 30-week average is flat after a decline
    Stage 2 Advancing  price above a rising 30-week average
    Stage 3 Topping    the 30-week average is flat after an advance, or price has
                       slipped under an average that is still rising
    Stage 4 Declining  price below a falling 30-week average

The thresholds are this app's starting values, tagged [JUDG] on screen, to be tuned by
the stage backtest (plan step 6): FLAT_SLOPE, BREAKOUT_VOL (the article's author used
2-3x; 1.5x is the starting point the user chose on 2026-12-21).

Every function is pure over (oldest -> newest) series, so it tests offline.
"""
import datetime as dt

SMA_WEEKS = 30          # Weinstein's 30-week moving average
SLOPE_WEEKS = 10        # its slope: change over the last 10 weeks
FLAT_SLOPE = 0.015      # [JUDG] |slope| below 1.5% over 10 weeks = flat
PRIOR_WEEKS = 20        # the trend before a flat stretch (Stage 1 vs 3)
RS_WEEKS = 52           # Mansfield relative strength: ratio vs its own 52-week mean
HIGH_WEEKS = 52
BREAKOUT_LOOKBACK = 8   # a breakout in the last 8 weeks is checked for volume
VOL_AVG_WEEKS = 10
BREAKOUT_VOL = 1.5      # [JUDG] breakout week volume / the 10 weeks before it
HISTORY_WEEKS = 52      # stage of each of the last 52 weeks, for "since" and the strip
MIN_WEEKS = SMA_WEEKS + SLOPE_WEEKS

NAMES = {1: "Stage 1 ฐาน", 2: "Stage 2 ขาขึ้น", 3: "Stage 3 ยอด", 4: "Stage 4 ขาลง"}


def _date(s):
    return dt.date.fromisoformat(str(s)[:10])


def weekly(closes, dates, volumes=None):
    """Weekly bars from daily ones: the last close and the summed volume of each ISO week,
    dated by that week's last trading day. A last week with no bar on its Friday or later
    (Thursday close of a holiday week aside) is the week in progress and is dropped, so a
    Monday read never moves the 30-week average on one day's close. Returns
    {"closes", "dates", "volumes", "dropped_partial"}."""
    if not closes or not dates or len(closes) != len(dates):
        return {"closes": [], "dates": [], "volumes": [], "dropped_partial": False}
    vols = volumes if volumes and len(volumes) == len(closes) else None
    wk, order = {}, []
    for i, (c, d) in enumerate(zip(closes, dates)):
        if c is None or c <= 0:
            continue
        day = _date(d)
        key = day.isocalendar()[:2]
        if key not in wk:
            wk[key] = {"close": c, "date": day, "vol": 0.0, "vol_ok": vols is not None}
            order.append(key)
        w = wk[key]
        w["close"], w["date"] = c, day
        v = vols[i] if vols is not None else None
        if v is None:
            w["vol_ok"] = False
        else:
            w["vol"] += v
    dropped = False
    if order and wk[order[-1]]["date"].weekday() < 3:     # last bar Mon-Wed: week in progress
        order.pop()
        dropped = True
    return {"closes": [wk[k]["close"] for k in order],
            "dates": [wk[k]["date"].isoformat() for k in order],
            "volumes": [wk[k]["vol"] if wk[k]["vol_ok"] else None for k in order],
            "dropped_partial": dropped}


def _sma(xs, n, end=None):
    end = len(xs) if end is None else end
    if end < n:
        return None
    seg = xs[end - n:end]
    return sum(seg) / n


def mansfield(closes, dates, mkt_closes, mkt_dates):
    """Mansfield relative strength, per weekly bar: (price / market) / its own 52-week
    mean - 1, on the weeks both series share. Returns {date: rs}."""
    if not mkt_closes or not mkt_dates:
        return {}
    m = dict(zip(mkt_dates, mkt_closes))
    ratio = [(d, c / m[d]) for c, d in zip(closes, dates) if m.get(d)]
    out = {}
    for i in range(RS_WEEKS - 1, len(ratio)):
        mean = sum(r for _, r in ratio[i - RS_WEEKS + 1:i + 1]) / RS_WEEKS
        out[ratio[i][0]] = ratio[i][1] / mean - 1 if mean else None
    return out


def _classify(cl, end):
    """(stage, facts) using weekly closes cl[:end]. None when history is too short."""
    if end < MIN_WEEKS:
        return None, {}
    s_now, s_then = _sma(cl, SMA_WEEKS, end), _sma(cl, SMA_WEEKS, end - SLOPE_WEEKS)
    if not s_now or not s_then:
        return None, {}
    slope = s_now / s_then - 1
    last = cl[end - 1]
    above = last > s_now
    facts = {"sma30": s_now, "slope": slope, "dist": last / s_now - 1}
    if slope > FLAT_SLOPE:
        return (2 if above else 3), dict(facts, why="rising_above" if above else "rising_below")
    if slope < -FLAT_SLOPE:
        return (4 if not above else 1), dict(facts, why="falling_below" if not above else "falling_above")
    # flat: what came before decides basing (after a decline) or topping (after an advance)
    prior = None
    p_end = end - SLOPE_WEEKS
    if p_end - PRIOR_WEEKS >= SMA_WEEKS:
        a, b = _sma(cl, SMA_WEEKS, p_end), _sma(cl, SMA_WEEKS, p_end - PRIOR_WEEKS)
        prior = a / b - 1 if a and b else None
    if prior is not None and abs(prior) > FLAT_SLOPE:
        return (3 if prior > 0 else 1), dict(facts, why="flat_after_rise" if prior > 0 else "flat_after_fall",
                                             prior=prior)
    seg = cl[max(0, end - 104):end]
    lo, hi = min(seg), max(seg)
    pos = (last - lo) / (hi - lo) if hi > lo else 0.5
    return (3 if pos >= 0.5 else 1), dict(facts, why="flat_range_top" if pos >= 0.5 else "flat_range_bottom",
                                          range_pos=pos)


def _breakout(cl, vols, end):
    """The latest week in the last BREAKOUT_LOOKBACK where the close crossed above the
    30-week average or the prior 52-week high, with its volume ratio, else None."""
    for i in range(end - 1, max(end - BREAKOUT_LOOKBACK, SMA_WEEKS) - 1, -1):
        s, s_prev = _sma(cl, SMA_WEEKS, i + 1), _sma(cl, SMA_WEEKS, i)
        if not s or not s_prev:
            continue
        crossed = cl[i] > s and cl[i - 1] <= s_prev
        prior_high = max(cl[max(0, i - HIGH_WEEKS):i]) if i > 0 else None
        new_high = prior_high is not None and cl[i] > prior_high and cl[i - 1] <= prior_high
        if not (crossed or new_high):
            continue
        ratio = None
        if vols and i >= VOL_AVG_WEEKS and vols[i] is not None:
            prev = [v for v in vols[i - VOL_AVG_WEEKS:i] if v]
            if len(prev) == VOL_AVG_WEEKS:
                ratio = vols[i] / (sum(prev) / VOL_AVG_WEEKS)
        return {"week": i, "kind": "new_high" if new_high else "above_sma30", "vol_ratio": ratio}
    return None


_WHY = {"rising_above": "ราคาอยู่เหนือเส้น 30 สัปดาห์ที่ชันขึ้น",
        "rising_below": "ราคาหลุดใต้เส้น 30 สัปดาห์ที่ยังชันขึ้น",
        "falling_below": "ราคาอยู่ใต้เส้น 30 สัปดาห์ที่ลาดลง",
        "falling_above": "ราคากลับขึ้นเหนือเส้น 30 สัปดาห์ที่ยังลาดลง",
        "flat_after_rise": "เส้น 30 สัปดาห์แบนลงหลังขาขึ้น",
        "flat_after_fall": "เส้น 30 สัปดาห์แบนลงหลังขาลง",
        "flat_range_top": "เส้น 30 สัปดาห์แบน ราคาอยู่ครึ่งบนของกรอบ 2 ปี",
        "flat_range_bottom": "เส้น 30 สัปดาห์แบน ราคาอยู่ครึ่งล่างของกรอบ 2 ปี"}


def compute(closes, dates, volumes=None, market=None):
    """Stage payload from adjusted daily bars. `market` = SPY {"closes", "dates"} for
    the relative strength (left out for SPY itself). Never raises on short data: stage
    None with the reason. Pure."""
    w = weekly(closes, dates, volumes)
    cl, wd, wv = w["closes"], w["dates"], w["volumes"]
    if len(cl) < MIN_WEEKS:
        return {"stage": None, "weeks": len(cl),
                "reason": f"ประวัติ {len(cl)} สัปดาห์ ต้องมีอย่างน้อย {MIN_WEEKS} สัปดาห์"}
    stage, f = _classify(cl, len(cl))
    hist = []
    for k in range(max(MIN_WEEKS, len(cl) - HISTORY_WEEKS + 1), len(cl) + 1):
        hist.append(_classify(cl, k)[0])
    since = 0
    for s in reversed(hist):
        if s != stage:
            break
        since += 1
    rs = None
    if market and market.get("closes"):
        mw = weekly(market.get("closes"), market.get("dates"))
        rs = mansfield(cl, wd, mw["closes"], mw["dates"]).get(wd[-1])
    hi = max(cl[-HIGH_WEEKS:])
    bo = _breakout(cl, wv, len(cl))
    reasons = [_WHY[f["why"]] + f" (ชัน {f['slope'] * 100:+.1f}% ใน {SLOPE_WEEKS} สัปดาห์)"]
    if rs is not None:
        reasons.append(f"แรงกว่า SPY (Mansfield {rs * 100:+.1f}%)" if rs > 0
                       else f"อ่อนกว่า SPY (Mansfield {rs * 100:+.1f}%)")
    if bo is not None:
        when = wd[bo["week"]]
        what = "ทำ high ใหม่ 52 สัปดาห์" if bo["kind"] == "new_high" else "ข้ามเส้น 30 สัปดาห์"
        if bo["vol_ratio"] is None:
            reasons.append(f"{what} สัปดาห์ {when} (ไม่มี volume ให้เทียบ)")
        else:
            ok = bo["vol_ratio"] >= BREAKOUT_VOL
            reasons.append(f"{what} สัปดาห์ {when} volume {bo['vol_ratio']:.1f} เท่า"
                           + ("" if ok else f" ต่ำกว่าเกณฑ์ {BREAKOUT_VOL:g} เท่า"))
    return {"stage": stage, "name": NAMES[stage], "weeks": len(cl), "as_of": wd[-1],
            "since_weeks": since, "history": hist,
            "sma30": round(f["sma30"], 4), "slope_pct": round(f["slope"] * 100, 2),
            "dist_pct": round(f["dist"] * 100, 2), "rs_mansfield_pct": None if rs is None else round(rs * 100, 1),
            "high52_dist_pct": round((cl[-1] / hi - 1) * 100, 1),
            "breakout": None if bo is None else {"date": wd[bo["week"]], "kind": bo["kind"],
                                                  "vol_ratio": None if bo["vol_ratio"] is None else round(bo["vol_ratio"], 2),
                                                  "vol_ok": None if bo["vol_ratio"] is None else bo["vol_ratio"] >= BREAKOUT_VOL},
            "partial_week_dropped": w["dropped_partial"], "reasons": reasons,
            "basis": f"[JUDG] Weinstein: เส้น {SMA_WEEKS} สัปดาห์ แบนเมื่อชันไม่เกิน ±{FLAT_SLOPE * 100:g}% ใน {SLOPE_WEEKS} สัปดาห์ · volume breakout ≥ {BREAKOUT_VOL:g} เท่า"}
