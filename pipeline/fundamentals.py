"""
Fundamentals refresh: SEC + FMP + Yahoo (+ optional Finnhub / Alpha Vantage)
-> normalize -> validate -> engine, per ticker, then a free sector peer-median pass.

  fetch_fundamentals(tickers, ...)   NETWORK, run OUTSIDE store.LOCK, in parallel
  commit_fundamentals(s, fetched)    STORE, caller holds store.LOCK

`analyze` is a sequence of enrichment steps over one FinancialFacts. Each FMP
step returns the number of FMP calls it spent, for the quota counter.
"""
import logging

import config
from sources import sec_edgar, sec_gap, yahoo, fmp, finnhub, alphavantage, damodaran
from domain import pricing
from domain import fv_outlier
from domain import fiscal_quarter
from domain.facts import FinancialFacts, apply_overrides
from domain.engine import get_engine
from pipeline import (normalize, rev_track, consensus, surprise_backfill,
                      dataquality, batch)
from pipeline import finish, fv_split, lastgood, moat_edge, peers, quarterly, fmp_cache
from pipeline.cik import resolve_cik
import store as store_mod

log = logging.getLogger("portfolio.fundamentals")

# fmp.fetch calls every endpoint in fmp.ENDPOINTS (8), not 4: the old figure under-
# reserved and under-counted the day's FMP use (live 2026-10-24: the app read 242/250
# while FMP itself had already refused)
STALE_FALLBACK_CALLS = len(fmp.ENDPOINTS)
FALLBACK_CORE = ("income_annual", "balance_annual", "cashflow_annual")


fetch_roc_table = finish.fetch_roc_table


def refresh_implied_erp():
    """Read Damodaran's current implied ERP (cached a week) and re-apply the
    assumption overlay so this refresh prices on it. Never fatal."""
    try:
        if damodaran.fetch_implied_erp(cache_dir=config.CACHE_DIR, user_agent=config.SEC_USER_AGENT):
            store_mod.reapply_assumptions()
    except Exception as e:
        log.warning("implied ERP refresh failed: %s", e)


def analyze(ticker, rf, fmp_key="", rf_live=True, roc_table=None, quota_left=None, prev=None,
            overrides=None):
    """Fetch -> normalize -> validate -> engine. Returns (facts, valuation, fmp_calls).
    NETWORK ONLY, never touches the store, safe to run outside store.LOCK.

    `quota_left` is a batch.Budget for the OPTIONAL FMP spend (the stale-financials
    fallback); None = unlimited (single-ticker paths). `prev` is the ticker's facts
    dict from the last refresh (read-only), for the 30-day last-good consensus.
    `overrides` is the ticker's stored per-ticker overrides {field: entry} (read-only),
    put on the facts before the engine runs (review C17)."""
    t = ticker.upper().strip()
    cik, name = resolve_cik(t)
    sec_cf = sec_edgar.fetch_companyfacts(
        cik, config.SEC_USER_AGENT, cache_dir=config.CACHE_DIR,
        ttl_hours=config.SEC_CACHE_TTL_HOURS, min_interval=config.SEC_MIN_INTERVAL) if cik else None
    sec_cf = sec_gap.complete(cik, sec_cf, config.SEC_USER_AGENT, cache_dir=config.CACHE_DIR,
                              throttle=lambda: sec_edgar._throttle(config.SEC_MIN_INTERVAL))
    fx, sec_ccy = _sec_fx(t, sec_cf)
    filed = sec_gap.newest_filing(sec_cf)
    profile, fmp_calls, profile_src = _fmp_profile(t, fmp_key)
    splits = _split_history(t) if sec_cf else None
    from sources.industries import securities_are_operating
    operating_sec = securities_are_operating(t, fmp.parse_profile(profile).get("industry"))

    ff = normalize.build(t, sec_cf, profile, _yahoo_answer(t), fx_rate=fx, company=name,
                         splits=splits, cash_excludes_securities=operating_sec)
    if profile_src:
        ff.provenance["fmp_cache.profile"] = profile_src
    _t1_price(ff, t)
    if operating_sec:
        ff.flags.append("health insurer: short-term investments back claim reserves - "
                        "cash is cash and equivalents only")
    if splits is None and sec_cf:
        ff.flags.append("split history unavailable (Yahoo) - splits found from the share "
                        "count only")
    if not rf_live:
        ff.flags.append(f"Rf fallback {round(rf*100,2)}% — live 10Y Treasury yield unavailable")
    ff.sec_gap = (sec_cf or {}).get("_sec_gap")
    ff.sic = (sec_cf or {}).get("_sic")
    if isinstance(sec_cf, dict) and sec_cf.get("_stale_cache"):
        ff.flags.append("SEC via stale cache (network failed) — figures may lag the latest filing")

    fmp_calls += _stale_financials_fallback(ff, t, name, fmp_key, sec_ccy, fx, quota_left, filed)
    fmp_calls += _quote_fallback(ff, t, fmp_key)
    quarterly.run(ff, t, sec_ccy, fx, config.ALPHAVANTAGE_API_KEY, config.CACHE_DIR,
                  yahoo.fetch_fx_to_usd)
    _fundamentals_crosscheck(ff, t)
    fmp_calls += _earnings_surprises(ff, t, fmp_key)
    estimates, calls = _estimate_path(ff, t, fmp_key, prev, filed)
    fmp_calls += calls
    fmp_calls += _surprise_backfill(ff, t, fmp_key)
    _blend_forward_eps(ff, t, estimates, prev)
    _finish_consensus_sources(ff)
    _plan_refusal_flags(ff, t, fmp_key)
    _own_pe_percentile(ff, t)
    finish.finish(ff, t, rf, roc_table, filing_mix=lambda: _auto_revenue_mix(ff, t, cik))
    apply_overrides(ff, overrides)
    val = get_engine().evaluate(ff, rf=rf)
    moat_edge.attach(ff, val, rf)
    return ff, val, fmp_calls


def _yahoo_answer(t):
    """Yahoo's live quoteSummary, or what the user's PC last read when Yahoo refuses."""
    from sources import yahoo_import as yi
    return yi.stand_in(yahoo.fetch_consensus(t), t, _app_today(),
                       lambda: yi.load(config.YAHOO_IMPORT_PATH, config.YAHOO_IMPORT_NAME))


def _read_on(ff, uses_yahoo):
    """The day a consensus figure was read: today, or the PC's day when it is Yahoo's from there."""
    return (ff.provenance.get("yahoo_read_on") if uses_yahoo else None) or store_mod.today()


def _t1_price(ff, t):
    """Value against the last completed session's close (the project's T-1 rule), not
    the live quote FMP and Yahoo hand back mid-session. Market cap moves with it, so
    the share count derived from mcap / price is unchanged."""
    try:
        ch = yahoo.fetch_chart(t, rng="5d", interval="1d")
        close, day = pricing.t1_close(ch.get("closes"), ch.get("dates"))
    except Exception as e:
        log.warning("%s T-1 close failed: %s", t, e)
        close = day = None
    if not close:
        if ff.price:
            ff.flags.append("price is the live quote: the previous close was unavailable")
        return
    if ff.price and ff.market_cap:
        ff.market_cap = ff.market_cap * close / ff.price
    ff.set("price", round(close, 4), f"yahoo close {day} (T-1)")
    _price_found(ff)


def _price_found(ff):
    """normalize flags "missing price" when the quote fails (Yahoo 429); a later source
    that finds one makes the flag false (E146)."""
    if ff.price and "missing price" in ff.flags:
        ff.flags.remove("missing price")


def _split_history(t):
    """[(ex-date, ratio)] from Yahoo, [] when the stock never split, None on failure."""
    try:
        return yahoo.fetch_splits(t)
    except Exception as e:
        log.warning("%s split history failed: %s", t, e)
        return None


def _sec_fx(t, sec_cf):
    """(fx_to_usd or None, SEC's reporting currency). The currency belongs to SEC's
    numbers ONLY: any other source reports in its own, so this rate must never be
    reused for another source's figures."""
    fx, sec_ccy = None, "USD"
    if sec_cf:
        try:
            sec_ccy = (sec_edgar.extract(sec_cf).get("currency") or "USD").upper()
            if sec_ccy != "USD":
                fx = yahoo.fetch_fx_to_usd(sec_ccy)
        except Exception as e:
            log.warning("%s FX lookup failed: %s", t, e)
    return fx, sec_ccy


def _fmp_profile(t, fmp_key):
    """(profile json or None, FMP calls, provenance line or None). Sector, industry,
    country and beta move over months, so the profile is reused for 30 days; its price
    is dropped on a cache hit, so a missing T-1 close is filled by the live quote
    fallback instead of a month-old price."""
    if not fmp_key:
        return None, 0, None
    try:
        use = fmp_cache.CACHE.get("profile", t, lambda: fmp.fetch_profile(t, fmp_key),
                                  ok=lambda j: bool(j))
    except Exception as e:
        log.warning("%s FMP profile failed: %s", t, e)
        return None, 0, None
    data = use.data or None
    if use.hit and data:
        data = [{k: v for k, v in p.items() if k != "price"} if isinstance(p, dict) else p
                for p in (data if isinstance(data, list) else [data])]
    return data, (0 if use.hit else 1), use.source


def _stale_financials_fallback(ff, t, name, fmp_key, sec_ccy, fx, quota_left, filed=None):
    """SEC companyfacts can lag per ticker (TSM stops at FY2024 while other foreign
    filers carry FY2025). When the financials are stale, try FMP before degrading
    the row. The +4 calls are optional spend, so they are reserved against the live
    budget at the point of spend: budgeting them up front for every ticker would
    refuse half the portfolio for a branch that fires on almost none of it."""
    if not (fmp_key and any(d["code"] == "stale_financials" for d in dataquality.assess(ff))):
        return 0
    refused = []

    def buy():
        if not batch.quota_take(quota_left, STALE_FALLBACK_CALLS):
            refused.append(True)
            return None
        return fmp.fetch(t, fmp_key)

    use = fmp_cache.CACHE.get("statements", t, buy, ok=_bundle_ok, newest_filed=filed)
    if refused:
        # live 2026-10-24: TSM silently fell back to its FY2024 SEC base when the
        # day's FMP budget ran short
        ff.flags.append("งบ SEC เก่าและวันนี้โควตา FMP เหลือไม่พอเรียกแหล่งสำรอง — "
                        f"ใช้งบเดิมไปก่อน {batch.RETRY_MARK}")
        return 0
    bundle = use.data
    calls = 0 if use.hit else bundle.get("_calls", STALE_FALLBACK_CALLS)
    ff.provenance["fmp_cache.statements"] = use.source
    try:
        alt = FinancialFacts(t, company=name)
        fmp.parse(bundle, alt)
        # The fallback is converted at ITS OWN currency, not SEC's: TSM's 20-F reads
        # USD at SEC while FMP reports TWD, and the policy refuses the fallback when
        # no rate is found (stale-but-coherent beats fresh-but-mixed).
        _, notes = dataquality.apply_stale_fallback(
            ff, alt, sec_ccy, fx, yahoo.fetch_fx_to_usd)
        ff.flags.extend(notes)
    except Exception as e:
        log.warning("%s stale-financials fallback failed: %s", t, e)
        ff.flags.append("งบเก่าและดึงแหล่งสำรองไม่สำเร็จ — หัก confidence")
    return calls


def _plan_refusal_flags(ff, t, fmp_key):
    """Name every FMP endpoint the plan refused for `t` (remembered 7 days, not re-sent)."""
    refusals = fmp._refusals() if fmp_key else None
    if refusals is None:
        return
    for e in refusals.for_ticker(fmp.key_id(fmp_key), t):
        ff.flags.append(f"FMP แพ็กเกจปัจจุบันไม่ครอบคลุม {e['endpoint']} ของ {t} "
                        f"(HTTP {e['status']}: {e['reason']}; ไม่ส่งซ้ำถึง {e['until']})")
        ff.provenance[f"fmp_refused.{e['endpoint']}"] = f"HTTP {e['status']} until {e['until']}"


def _bundle_ok(bundle):
    """The three statements the fallback is for answered with data. The free tier
    refuses some of the other endpoints (TTM, key metrics) for some symbols; requiring
    those too meant TSM's bundle was never cached and was bought again every refresh."""
    return isinstance(bundle, dict) and all(
        isinstance(bundle.get(k), list) and bundle[k] for k in FALLBACK_CORE)


def _quote_fallback(ff, t, fmp_key):
    """Foreign filers (e.g. NVO) have no SEC share count, so when Yahoo is degraded
    the engine has nothing to anchor on. Spent only when price/shares are missing."""
    if not (fmp_key and (ff.shares_diluted is None or ff.price is None)):
        return 0
    calls = 0
    try:
        q = fmp.parse_quote(fmp.fetch_quote(t, fmp_key))
        calls = 1
        filled = []
        if ff.price is None and q.get("price"):
            ff.set("price", q["price"], "fmp/quote"); filled.append("price")
        if ff.shares_diluted is None and q.get("shares"):
            ff.set("shares_diluted", q["shares"], "fmp/quote"); filled.append("shares")
        if filled:
            ff.flags.append(f"{'/'.join(filled)} via FMP quote (sec/yahoo gap)")
            _price_found(ff)
    except Exception as e:
        log.warning("%s FMP quote fallback failed: %s", t, e)
    return calls


def _optional_earnings(t, label, key, fetch, parse):
    """A keyed free source's parsed list, or None (absent key, failure, empty)."""
    if not key:
        return None
    try:
        return parse(fetch(t, key)) or None
    except Exception as e:
        log.warning("%s %s failed: %s", t, label, e)
        return None


def _earnings_surprises(ff, t, fmp_key):
    """EPS-surprise cross-check across every available source. The reconcile picks a
    primary track record, tags which sources confirm it, and flags a latest-quarter
    beat-vs-miss disagreement."""
    calls = 0
    by_source = {}
    if ff.earnings_surprises:
        by_source["yahoo"] = ff.earnings_surprises
    if fmp_key:
        try:
            raw = fmp.fetch_earnings(t, fmp_key)
            calls = 1
            by_source["fmp"] = fmp.parse_earnings(raw)
            # immediate revenue surprise from the SAME response (no extra call)
            ff.rev_surprises_fmp = fmp.parse_revenue_surprises(raw)
        except Exception as e:
            log.warning("%s FMP earnings failed: %s", t, e)
    fh = _optional_earnings(t, "Finnhub earnings", config.FINNHUB_API_KEY,
                            finnhub.fetch_earnings, finnhub.parse_earnings)
    if fh:
        by_source["finnhub"] = fh
    # cached 7 days: uncached, one call per name per refresh (21 holdings + the
    # watchlist) would spend the free 25/day before EARNINGS_ESTIMATES got any
    av = _optional_earnings(t, "AlphaVantage earnings", config.ALPHAVANTAGE_API_KEY,
                            lambda sym, key: alphavantage.cached(
                                "earnings", sym, key, alphavantage.fetch_earnings,
                                config.CACHE_DIR)[0],
                            alphavantage.parse_earnings)
    if av:
        by_source["alphavantage"] = av
    # FMP dates its rows by the report; every other track by the period end (E147)
    ends = fiscal_quarter.period_ends_of(ff)
    if by_source.get("fmp"):
        by_source["fmp"] = fiscal_quarter.align(by_source["fmp"], ends)
    if ff.rev_surprises_fmp:
        ff.rev_surprises_fmp = fiscal_quarter.align(ff.rev_surprises_fmp, ends)
    rec = consensus.reconcile_earnings(by_source)
    if rec["list"]:
        ff.earnings_surprises = rec["list"]
        ff.provenance["earnings_surprises"] = rec["provenance"]
        if rec["disagree"]:
            ff.flags.append("earnings beat/miss disagree across sources")
        if "yahoo" not in by_source and rec["primary"]:
            ff.flags.append(f"earnings via {rec['primary']} (yahoo earningsHistory empty)")
    return calls


def _estimate_path(ff, t, fmp_key, prev=None, filed=None):
    """Consensus revenue path. The resolver asks FMP analyst-estimates, then the
    consensus import file (Bigdata.com via a Claude task); the file fills the path only
    when FMP has none or answers in a non-USD currency (_resolve_consensus), and is
    otherwise the cross-check whose >5% differences are flagged. Then Yahoo's revenue estimates, Alpha Vantage EARNINGS_ESTIMATES, and the
    last live path no older than 30 days (flagged). Returns (raw FMP estimates, FMP
    calls); the raw FMP response is reused as a forward-EPS candidate."""
    estimates, calls = None, 0
    near = _yahoo_years(ff)
    if fmp_key:
        try:
            use = fmp_cache.CACHE.get("estimates", t, lambda: fmp.fetch_estimates(t, fmp_key),
                                      ok=bool, newest_filed=filed)
            estimates, calls = use.data, (0 if use.hit else 1)
            ff.provenance["fmp_cache.estimates"] = use.source
            # FMP estimates are in FMP's statement currency (fmp_currency): the anchor is
            # the last fiscal year's revenue in that currency, or FMP's own row for that
            # year when ff money was FX-converted by the filer path (ASML, NVO)
            anchor = None if ff.provenance.get("fx") else _fmp_anchor(ff)
            path = fmp.parse_estimate_path(estimates, ff.last_annual_end, latest_revenue=anchor)
            for k in ("fwd_growth_near", "fwd_growth_far", "n_analysts", "fwd_growth_y1",
                      "n_analysts_y2", "rev_growth_path"):
                if path.get(k) is not None:
                    ff.set(k, path[k], "fmp/estimates")
        except Exception as e:
            log.warning("%s FMP estimates failed: %s", t, e)
    fmp_years = ff.rev_growth_path if ff.provenance.get("rev_growth_path") == "fmp/estimates" else None
    res = _resolve_consensus(ff, t, fmp_key, estimates)
    if res.record and res.record.source.startswith("import:") and (
            ff.provenance.get("rev_growth_path") != "fmp/estimates" or fmp_currency(ff) != "USD"):
        _import_path(ff, res.record)
    _yahoo_growth_fallback(ff)
    if not ff.rev_growth_path:
        _alphavantage_path(ff, t)
        near = near or (ff.rev_growth_path if ff.rev_growth_path else None)
    _combine_years(ff, t, near, fmp_years, res)
    if ff.rev_growth_path:
        ff.consensus_as_of = _read_on(ff, (ff.provenance.get("rev_growth_path") or "").startswith("yahoo"))
    else:
        _last_good_path(ff, prev)
    return estimates, calls


def _yahoo_years(ff):
    """Yahoo's one or two fiscal years as normalize left them, before FMP or the file
    replaces them; None without them."""
    return ff.rev_growth_path if ff.provenance.get("rev_growth_path") == "yahoo" else None


# row flags that describe the path _combine_years has just replaced
_REPLACED_NOTES = ("consensus จาก Bigdata", "consensus import replaced", "ประมาณการรายได้จาก FMP แปลงเป็น",
                   "consensus import not used: rejected: stale")


def _combine_years(ff, t, near, fmp_years, res):
    """Fresh near years joined to the longest later years at hand (user decision 2026-12-29,
    Bigdata.com's credits ended). Growth rates only, so no currency is mixed:
      - a file read within FRESH_DAYS, or FMP answering in USD: nothing to do;
      - FMP answering in another currency (TSM): Yahoo's year 1, then FMP's own growth. Its
        exchange-rate restatements move year 1 only, never the growth between forecasts;
      - otherwise Yahoo's years 1-2, then the file's growth for years 3+ up to
        OUTYEAR_MAX_AGE_DAYS old. Past that the two years stand alone and the engine fades."""
    from sources import consensus_import as ci
    local = fmp_currency(ff) != "USD"
    if not near or (fmp_years and not local):
        return
    if res.record and res.record.source.startswith("import:"):
        age = lastgood.age_days(res.record.as_of, _app_today())
        if age is not None and age <= ci.FRESH_DAYS:
            return
    who = "alphavantage" if ff.provenance.get("rev_growth_path") == "alphavantage/estimates" else "yahoo"
    if fmp_years and len(fmp_years) > 1:
        path, tg = list(near[:1]) + list(fmp_years[1:]), f"{who}+fmp/estimates"
        note = f"การเติบโตปี 1 จาก {who} ปี 2-{len(path)} จาก FMP"
    else:
        rec, later = _file_growth(ff, t, ci.OUTYEAR_MAX_AGE_DAYS)
        if len(later) <= len(near):
            if (ff.provenance.get("rev_growth_path") or "").startswith("import:"):
                ff.set("rev_growth_path", list(near), who)
            return
        k = len(near)
        path, tg = list(near) + later[k:], f"{who}+{rec.source} ({rec.as_of})"
        note = (f"การเติบโตปี 1-{k} จาก {who} ปี {k + 1}-{len(path)} จากไฟล์ Bigdata.com ที่อ่าน {rec.as_of} "
                f"(อายุ {lastgood.age_days(rec.as_of, _app_today())} วัน ใช้ได้ไม่เกิน {ci.OUTYEAR_MAX_AGE_DAYS} วัน)")
    ff.set("rev_growth_path", path, tg)
    ff.set("fwd_growth_y1", path[0][0], tg)
    ff.set("n_analysts", path[0][1], tg)
    if len(path) > 1:
        ff.set("fwd_growth_near", path[1][0], tg)
        ff.set("n_analysts_y2", path[1][1], tg)
    ff.flags = [x for x in ff.flags if not str(x).startswith(_REPLACED_NOTES)] + [note]


def _file_growth(ff, t, max_age):
    """(record, [[growth, analysts], ...]) of the import file's unreported years, or
    (None, []) when it has none that fits the filer."""
    from sources import consensus_import as ci
    from sources.consensus_source import Refusal, revenue_path
    src = _import_source(max_age)
    rec = src.get(t) if src else None
    if rec is None or isinstance(rec, Refusal):
        return None, []
    anchor = revenue_in(ff, rec.currency)
    if ci.check_against_filings(rec, ff.last_annual_end, anchor, None, rec.currency):
        return None, []
    return rec, revenue_path(rec, ff.last_annual_end, anchor)


def fmp_currency(ff):
    """The currency FMP reports this company in: a fallback's ("fx_fallback": TSM in TWD
    while its 20-F reads USD at SEC), else the filer's reporting currency."""
    import re
    m = re.match(r"([A-Z]{3})->USD", str(ff.provenance.get("fx_fallback") or ""))
    return m.group(1) if m else reporting_fx(ff)[0]


def _fmp_anchor(ff):
    """Last fiscal year's revenue in FMP's currency; None when no rate makes it so (FMP's
    own row for that year anchors instead). TSM 2026-12-14: the USD figure against FMP's
    TWD estimates made year 1 +100% (capped) and FV $504."""
    ccy = fmp_currency(ff)
    if ccy == "USD":
        return (ff.revenue_annuals or [None])[0]
    return revenue_in(ff, ccy) if rate_to_usd(ff, ccy) else None


def _fmp_consensus(ff, t, fmp_key, estimates):
    """FMP's answer as a ConsensusRecord, or the Refusal that says why there is none."""
    from sources.consensus_source import Refusal, fmp_record
    if not fmp_key:
        return Refusal("fmp", "no FMP_API_KEY")
    refusals = fmp._refusals()
    for e in (refusals.for_ticker(fmp.key_id(fmp_key), t) if refusals else []):
        if e["endpoint"] == "analyst-estimates (annual)":
            return Refusal("fmp", f"แพ็กเกจปัจจุบันไม่ครอบคลุม analyst-estimates ({e['reason']})")
    # FMP's estimates are in the reporting currency, whatever ff.currency says after FX
    rec = fmp_record(t, estimates, store_mod.today(), fmp_currency(ff))
    return rec or Refusal("fmp", "no analyst-estimates rows")


def _fundamentals_crosscheck(ff, t):
    """D36: SEC against Bigdata.com's statements (fundamentals_import.json): flag a filed
    year that disagrees by more than 2%, fill only what SEC lacks. Never fails a refresh."""
    from sources import fundamentals_import as fi
    if not config.FUNDAMENTALS_IMPORT_ENABLED:
        return
    try:
        rec = fi.load(config.FUNDAMENTALS_IMPORT_PATH, config.FUNDAMENTALS_IMPORT_NAME,
                      _app_today()).get(t)
        if not rec:
            return
        ccy, fx, _ = reporting_fx(ff)
        # same currency: one rate; else each year's rate is read off its own filing
        ff.flags.extend(fi.crosscheck(ff, rec, fx if (rec["currency"] == ccy and fx) else None))
    except Exception as e:
        log.warning("%s fundamentals import check failed: %s", t, e)


def _import_source(max_age=None):
    from sources import consensus_import as ci
    if not config.CONSENSUS_IMPORT_ENABLED:
        return None
    try:
        return ci.source(config.CONSENSUS_IMPORT_PATH, config.CONSENSUS_IMPORT_NAME,
                         _app_today(), max_age or config.CONSENSUS_IMPORT_MAX_AGE_DAYS)
    except Exception as e:                   # a Drive or disk problem is not a refresh failure
        log.warning("consensus import unavailable: %s", e)
        return None


def reporting_fx(ff):
    """(reporting currency, local -> USD rate, converted?) of the filer's figures (E158).
    normalize converts a non-USD filer at one spot rate and records "EUR->USD 1.097";
    a USD filer is ("USD", 1.0, False); a non-USD filer left unconverted has no rate."""
    import re
    m = re.match(r"([A-Z]{3})->USD ([0-9.]+)", str(ff.provenance.get("fx") or ""))
    if m:
        return m.group(1), float(m.group(2)), True
    ccy = str(ff.currency or "USD").upper()
    return ccy, (1.0 if ccy == "USD" else None), False


def rate_to_usd(ff, currency):
    """The local -> USD rate this refresh converted `currency` figures at: the filer's
    (normalize, "fx") or a fallback source's ("fx_fallback": TSM's FMP figures in TWD
    while its 20-F reads USD at SEC). 1.0 for USD, None when no figure was converted from it."""
    import re
    ccy = str(currency or "USD").upper()
    if ccy == "USD":
        return 1.0
    for key in ("fx", "fx_fallback"):
        m = re.match(r"([A-Z]{3})->USD ([0-9.]+)", str(ff.provenance.get(key) or ""))
        if m and m.group(1) == ccy and float(m.group(2)) > 0:
            return float(m.group(2))
    return None


def revenue_in(ff, currency):
    """The last fiscal year's revenue in `currency`: ff's (USD) figure at the rate that
    currency was converted at, else the reporting-currency figure as before."""
    k = rate_to_usd(ff, currency)
    rev = (ff.revenue_annuals or [None])[0]
    if k and rev:
        return rev / k
    return reporting_revenue(ff)


def reporting_revenue(ff):
    """The last 10-K revenue in the reporting currency (E158), or None."""
    rev = (ff.revenue_annuals or [None])[0]
    _, fx, converted = reporting_fx(ff)
    if not rev:
        return None
    return rev / fx if converted else rev


def _resolve_consensus(ff, t, fmp_key, estimates):
    """resolve([FMP, import file]) for `t`, recorded in ff.consensus_sources. FMP is
    never checked against the filer here (its path code is unchanged); the file is.
    When FMP answers in a non-USD currency the file goes first: FMP restates its forecasts
    at a new exchange rate but not the reported year they grow from (TSM 2026-12-27: every
    forecast x1.0377 overnight, FY2025 unchanged, year 1 +43.6% -> +49.1%)."""
    from sources import consensus_import as ci
    from sources.consensus_source import DISAGREE_PCT, Fixed, resolve, tag
    from sources.consensus_source import to_price_currency
    imp = _import_source()
    srcs = [Fixed("fmp", _fmp_consensus(ff, t, fmp_key, estimates))] + ([imp] if imp else [])
    fmp_local = fmp_currency(ff) != "USD"
    if fmp_local:
        srcs.reverse()
    ccy, fx, _ = reporting_fx(ff)
    # E158: the record must be in the filer's REPORTING currency, and is checked in it:
    # the filed revenue and the price put back on that currency at the facts' own rate
    anchor = reporting_revenue(ff)
    price = ff.price / fx if (ff.price and fx) else None

    def check(r):
        if r.source == "fmp":
            return None
        k = rate_to_usd(ff, r.currency)
        if k is None or r.currency == ccy:
            return ci.check_against_filings(r, ff.last_annual_end, anchor, price, ccy)
        # a record in a currency this refresh converted from (a fallback's): checked in it
        return ci.check_against_filings(r, ff.last_annual_end, revenue_in(ff, r.currency),
                                        ff.price / k if ff.price else None, r.currency)
    res = resolve(srcs, t, ff.last_annual_end, check=check)
    rec = res.record
    if rec and rec.currency != "USD":
        had = any(y.eps for y in rec.years) or rec.price_target is not None
        fx = rate_to_usd(ff, rec.currency) or fx
        res.record = to_price_currency(rec, fx)
        if had and fx:
            ff.flags.append(f"consensus {rec.source} ({rec.currency}): EPS and price target converted "
                            f"to USD at {fx:g}, the rate the filer's figures were converted at")
        elif had:
            ff.flags.append(f"consensus {rec.source} ({rec.currency}): EPS and price target not used "
                            f"(no {rec.currency}->USD rate); revenue path only")
    fmp_path = ff.provenance.get("rev_growth_path") == "fmp/estimates"
    if fmp_local and res.record and res.record.source == "fmp":
        why = next((r.reason for r in res.refusals if r.source.startswith("import")), "ไม่มีไฟล์")
        ff.flags.append(f"ประมาณการรายได้จาก FMP แปลงเป็น {res.record.currency} ด้วยอัตราที่เปลี่ยนได้ "
                        f"การเติบโตปีแรกจึงอาจคลาดเคลื่อน — ใช้ไฟล์ Bigdata.com ไม่ได้: {why}")
    for r in res.refusals:
        if not r.source.startswith("import") or r.reason == "not in the import file" or fmp_path:
            continue
        if imp is not None and imp.file_error:          # the whole file: say why, in Thai (E145)
            ff.flags.append(f"ไม่ได้ใช้ consensus import: {r.reason}")
        else:
            ff.flags.append(f"consensus import not used: {r.reason}")
    if res.record and res.record.source.startswith("import:"):
        age = lastgood.age_days(res.record.as_of, _app_today())
        if age is not None and age > ci.FRESH_DAYS:
            ff.flags.append(f"consensus จาก Bigdata.com อายุ {age} วัน (อ่าน {res.record.as_of}) "
                            f"ใช้ได้ไม่เกิน {ci.MAX_AGE_DAYS} วัน — ไฟล์ไม่ได้อัปเดตตามรอบสัปดาห์")
    if res.record and res.record.source.startswith("import:") and getattr(imp, "local_note", None):
        ff.flags.append(imp.local_note)          # filled from an older local copy (E153)
    if res.disagreements:
        d = res.disagreements
        more = f" และอีก {len(d) - 2} จุด" if len(d) > 2 else ""
        ff.flags.append(f"consensus ต่างกันเกิน {DISAGREE_PCT:.0%} ใน {len(d)} จุด: "
                        f"{'; '.join(x['text'] for x in d[:2])}{more} — ใช้ค่า {'FMP ตามเดิม' if res.record.source == 'fmp' else 'Bigdata.com'} "
                        f"ไม่ได้แทนที่")
    rec = res.record
    ff.consensus_sources = {
        "chosen": rec.source if rec else None,
        "as_of": rec.as_of if rec else None,
        "label": (ci.label(rec) if rec and rec.source.startswith("import:")
                  else f"FMP ({rec.as_of})" if rec else None),
        "years": [{"fy_end": y.fy_end, "source": tag(rec),
                   **{f: getattr(y, f).mean if getattr(y, f) else None
                      for f in ("revenue", "ebit", "eps")}}
                  for y in (rec.years if rec else ())],
        # revenue / EBIT are in `currency`, EPS in `per_share_currency` (E158)
        "currency": rec.currency if rec else None,
        "per_share_currency": (rec.per_share_currency or rec.currency) if rec else None,
        "cross_check": next((tag(o) for o in res.others), None),
        "disagreements": res.disagreements,
        "refusals": [{"source": r.source, "reason": r.reason} for r in res.refusals],
    }
    return res


def _import_path(ff, record):
    """Consensus revenue path from the import file when FMP gave none. It outranks
    Yahoo's path, and says so when it replaces one."""
    from sources import consensus_import as ci
    from sources.consensus_source import revenue_path, tag
    # the record's revenue is in the reporting currency; so is this anchor (E158)
    path = revenue_path(record, ff.last_annual_end, revenue_in(ff, record.currency))
    if not path:
        return
    tg = tag(record)
    old, old_src = ff.rev_growth_path, ff.provenance.get("rev_growth_path")
    if old:
        ff.flags.append(f"consensus import replaced the {old_src} revenue path: year 1 "
                        f"{old[0][0]:+.1%} -> {path[0][0]:+.1%}")
    ff.flags.append(ci.label(record))
    ff.set("rev_growth_path", path, tg)
    ff.set("fwd_growth_y1", path[0][0], tg)
    ff.set("n_analysts", path[0][1], tg)
    if len(path) > 1:
        ff.set("fwd_growth_near", path[1][0], tg)
        ff.set("n_analysts_y2", path[1][1], tg)


def _finish_consensus_sources(ff):
    """Per-field provenance once the path and the forward-EPS blend are settled: the
    revenue path and forward EPS name what the engine actually used; EBIT names the
    chosen record (the engine does not read consensus EBIT)."""
    cs = ff.consensus_sources or {}
    ebit = next((y["source"] for y in cs.get("years") or [] if y.get("ebit") is not None), None)
    cs["fields"] = {"revenue": ff.provenance.get("rev_growth_path"),
                    "eps": ff.provenance.get("forward_eps"), "ebit": ebit}
    ff.consensus_sources = cs


# tools/consensus_check 2026-10-25: AV's growth matched Yahoo's to the 4th decimal on
# NVDA, ABBV, GOOGL and UNH (FMP differed), so AV is one consensus feed with Yahoo
AV_SAME_FEED = ("ไม่มีแหล่งอิสระยืนยัน (Alpha Vantage ใช้ consensus ชุดเดียวกับ Yahoo)")


def _av_estimates(t):
    """Alpha Vantage EARNINGS_ESTIMATES through its 7-day cache: (raw, calls)."""
    try:
        return alphavantage.cached("estimates", t, config.ALPHAVANTAGE_API_KEY,
                                   alphavantage.fetch_estimates, config.CACHE_DIR)
    except Exception as e:
        log.warning("%s AlphaVantage estimates failed: %s", t, e)
        return {}, 0


def _alphavantage_path(ff, t):
    """Third consensus source, called only after FMP and Yahoo both came back empty,
    so the free 25-a-day quota goes to the names that need it. The actual-year anchor
    is a USD filer's own filed revenue, the rule FMP's path follows."""
    if not config.ALPHAVANTAGE_API_KEY or ff.provenance.get("fx"):
        return
    raw, _ = _av_estimates(t)
    anchor = (ff.revenue_annuals or [None])[0]
    path = alphavantage.parse_estimate_path(raw, ff.last_annual_end, latest_revenue=anchor)
    if not path:
        return
    ff.set("rev_growth_path", path, "alphavantage/estimates")
    ff.set("fwd_growth_y1", path[0][0], "alphavantage/estimates")
    ff.set("n_analysts", path[0][1], "alphavantage/estimates")
    if len(path) > 1:
        ff.set("fwd_growth_near", path[1][0], "alphavantage/estimates")
        ff.set("n_analysts_y2", path[1][1], "alphavantage/estimates")
    ff.flags.append("consensus revenue path from Alpha Vantage (FMP and Yahoo returned none) — "
                    + AV_SAME_FEED)


def _last_good_path(ff, prev):
    """Every consensus source failed: the previous refresh's live path, if it is no
    older than lastgood.MAX_AGE_DAYS and still anchored on the same fiscal year."""
    today = lastgood.date_of(store_mod.today())
    got = lastgood.consensus_path(prev, ff, today)
    if not got:
        return
    rows, fields, src, as_of = got
    tag = f"last-good {src} ({as_of})"
    ff.set("rev_growth_path", rows, tag)
    for k, v in fields.items():
        ff.set(k, v, tag)
    ff.consensus_as_of = as_of
    ff.flags.append(f"consensus sources all failed - using the last live revenue path "
                    f"from {src} read {as_of} ({lastgood.age_days(as_of, today)} days old, "
                    f"kept up to {lastgood.MAX_AGE_DAYS})")


def _yahoo_growth_fallback(ff):
    """FMP's free tier refuses analyst-estimates for some symbols (LLY, MELI, AVGO came
    back with a profile and no estimates on 2026-10-18), leaving 13 of 21 names on
    historical growth. When FMP gave no path, Yahoo's does the same job for the fields
    the earnings paths read."""
    if ff.provenance.get("rev_growth_path") != "yahoo" or ff.fwd_growth_y1 is not None:
        return
    path = ff.rev_growth_path
    ff.set("fwd_growth_y1", path[0][0], "yahoo/estimates")
    ff.set("n_analysts", path[0][1], "yahoo/estimates")
    if len(path) > 1:
        ff.set("fwd_growth_near", path[1][0], "yahoo/estimates")
        ff.set("n_analysts_y2", path[1][1], "yahoo/estimates")


def _surprise_backfill(ff, t, fmp_key):
    """When the primary surprise paths came up empty, pair FMP QUARTERLY estimates
    with free SEC actuals so the EPS / Rev circles fill on the first refresh."""
    need_eps = not ff.earnings_surprises
    need_rev = not ff.rev_surprises_fmp
    if not (fmp_key and (need_eps or need_rev)):
        return 0
    calls = 0
    try:
        est_q = fmp.parse_estimates_quarterly(fmp.fetch_estimates_quarter(t, fmp_key))
        calls = 1
        if est_q:
            if need_eps:
                bf = surprise_backfill.build_eps(ff.eps_quarters, est_q)
                if bf:
                    ff.eps_surprises_backfill = bf
                    if not ff.earnings_surprises:
                        ff.earnings_surprises = bf
                        ff.provenance["earnings_surprises"] = "fmp-est x sec-actual"
                        ff.flags.append("EPS beat/miss reconstructed (FMP est × SEC actual)")
            if need_rev:
                rbf = surprise_backfill.build_rev(ff.revenue_quarters, est_q)
                if rbf:
                    ff.rev_surprises_fmp = rbf
                    ff.provenance["rev_surprises_fmp"] = "fmp-est x sec-actual"
    except Exception as e:
        log.warning("%s surprise backfill failed: %s", t, e)
    return calls


def _app_today():
    """The app's clock (store.today), so NTM weights move with the date the rest of the
    refresh uses -- and a test that pins that clock pins these too."""
    import datetime as _dt
    return _dt.date.fromisoformat(store_mod.today())


def _blend_forward_eps(ff, t, fmp_estimates, prev=None):
    """Median of the free forward-EPS candidates, with the min-max dispersion kept for
    display. validate() still applies the revenue-ceiling backstop afterwards. Alpha
    Vantage is the backup when no other source answers; the last live consensus (30
    days, flagged) when none does."""
    candidates = {}
    if ff.forward_eps and ff.forward_eps > 0:
        candidates["yahoo"] = ff.forward_eps          # Yahoo value set by normalize
    if fmp_estimates:
        fe = fmp.parse_ntm_eps(fmp_estimates, _app_today())   # NTM, the basis the others are put on
        if fe:
            candidates["fmp"] = fe
    cs = ff.consensus_sources or {}
    if "fmp" not in candidates and str(cs.get("chosen") or "").startswith("import:"):
        # the import file stands in for FMP, never beside it
        from pipeline.consensus import ntm_eps
        ie = ntm_eps([(y["fy_end"], y["eps"]) for y in cs.get("years") or []
                      if y.get("eps") is not None], _app_today())
        if ie:
            candidates["import"] = ie
    if config.FINNHUB_API_KEY:
        try:
            fh_fwd = finnhub.parse_eps_estimate(finnhub.fetch_eps_estimate(t, config.FINNHUB_API_KEY))
            if fh_fwd:
                candidates["finnhub"] = fh_fwd
        except Exception as e:
            log.warning("%s Finnhub eps-estimate failed: %s", t, e)
    if not candidates and config.ALPHAVANTAGE_API_KEY and ff.provenance.get("fx"):
        # AV's estimates carry no currency and come in the reporting one: ASML read
        # 53.23 (EUR) beside Yahoo's 59.80 (USD) on 2026-10-25, an 11% cut whose
        # 29.5x P/E the unit band lets through. The revenue path skips these too.
        ff.flags.append("forward EPS: Alpha Vantage not used for a non-USD filer "
                        "(its estimates are in the reporting currency, unlabelled)")
    elif not candidates and config.ALPHAVANTAGE_API_KEY:
        raw, _ = _av_estimates(t)
        av = alphavantage.parse_ntm_eps(raw, ff.last_annual_end, today=_app_today())
        if av:
            candidates["alphavantage"] = av
    reused = None
    if not candidates:
        reused = lastgood.forward_eps(prev, lastgood.date_of(store_mod.today()))
        if reused:
            candidates["last-good"] = reused[0]
    # the PRICE lets a candidate quoted in another currency be rejected as a unit
    # mismatch instead of being averaged in and blamed on analyst disagreement. The
    # band only judges 2+ candidates, so a lone backup is tested on its own.
    blend = consensus.blend_forward_eps(candidates, price=ff.price)
    if blend and blend["n"] == 1 and ff.price and set(blend["sources"]) & {"alphavantage", "last-good"}:
        pe = ff.price / blend["value"]
        if not (consensus.PE_MIN <= pe <= consensus.PE_MAX):
            ff.flags.append(f"forward EPS backup {blend['value']} dropped: a {pe:,.1f}x "
                            f"forward P/E reads as a different currency/unit")
            return
    if not blend:
        return
    if reused:
        eps, src, as_of = reused
        ff.set("forward_eps", eps, f"last-good {src} ({as_of})")
        ff.forward_eps_as_of = as_of
        ff.flags.append(f"forward EPS sources all failed - using the last live consensus "
                        f"{eps} from {src} read {as_of} "
                        f"({lastgood.age_days(as_of, lastgood.date_of(store_mod.today()))} days old)")
        return
    for src, why in (blend.get("rejected") or {}).items():
        ff.flags.append(f"forward EPS from {src} dropped before the blend: {why}")
    if "alphavantage" in blend["sources"]:
        ff.flags.append(f"forward EPS from Alpha Vantage only — {AV_SAME_FEED}")
    ff.set("forward_eps", blend["value"], "consensus-blend(" + "+".join(blend["sources"]) + ")")
    ff.forward_eps_as_of = _read_on(ff, set(blend["sources"]) == {"yahoo"})
    ff.forward_eps_sources = blend["sources"]
    ff.forward_eps_low = blend["low"]
    ff.forward_eps_high = blend["high"]
    ff.forward_eps_spread_pct = blend["spread_pct"]
    ff.forward_eps_n = blend["n"]


def _own_pe_percentile(ff, t):
    """Own 5y P/E percentile (re-rating signal). USD filers only, so price and EPS
    share a currency."""
    if not (ff.currency == "USD" and ff.price and ff.eps_annuals_dated):
        return
    try:
        from domain.engine.deep_v82 import core_net_income
        core, _ = core_net_income(ff)       # a one-off gain is not a cheaper multiple
        cur_eps = (core / ff.shares_diluted) if (core and ff.shares_diluted) else ff.eps_gaap
        ch = yahoo.fetch_chart(t, rng="5y", interval="1mo")
        pct = yahoo.pe_percentile_5y(ff.eps_annuals_dated, ch["closes"], ch["dates"], ff.price, cur_eps)
        if pct is not None:
            ff.set("own_pe_pctile", round(pct, 3), "yahoo5y+sec")
    except Exception as e:
        log.warning("%s own-PE percentile failed: %s", t, e)


def _auto_revenue_mix(ff, t, cik):
    """The latest 10-K's geographic revenue split, for US-GAAP filers without a mix on
    file. None for 20-F filers, on any failure, or when the 10-K has no usable table."""
    if not cik or ff.accounting_standard != "us-gaap":
        return None
    from sources import revenue_geo
    try:
        return revenue_geo.fetch_mix(cik, config.SEC_USER_AGENT, cache_dir=config.CACHE_DIR,
                                     throttle=lambda: sec_edgar._throttle(config.SEC_MIN_INTERVAL))
    except Exception as e:
        log.warning("%s 10-K revenue mix failed: %s", t, e)
        return revenue_geo.cached_mix(cik, config.CACHE_DIR)


MIN_PEERS = 3


def compute_peer_medians(fetched):
    """{ticker: median revenue-growth of its SECTOR cohort, excluding itself}, from
    the batch already fetched. Needs >=2 names in the sector; otherwise the ticker
    is omitted (the engine then skips the peer adjustment)."""
    by_sector = {}
    growth = {}
    for t, (ff, _v) in fetched.items():
        ann = ff.revenue_annuals or []
        g = (ann[0] / ann[1] - 1) if (len(ann) > 1 and ann[1]) else None
        sec = ff.sector or "Unknown"
        if g is not None:
            growth[t] = g
            by_sector.setdefault(sec, []).append(t)
    out = {}
    for t, (ff, _v) in fetched.items():
        sec = ff.sector or "Unknown"
        peers = [growth[p] for p in by_sector.get(sec, []) if p != t and p in growth]
        # one or two names from the user's own list are an anecdote, not a sector
        if len(peers) >= MIN_PEERS:
            peers.sort()
            n = len(peers)
            out[t] = peers[n // 2] if n % 2 else (peers[n // 2 - 1] + peers[n // 2]) / 2
    return out


def fetch_fundamentals(tickers, fmp_key="", quota_used=0, quota_cap=250, prev_facts=None,
                       prev_results=None, refreshed_at=None, overrides=None):
    """NETWORK PHASE, run OUTSIDE store.LOCK. Tickers are analysed in parallel:
    analyze() is network+pure, the SEC throttle is global, and the FMP quota is
    partitioned up front. Returns (fetched {ticker: (FinancialFacts, Valuation)},
    errors, fmp_calls, rf_pct, rf_live). `prev_facts` {ticker: facts dict} is the
    store's last refresh, read-only, for the 30-day last-good consensus; `prev_results`
    the same for the weekly peer fit; `overrides` {ticker: {field: entry}} the store's
    per-ticker overrides (review C17), applied to each ticker's facts."""
    rf, rf_live = yahoo.fetch_treasury_10y()
    refresh_implied_erp()
    roc = fetch_roc_table()
    fetched, calls = {}, 0
    cost = batch.guaranteed_cost(fmp_key)
    tickers = batch.refresh_order(tickers, prev_facts or {}, refreshed_at or {})
    todo, errors = batch.partition_by_quota(tickers, cost, quota_used, quota_cap)
    # whatever the guaranteed spend does not claim, the optional fallback may draw on
    spare = batch.Budget(max(0, batch.usable_quota(quota_used, quota_cap) - len(todo) * cost)) if fmp_key else None
    prev_facts, overrides = prev_facts or {}, overrides or {}
    futs = batch.run_parallel(
        lambda t: analyze(t, rf, fmp_key, rf_live, roc, spare,
                          **({"prev": prev_facts[t]} if prev_facts.get(t) else {}),
                          **({"overrides": overrides[t]} if overrides.get(t) else {})), todo)
    for t in todo:
        try:
            ff, val, c = futs[t].result()
            calls += c
            fetched[t] = (ff, val)
        except Exception as e:
            log.warning("%s fundamentals failed: %s", t, e)
            errors.append(f"{t}: {str(e)[:60]}")
    if fmp.LEDGER.exhausted():
        # live 2026-10-25: past the limit FMP answers 429 and every FMP field went
        # quietly to its Yahoo or last-good fallback
        for ff, _v in fetched.values():
            ff.flags.append("FMP เกินโควตาวันนี้ระหว่างรอบนี้ — ช่องที่มาจาก FMP ใช้ Yahoo/ข้อมูลรอบก่อน "
                            "(ดูแหล่งในวงเล็บของแต่ละช่อง) " + batch.RETRY_MARK)
    # peer-median injection re-scores the affected names; the engine is pure
    for t, med in compute_peer_medians(fetched).items():
        ff, _val = fetched[t]
        ff.set("peer_median_growth", round(med, 4), "sector-cohort")
        fetched[t] = (ff, get_engine().evaluate(ff, rf=rf))
        moat_edge.attach(*fetched[t], rf)
    calls += _attach_relative(fetched, fmp_key, spare, prev_results or {})
    fv_split.attach(fetched, prev_facts, prev_results, rf)
    return fetched, errors, calls, round(rf * 100, 2), rf_live


def _attach_relative(fetched, fmp_key, budget, prev_results, today=None):
    """Peer relative valuation on each fetched ticker (cross-check only). One failure
    never fails the refresh: the ticker gets no block and a log line."""
    today = today or lastgood.date_of(pricing.ny_today())
    memo, calls = peers.PointMemo(), 0
    universe = peers.Universe.lazy(today)
    futs = batch.run_parallel(lambda t: peers.relative_value(
        fetched[t][0], fmp_key, today, (prev_results.get(t) or {}).get("relative"), budget, memo,
        universe), list(fetched))
    for t, fut in futs.items():
        try:
            block, c = fut.result()
        except Exception as e:
            log.warning("%s relative valuation failed: %s", t, e)
            panel_failed(fetched[t][1], e)
            continue
        calls += c
        fetched[t][1].relative = block
        fv_outlier.mark(fetched[t][1])
        attach_panel(fetched[t][0], fetched[t][1], block, universe, today)
    return calls


def panel_failed(val, e):
    """Both display blocks say the build failed, so the row is told apart from one
    stored before the panel existed ({}). Never touches the relative block or a score."""
    val.peer_panel = {"flags": [f"peer panel failed: {type(e).__name__}"]}
    val.moat_trend = {"flags": [f"peer panel failed: {type(e).__name__}"]}


def attach_panel(ff, val, block, universe, today):
    """val.peer_panel / val.moat_trend (display only). A failure leaves both holding
    only a flag, with a log line; it never touches the relative block or a score."""
    try:
        val.peer_panel, val.moat_trend = peers.panel_and_moat(ff, val, block, universe, today)
    except Exception as e:
        log.warning("%s peer panel failed: %s", ff.ticker, e)
        panel_failed(val, e)
        return
    _tam_check(ff, val, universe)


def _tam_check(ff, val, universe):
    """D37: the DCF's last-year revenue against the industry's market (display only). Only a
    story that warns on calendar years costs the requests for its rivals' last twelve months."""
    from domain import tam_check
    try:
        share = (val.peer_panel or {}).get("industry_share")
        args = (val.dcf, share, ff.revenue_annuals_dated, ((val.dcf or {}).get("inputs") or {}).get("g_stable"),
                getattr(ff, "damodaran_industry", None))
        res = tam_check.check(*args)
        if res and res["warn"]:
            rivals = universe.rivals_ttm(tam_check.big_rivals(share, int(resolve_cik(ff.ticker)[0] or 0)))
            if rivals:
                res = tam_check.check(*args, revenue_ttm=ff.revenue, rivals_ttm=rivals)
    except Exception as e:
        log.warning("%s TAM check failed: %s", ff.ticker, e)
        return
    if res:
        val.key_metrics = dict(val.key_metrics or {}, tam_check=res)
        if res["warn"]:
            val.flags = list(val.flags or []) + [res["text"]]


def _track_fv(s, t, ff, result, today):
    """Append this refresh's fair value to s["fv_history"][t]. A failure logs and never
    blocks the commit (a display record, not an input)."""
    from domain import fv_track
    import config
    try:
        e = fv_track.entry(result, ff.price, today, build=getattr(config, "BUILD", None),
                           shares=ff.shares_diluted, revenue=ff.revenue)
        hist = s.setdefault("fv_history", {})
        hist[t] = fv_track.record(hist.get(t), e)
        cc = fv_track.class_change(hist[t], today)
        if cc:                                   # D39: say it on the card, don't smooth it
            result["key_metrics"] = dict(result.get("key_metrics") or {}, class_change=cc)
            result["flags"] = list(result.get("flags") or []) + [
                f"กลุ่มโมเดลเปลี่ยน {cc['from']} → {cc['to']} ตั้งแต่ {cc['since']}: "
                f"FV คำนวณด้วยโมเดลใหม่ ตัวเลขจึงไม่ต่อเนื่องกับก่อนหน้า"]
    except Exception as e:                       # never fail a refresh on the record
        log.warning("%s fv history failed: %s", t, e)


def commit_fundamentals(s, fetched, skipped=None, now=None):
    """STORE PHASE, fast merge of fetched results. Caller must hold store.LOCK.
    `skipped` {ticker: reason} this run did not reach: their card keeps the
    last run's figures and says so, instead of showing them as today's."""
    today = store_mod.today()
    now = now or store_mod.now_iso()
    at, skip = s.setdefault("refreshed_at", {}), s.setdefault("skipped", {})
    for t, (ff, val) in fetched.items():
        s["facts"][t] = ff.to_dict()
        s["results"][t] = val.to_dict()
        s["updated"][t] = today
        at[t] = now
        skip.pop(t, None)
        # build-forward revenue beat/miss history (persisted, holdings only)
        rev_track.update(s, t, ff.rev_estimate_curq, ff.revenue_quarters, today)
        # D16: the FV, its inputs and the price, one entry per day (Performance tab)
        _track_fv(s, t, ff, s["results"][t], today)
    for t, why in (skipped or {}).items():
        if t in s["facts"]:
            skip[t] = {"at": now, "reason": why}
    store_mod.keep_implied_erp(s)
    store_mod.sync_fmp_usage(s)
    return s
