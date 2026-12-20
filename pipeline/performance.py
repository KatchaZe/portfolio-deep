"""
The NAV log behind realized performance (domain/performance.py).

record(s)  after a daily commit: append today's NAV (holdings at the close on file +
           cash), the money moved in or out since the last entry, and SPY's close.
           Skipped, with the flows kept for the next entry, while any holding has no
           close for SPY's date: a NAV of mixed days would book price moves as returns.
view(s)    the summary the dashboard shows.

Benchmark (review B8): "spy" is the close on the day, so it is price return only; the
dividend drop on an ex-date reads as a loss. Each entry also carries "spy_tr", a SPY
total-return level chained from the dividend-adjusted series the daily run fetched:
spy_tr(d) = spy_tr(anchor) x adj(d) / adj(anchor), both closes from the same fetch.
With no level the fetch covers, the chain starts at the oldest entry it does cover
(its close as the level) and back-fills from there (round 2, C6): a log older than
the ~2y fetch gets total return from that date on instead of never. That entry is
marked spy_tr_start: a level before it is on another chain, so view() never chains
across it (round 3).

view() compares the periods inside the last unbroken run of at least two levels
(benchmark_tr_from .. benchmark_tr_to) against total return, and every period outside
it against price return: the entries before it (a log older than the fetch) and the
newest entries after it (a day whose adjusted fetch failed or fell back to Stooq;
round 3, N2). A missing newest level so changes only the newest period, not the whole
log, and the next run that fetches it heals that period with the same chain.
benchmark is "total_return" (every period), "mixed" (some periods price return;
benchmark_tr_share = the run's share of the calendar days, benchmark_tail = how many
newest entries lack a level) or "price_return", and the dashboard says which wherever
it shows "vs SPY".
SPY's dividends are reinvested net of config.DIVIDEND_WITHHOLDING, the rate the
ledger books the owner's US dividends at (round 2, C7): per period
r = R_price - 1 + (1 - w) x (R_tr - R_price). When the NAV holds no recorded dividends
for that span (no ledger, a ledger started later, or no DIVIDEND entry), the NAV lacks
the owner's own dividends while SPY counts its own. dividend_gap_pp is SPY's net
dividend share of that span: the bias only if the book yields what SPY yields (round 3,
N9; the facts carry no dividend yield to size it per holding), so the note says the
bias is the owner's own dividends and gives the figure as "if the book yields like
SPY", and shows only when it reaches 0.05%.

Flows: once the ledger runs, its deposits and withdrawals (and implied deposits for a
buy the recorded cash could not pay), at the amounts recorded; buys, sells and
dividends move money inside the book and are not flows. Before the ledger, edits via
store.set_holding / set_cash / remove_holding are valued at the close on file. Edits
before the first entry are the starting book, not flows.
"""
from domain import ledger as ledger_mod
from domain import performance as perf_mod

MAX_ENTRIES = 3000          # ~12 years of trading days; the oldest drop off


def _price(s, t):
    m = (s.get("momentum") or {}).get(t) or {}
    v2 = m.get("v2") or {}
    return m.get("price") or (s.get("facts", {}).get(t) or {}).get("price"), \
        m.get("price_date") or v2.get("price_date")


def _adjusted_closes(spy_adj):
    """{date: close} of a dividend-adjusted SPY series; {} for a split-only one (Stooq)."""
    if not spy_adj or not spy_adj.get("dividend_adjusted"):
        return {}
    return {str(d)[:10]: c for d, c in zip(spy_adj.get("dates") or [], spy_adj.get("closes") or [])
            if c}


def _fill_total_return(log, day, spy_adj):
    """Give the entries from the last usable anchor onward their SPY total-return level.
    Idempotent: a re-run with the same fetch writes the same levels."""
    earlier = [e for e in log if e["date"] < day]
    if not earlier:
        log[-1]["spy_tr"] = log[-1]["spy"]          # the level starts at the first close
        return
    adj = _adjusted_closes(spy_adj)
    if not adj:
        return
    anchors = [e for e in earlier if e.get("spy_tr") and e["date"] in adj]
    if anchors:
        a = anchors[-1]
        scale, targets = a["spy_tr"] / adj[a["date"]], [e for e in log if e["date"] > a["date"]]
    else:
        # No level inside the fetch (a log from before B8, or one older than the fetch):
        # start at the oldest entry after the last level that the fetch covers, at its
        # own close; the entries before it keep price return and view() splices there.
        last = max((e["date"] for e in log if e.get("spy_tr")), default="")
        covered = [e for e in log if e["date"] > last and e["date"] in adj and e.get("spy")]
        if not covered:
            return
        first = covered[0]
        first["spy_tr_start"] = True     # a new chain: its level is not comparable to the one before
        scale, targets = first["spy"] / adj[first["date"]], [e for e in log if e["date"] >= first["date"]]
    for e in targets:
        if e["date"] in adj:
            e["spy_tr"] = round(adj[e["date"]] * scale, 4)


def record(s, spy_adj=None):
    """Append or update today's entry. Returns the entry, or None with nothing done.
    `spy_adj` is the SPY series the daily run fetched ({dates, closes,
    dividend_adjusted}); without it today's entry waits for a later run's level."""
    perf = s.setdefault("performance", {})
    log = perf.setdefault("nav", [])
    market = s.get("market") or {}
    spy, day = market.get("spy_close"), str(market.get("as_of") or "")[:10]
    if not spy or not day:
        return None
    holdings = s.get("holdings") or {}
    nav = 0.0
    prices = {}
    for t, h in holdings.items():
        if not h.get("shares"):
            continue
        p, pdate = _price(s, t)
        if not p or not pdate or pdate < day:
            return None
        prices[t] = p
        nav += h["shares"] * p
    cash = float(((s.get("cash") or {}).get("usd")) or 0.0)
    nav += cash
    if nav <= 0:
        return None
    import store as store_mod
    flow = float(perf.get("pending_flow") or 0.0)
    for t, d in (perf.get("pending_shares") or {}).items():
        flow += d * (prices.get(t) or 0.0)
    new_ids, ledger_flow = store_mod.ledger_flows_unbooked(s)
    if log:
        flow += ledger_flow
    if log and log[-1]["date"] == day:
        entry = log[-1]
        entry.update(nav=round(nav, 2), spy=spy, flow=round((entry.get("flow") or 0.0) + flow, 2))
    elif log and log[-1]["date"] > day:
        return None
    else:
        entry = {"date": day, "nav": round(nav, 2), "flow": round(flow, 2) if log else 0.0,
                 "spy": spy}
        log.append(entry)
        del log[:-MAX_ENTRIES]
    _fill_total_return(log, day, spy_adj)
    perf["pending_flow"], perf["pending_shares"] = 0.0, {}
    perf["booked_flows"] = (perf.get("booked_flows") or []) + new_ids
    return entry


def _tr_run(rows):
    """(i0, i1): the last unbroken run of at least two entries with a SPY level on one
    chain, or None. A run never reaches back past an entry that started a new chain
    (spy_tr_start): the level before it came from another anchor, so the ratio across
    them would be a price move labelled total return."""
    i = len(rows) - 1
    while i > 0:
        if not rows[i].get("spy_tr"):
            i -= 1
            continue
        j = i
        while j > 0 and rows[j - 1].get("spy_tr") and not rows[j].get("spy_tr_start"):
            j -= 1
        if j < i:
            return j, i
        i = j - 1
    return None


def _benchmark_levels(rows, span, withholding):
    """SPY levels for `rows` (usable NAV entries): total return net of `withholding` on
    SPY's dividends for the periods inside `span` (i0, i1), price return elsewhere.
    Returns (levels, the dividends' share of SPY's return over the span, in pp)."""
    i0, i1 = span or (len(rows), -1)
    levels, g_net, g_price = [], 1.0, 1.0
    for i, e in enumerate(rows):
        prev = rows[i - 1] if i else None
        if not e.get("spy") or not prev or not prev.get("spy") or levels[-1] is None:
            levels.append(e.get("spy"))
            continue
        r_price = e["spy"] / prev["spy"]
        r = r_price
        if i0 < i <= i1:
            r = r_price + (1 - withholding) * (e["spy_tr"] / prev["spy_tr"] - r_price)
            g_net, g_price = g_net * r, g_price * r_price
        levels.append(levels[-1] * r)
    return levels, round((g_net - g_price) * 100, 2)


def _days(a, b):
    import datetime as dt
    return (dt.date.fromisoformat(b[:10]) - dt.date.fromisoformat(a[:10])).days


def _dividends_unlogged(s, start, end):
    """Why the NAV holds none of the owner's dividends from `start` to `end`, or None
    when the ledger records at least one in that span."""
    import store as store_mod
    if not store_mod.ledger_active(s):
        return "ยังไม่ได้เริ่ม ledger จึงไม่มีปันผลของพอร์ตใน NAV"
    led = s["ledger"]
    started = led.get("started") or min(t["date"] for t in led["txns"])
    if started > start:
        return f"ledger เริ่ม {started} หลังวันเริ่มเทียบ {start} — ปันผลก่อนนั้นไม่อยู่ใน NAV"
    if not any(t["type"] == "DIVIDEND" and start < t["date"] <= end for t in led["txns"]):
        return "ไม่มีรายการ DIVIDEND ใน ledger ช่วงนี้"
    return None


def view(s):
    import config
    log = ((s.get("performance") or {}).get("nav")) or []
    rows = [e for e in log if e.get("nav") and e["nav"] > 0]
    w = config.DIVIDEND_WITHHOLDING
    if not rows:
        out = perf_mod.summary(log)
        out["benchmark"] = "price_return"
        out["max_drawdown_pct"] = ledger_mod.max_drawdown(log)
        return out
    span = _tr_run(rows)
    levels, gap = _benchmark_levels(rows, span, w)
    out = perf_mod.summary([dict(e, spy=lv) for e, lv in zip(rows, levels)])
    out["benchmark_withholding"] = w
    first, last = rows[0]["date"], rows[-1]["date"]
    if span:
        i0, i1 = span
        tr_from, tr_to = rows[i0]["date"], rows[i1]["date"]
        tail = len(rows) - 1 - i1
        out.update(benchmark_tr_from=tr_from, benchmark_tr_to=tr_to, benchmark_tail=tail)
        total = _days(first, last)
        out["benchmark_tr_share"] = round(_days(tr_from, tr_to) / total, 3) if total else 1.0
        notes = []
        if i0:
            notes.append(f"ข้อมูล SPY ที่ดึงมาย้อนได้ถึง {tr_from} — ช่วงก่อนนั้น (ตั้งแต่ {first})"
                         " เทียบแบบราคาอย่างเดียว ไม่รวมปันผล")
        if tail:
            notes.append(f"{tail} วันล่าสุด (หลัง {tr_to}) ยังไม่มีราคา SPY ที่ปรับปันผล"
                         " จึงเทียบแบบราคาอย่างเดียว — Run Daily รอบถัดไปที่ดึงได้จะเติมให้")
        out["benchmark"] = "mixed" if notes else "total_return"
        if notes:
            out["benchmark_note"] = " · ".join(notes)
        out["dividend_gap_pp"] = gap
        why = _dividends_unlogged(s, tr_from, tr_to)
        if why and gap >= 0.05:
            out["dividend_note"] = (
                f"{why}: การเทียบเอียงข้าง SPY เท่ากับปันผลที่คุณได้ในช่วงนี้ (ราว {gap:.2f}%"
                " ถ้าพอร์ตให้ปันผลเท่า SPY พอร์ตที่ปันผลน้อยกว่าจะเอียงน้อยกว่านั้น)"
                " — บันทึก DIVIDEND ที่ได้รับเพื่อให้เทียบกันตรง")
    else:
        out["benchmark"] = "price_return"
        if rows[-1].get("spy_tr") and len(rows) > 1:
            out["benchmark_tr_from"] = last
            out["benchmark_note"] = (f"ระดับ total return ของ SPY เริ่มที่ {last}"
                                     " — ช่วงหลังจากนั้นจะรวมปันผล")
        elif len(rows) > 1:
            missing = sum(1 for e in rows if not e.get("spy_tr"))
            out["benchmark_note"] = f"{missing} จาก {len(rows)} วัน ยังไม่มีระดับ total return ของ SPY"
    out["max_drawdown_pct"] = ledger_mod.max_drawdown(log)
    return out


def ledger_view(s):
    """The Performance tab: the ledger's transactions and what they add up to at the
    closes on file. {"active": False} before the ledger starts."""
    import store as store_mod
    import config
    if not store_mod.ledger_active(s):
        return {"active": False}
    txns = s["ledger"]["txns"]
    book = ledger_mod.replay(txns, config.DIVIDEND_WITHHOLDING)
    held = [t for t, p in book["positions"].items() if p["shares"] > 1e-9]
    prices = {t: _price(s, t)[0] for t in held}
    fx = ((s.get("market") or {}).get("usdthb") or {})
    out = ledger_mod.view(book, {t: p for t, p in prices.items() if p}, store_mod.today(),
                          usdthb=fx.get("rate"),
                          nav_log=((s.get("performance") or {}).get("nav")) or [])
    out.update(active=True, usdthb_date=fx.get("date"),
               txns=sorted(txns, key=lambda x: (x["date"], x["id"]), reverse=True),
               performance=view(s), withholding=config.DIVIDEND_WITHHOLDING)
    return out


def fv_track_view(s):
    """The Performance tab's fair-value tracking block (D16): every current holding's FV
    history against its price, and the moves no input explains."""
    from domain import fv_track
    import store as store_mod
    return fv_track.book_summary(s.get("fv_history") or {}, (s.get("holdings") or {}).keys(),
                                 store_mod.today())
