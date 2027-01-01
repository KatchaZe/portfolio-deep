"""
Daily momentum run (no FMP quota unless Yahoo is blocked).

  fetch_daily(tickers, fmp_key)   NETWORK, run OUTSIDE store.LOCK, in parallel
  commit_daily(s, fetched)        STORE, caller holds store.LOCK

Per ticker: short-window indicators (RSI/MACD/DBBMV, secondary) plus the
composite momentum (primary) under "v2". The market regime (SPY) travels under
the reserved MARKET_KEY and is committed to s["market"].
"""
import logging

import config
from sources import yahoo
from domain import indicators, momentum, pricing
from pipeline import prices, market_valuation, batch

log = logging.getLogger("portfolio.daily")

MARKET_KEY = "^MARKET"
# SPY's adjusted series rides in the market payload from fetch to commit only: the NAV
# log chains its total-return level from it, and the store never keeps it.
SPY_ADJ_KEY = "_spy_adj"
ADJ_KEY = "_adj"                # each ticker's own, for the signal log's due returns; same rule


def spy_series(fmp_key):
    """SPY adjusted closes; ~2y is enough for SMA200, the regression beta and the weekly
    stage (104 weeks)."""
    s = prices.fetch_daily_adjusted("SPY", fmp_key, rng="2y")
    vols = s.get("volumes") if len(s.get("volumes") or []) == len(s.get("closes") or []) else None
    s["closes"], s["dates"], s["volumes"] = pricing.completed_bars(s.get("closes"), s.get("dates"), None, vols)
    return s


def beta_vs_spy(series, spy):
    """(regression beta vs SPY, last common date) on completed bars: the one beta the
    holdings, the watchlist and the Sector scout show (E82). Weekly returns are sampled
    back from the last common date, so two runs on different days differ (NVDA: 1.94
    through 2026-11-19, 2.03 through 2026-11-20, 1.85 through 2026-11-23 on one series)."""
    if not series or not spy:
        return None, None
    c, d = pricing.completed_bars(series.get("closes"), series.get("dates"))
    mc, md = pricing.completed_bars(spy.get("closes"), spy.get("dates"))
    common = set(str(x)[:10] for x in d) & set(str(x)[:10] for x in md)
    return momentum.regression_beta(c, d, mc, md), (max(common) if common else None)


def short_indicators(t):
    """RSI/MACD/DBBMV over the short series; {} when the indicators refuse it.
    Raises when no price source answers."""
    c = prices.fetch_daily_series(t)
    closes, dates, vols = pricing.completed_bars(c["closes"], c["dates"], pricing.cut_for(t), c["volumes"])
    m = indicators.compute(t, closes, vols, dates)
    return {} if "error" in m else m


def composite_momentum(t, fmp_key, market=None):
    """(composite dict or None when it cannot be computed, the long series used).
    `market` is the SPY series for the relative component. Holdings and watchlist
    share this one window: the S9 reversal needs 756 bars, so 5y / 780 is demanded.
    Raises when no price source answers."""
    lc = prices.fetch_daily_adjusted(t, fmp_key, rng="5y", full_bars=780)
    # the T-1 rule: an open session's bar is a live quote, not a close
    closes, dates, vols = pricing.completed_bars(lc["closes"], lc["dates"], pricing.cut_for(t),
                                                 lc.get("volumes"))
    mv = momentum.compute(t, closes, dates, lc["dividend_adjusted"], market=market)
    if "error" in mv:
        return None, lc
    mv["stage"] = _stage(closes, dates, vols, market, t)
    mv["src"] = lc.get("source")
    mv["price_date"] = str(dates[-1])[:10] if dates else None
    mv["quality"] = lc.get("quality")
    return mv, lc


def _stage(closes, dates, vols, market, t):
    """Weinstein stage (plan 5b, phase A: a readout only). Never breaks the momentum row."""
    from domain import stage as stage_mod
    try:
        return stage_mod.compute(closes, dates, vols, market)
    except Exception as e:
        log.warning("%s stage failed: %s", t, e)
        return {"stage": None, "reason": "คำนวณ stage ไม่ได้"}


# Market context for the strip (plan 5b): SPY, gold and bitcoin, quota-free (Yahoo/Stooq)
STAGE_ASSETS = (("SPY", "S&P 500 (SPY)"), ("GLD", "ทองคำ (GLD)"), ("BTC-USD", "Bitcoin (BTC)"))


def market_stages(sp):
    """{symbol: stage payload + label} for SPY (its own series, no RS) and GLD / BTC-USD
    (RS vs SPY). A failed fetch leaves that asset out with the reason."""
    out = {}
    for sym, label in STAGE_ASSETS:
        try:
            if sym == "SPY":
                if not sp:
                    raise RuntimeError("no SPY series")
                c, d, v = sp.get("closes"), sp.get("dates"), sp.get("volumes")
                mk = None
            else:
                lc = prices.fetch_daily_adjusted(sym, "", rng="5y", full_bars=780)
                c, d, v = pricing.completed_bars(lc["closes"], lc["dates"], pricing.cut_for(sym),
                                                 lc.get("volumes"))
                mk = sp
            out[sym] = dict(_stage(c, d, v, mk, sym), label=label)
        except Exception as e:
            log.warning("%s market stage failed: %s", sym, e)
            out[sym] = {"stage": None, "label": label, "reason": "ดึงราคาไม่ได้รอบนี้"}
    return out


def _daily_one(t, fmp_key, sp):
    """Per-ticker daily payload. Never raises (each part is contained)."""
    m = {}
    try:
        m = short_indicators(t)
    except Exception as e:
        log.warning("%s daily momentum failed: %s", t, e)
    try:
        mv, lc = composite_momentum(t, fmp_key, market=sp)
        if mv is not None:
            if sp:                     # regression beta vs SPY: cross-check of the vendor beta
                try:
                    b, _ = beta_vs_spy(lc, sp)
                    if b is not None:
                        mv["beta_calc"] = b
                except Exception as e:
                    log.warning("%s beta_calc failed: %s", t, e)
            m["v2"] = mv
            if lc.get("dividend_adjusted"):
                closes, dates = pricing.completed_bars(lc["closes"], lc["dates"], pricing.cut_for(t))[:2]
                m[ADJ_KEY] = {"dates": [str(d)[:10] for d in dates[-400:]], "closes": list(closes[-400:])}
    except Exception as e:
        log.warning("%s daily momentum_v2 failed: %s", t, e)
    return m


def _market_pe(prev_market, live_date=None):
    """(pe, live, as_of, source). SPY live; else the last live P/E no older than 30 days
    (pipeline/lastgood); else the saved MARKET_PE. On Render Yahoo is often blocked, and
    the saved 25.1 was four months old by October 2026."""
    from pipeline import lastgood
    pe_live = yahoo.fetch_market_pe()
    if pe_live is not None:
        return pe_live, True, live_date or store_today(), "SPY live"
    got = lastgood.market_pe(prev_market, lastgood.date_of(store_today()))
    if got:
        return got[0], False, got[1], f"last live SPY P/E ({got[1]})"
    return config.MARKET_PE, False, None, f"saved MARKET_PE ({config.MARKET_PE_AS_OF})"


def store_today():
    import store
    return store.today()


def _market_overview(sp, prev_market=None):
    """S9 regime + S16/S35 12m benchmark + S32/33 valuation overlay from SPY."""
    mkt = momentum.market_state(sp["closes"])
    mkt["stages"] = market_stages(sp)
    mkt["ret_12m"] = momentum.roc(sp["closes"], 252)
    mkt["as_of"] = sp["dates"][-1] if sp.get("dates") else None
    mkt["spy_close"] = sp["closes"][-1] if sp.get("closes") else None
    mkt[SPY_ADJ_KEY] = {"dates": [str(d)[:10] for d in sp.get("dates") or []],
                        "closes": list(sp.get("closes") or []),
                        "dividend_adjusted": bool(sp.get("dividend_adjusted"))}
    # USD/THB last close, for the ledger's baht view; the previous one when Yahoo fails
    try:
        fx = yahoo.fetch_fx_series("THB=X", rng="5d")
        mkt["usdthb"] = {"rate": fx[-1]["v"], "date": fx[-1]["d"]} if fx else (prev_market or {}).get("usdthb")
    except Exception:
        mkt["usdthb"] = (prev_market or {}).get("usdthb")
    try:
        rf, rf_live = yahoo.fetch_treasury_10y()
        from pipeline.fundamentals import refresh_implied_erp
        refresh_implied_erp()
        # S&P 500 trailing P/E read live from SPY; the saved MARKET_PE only when Yahoo fails
        pe, pe_live, pe_date, pe_src = _market_pe(prev_market, mkt.get("as_of"))
        from sources.damodaran_snapshot import ERP_HISTORY
        mkt["valuation"] = market_valuation.overlay(rf, config.ERP, pe, ERP_HISTORY)
        mkt["valuation"]["market_pe"] = pe
        mkt["valuation"]["market_pe_live"] = pe_live
        # the day the P/E in use was read live (kept through a last-good reuse)
        mkt["valuation"]["market_pe_live_date"] = pe_date
        mkt["valuation"]["market_pe_source"] = pe_src
        # a fallback Rf moves the Fed-model spread; the strip says so instead of
        # presenting 4.3% as today's yield
        mkt["valuation"]["rf_live"] = bool(rf_live)
        # assumption freshness, so the UI can flag a stale ERP/PE
        mkt["valuation"]["erp_as_of"] = config.ERP_AS_OF
        mkt["valuation"]["market_pe_as_of"] = (pe_date[:7] if pe_date else config.MARKET_PE_AS_OF)
        mkt["valuation"]["erp_stale_months"] = config.ERP_STALE_MONTHS
    except Exception as e:
        log.warning("market valuation overlay failed: %s", e)
    return mkt


def fetch_daily(tickers, fmp_key="", prev_market=None):
    """NETWORK PHASE. `fmp_key` is spent only if Yahoo is blocked (the long
    ladder's FMP tier); pass "" to keep the run quota-free. Run OUTSIDE store.LOCK.
    `prev_market` (the store's last market block, read-only) carries the last live
    S&P P/E for the 30-day reuse."""
    # SPY first, so every ticker can compute its regression beta
    sp = None
    try:
        sp = spy_series(fmp_key)
    except Exception as e:
        log.warning("SPY fetch failed (beta_calc + market_state skipped): %s", e)

    out = {}
    futs = batch.run_parallel(lambda t: _daily_one(t, fmp_key, sp), tickers)
    for t in tickers:
        m = futs[t].result()
        if m:
            out[t] = m
    try:
        out[MARKET_KEY] = _market_overview(sp if sp is not None else spy_series(fmp_key),
                                           prev_market)
    except Exception as e:
        log.warning("market_state SPY failed: %s", e)
    return out


def commit_daily(s, fetched):
    """STORE PHASE, merge momentum. Caller must hold store.LOCK.
    Returns the holdings tickers that were updated."""
    spy_adj, adj = None, {}
    for t, m in fetched.items():
        if t == MARKET_KEY:
            m = dict(m)
            spy_adj = m.pop(SPY_ADJ_KEY, None)
            s["market"] = m
        else:
            m = dict(m)
            adj[t] = m.pop(ADJ_KEY, None)
            s["momentum"][t] = m
    try:                               # the performance log must never break a commit
        from pipeline import performance
        performance.record(s, spy_adj=spy_adj)
    except Exception as e:
        log.warning("performance snapshot failed: %s", e)
    try:                               # nor may the record of what the card said today
        from pipeline import signal_log
        signal_log.record(s)
        signal_log.settle(s, adj, spy_adj)
    except Exception as e:
        log.warning("signal log failed: %s", e)
    import store as store_mod
    store_mod.keep_implied_erp(s)
    return [t for t in fetched if t != MARKET_KEY]


def close_dates(s):
    """{holding: date of the close on file, or None}."""
    mom = s.get("momentum") or {}
    return {t: ((mom.get(t) or {}).get("v2") or {}).get("price_date") for t in s.get("holdings") or {}}


def run_summary(before, s, updated):
    """What the button says it did: the newest close now on file, whether it is newer than
    the one before the run, and which holdings are not on it. `before` = close_dates taken
    before the commit, `updated` = commit_daily's return."""
    now = close_dates(s)
    newest = max((d for d in now.values() if d), default=None)
    was = max((d for d in before.values() if d), default=None)
    behind = sorted(t for t, d in now.items() if d != newest or t not in updated)
    return {"close_date": newest, "new_close": bool(newest and (was is None or newest > was)),
            "total": len(now), "on_close": len(now) - len(behind), "behind": behind}
