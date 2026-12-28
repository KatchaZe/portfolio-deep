"""
quarterly — a TTM base for a foreign filer whose SEC base is a year-old 20-F.

ASML, TSM and NVO report quarters on 6-K, which carries no XBRL, so SEC companyfacts
stops at the last 20-F and the DCF runs on a base 7-10 months behind the price (audit
2026-10-21: ASML FV $1,196 vs $1,536 on the reported quarters, TSM $322 vs $477).
User decision 2026-10-24: rebuild the DCF base from quarterly statements.

Source: Alpha Vantage INCOME_STATEMENT / BALANCE_SHEET / CASH_FLOW (quarterly),
checked by Yahoo fundamentals-timeseries. Nothing is trusted on its own word:

  1. CALIBRATION. The four AV quarters ending at the filed fiscal year must reproduce
     the filed figures (revenue <= 1%, every other field <= 5%). A field that does not
     reproduce is not moved; it is cleared (an old FY flow beside a new TTM is the
     clock mismatch). Balance-sheet definitions differ by filer (ASML's
     shortLongTermDebtTotal leaves out the current portion, TSM's includes leases), so
     each candidate definition is tried and the one that reproduces the filing is used.
  2. CURRENCY. Every quarter used is in the filer's reporting currency. A quarter
     with no currency (TSM Q3 2026, live) is accepted only when the other three agree
     and its revenue is within 0.5-2x the quarter before; the card says so.
  3. SECOND SOURCE. Every quarter Yahoo also has must agree within 2% on revenue and
     operating income, else the whole base is refused. A quarter only AV has is named.
  4. ONE-OFFS. A quarter whose operating margin exceeds 1.5x the median of the four is
     named (NVO Q1 2026: a provision reversal doubled EBIT); the add-back rules only
     cover charges, so a gain is shown, not removed.

The scalars then go through dataquality.apply_stale_fallback (the one registered FX
conversion site) with the fiscal-year series KEPT: TTM scalars beside FY series is the
shape every US 10-Q filer already has, and the engine reads both on their own clocks.
Pure except `run`, which fetches.
"""
import datetime as dt
import logging

from domain.facts import FinancialFacts
from pipeline import batch, dataquality

log = logging.getLogger("portfolio.quarterly")

GAP_DAYS = (80, 100)             # consecutive fiscal quarters
FY_MATCH_DAYS = 10               # the AV window must end on the filed fiscal year end
REVENUE_TOL, FIELD_TOL, YAHOO_TOL = 0.01, 0.05, 0.02
SPIKE = 1.5
# Round 9 (plan step 3): a quarter of interest expense or D&A that is negative, or above
# LINE_SPIKE x the median of the other three, is a booking artefact, not a run rate (NVO:
# D&A Q2 2026 DKK 10.3B against ~3.6B around it, interest Q4 2025 -8.37, D&A Q4 2024 -5.36).
# The TTM of that line is not used; the filed fiscal-year figure stands in, with a note.
LINE_SPIKE = 2.0
CHECKED_LINES = ("interestExpense", "depreciationDepletionAndAmortization")

INCOME = {"revenue": "totalRevenue", "operating_income": "operatingIncome",
          "net_income": "netIncome", "income_before_tax": "incomeBeforeTax",
          "tax_expense": "incomeTaxExpense", "interest_expense": "interestExpense",
          "rnd_expense": "researchAndDevelopment"}
CASH = {"cfo": "operatingCashflow", "capex": "capitalExpenditures",
        "dep_amort": "depreciationDepletionAndAmortization"}


def _date(s):
    return dt.date.fromisoformat(str(s)[:10])


def window(quarters, end=None):
    """The four consecutive quarter ends (newest first) ending at `end` (or the newest),
    else None."""
    ends = sorted(quarters, reverse=True)
    if end is not None:
        ends = [e for e in ends if abs((_date(e) - _date(end)).days) <= FY_MATCH_DAYS] + \
               [e for e in ends if _date(e) < _date(end) - dt.timedelta(days=FY_MATCH_DAYS)]
    if len(ends) < 4:
        return None
    w = ends[:4]
    for a, b in zip(w, w[1:]):
        if not GAP_DAYS[0] <= (_date(a) - _date(b)).days <= GAP_DAYS[1]:
            return None
    return w


def _sum(quarters, w, key):
    vals = [quarters[e].get(key) for e in w]
    return None if any(v is None for v in vals) else sum(vals)


def _close(a, b, tol):
    if a is None or b is None:
        return False
    if b == 0:
        return a == 0
    return abs(a / b - 1) <= tol


def currency_check(inc, w, ccy, label="Alpha Vantage"):
    """(ok, note). Every quarter in `w` reports `ccy`; one blank currency is tolerated
    when the rest agree and its revenue sits within 0.5-2x the previous quarter's."""
    blanks = [e for e in w if not inc[e].get("currency")]
    wrong = [e for e in w if inc[e].get("currency") and inc[e]["currency"] != ccy]
    if wrong:
        return False, f"quarter {wrong[0]} reports {inc[wrong[0]]['currency']}, not {ccy}"
    if len(blanks) > 1:
        return False, f"{len(blanks)} quarters carry no currency"
    if blanks:
        e = blanks[0]
        prev = sorted(q for q in inc if q < e)
        r0, r1 = inc[e].get("totalRevenue"), inc[prev[-1]].get("totalRevenue") if prev else None
        if not (r0 and r1 and 0.5 <= r0 / r1 <= 2):
            return False, f"quarter {e} carries no currency and its revenue is out of line"
        return True, f"{label} gives no currency for {e}; read as {ccy} like the other quarters"
    return True, None


def yahoo_check(inc, w, yq, label="Alpha Vantage"):
    """(ok, note) against Yahoo's quarters: each shared quarter within YAHOO_TOL."""
    shared = [e for e in w if e in (yq or {})]
    for e in shared:
        for mine, theirs in (("totalRevenue", "revenue"), ("operatingIncome", "operating_income")):
            a, b = inc[e].get(mine), yq[e].get(theirs)
            if a is not None and b is not None and not _close(a, b, YAHOO_TOL):
                return False, f"{e} {theirs}: {label} {a:,.0f} vs Yahoo {b:,.0f}"
    only = [e for e in w if e not in (yq or {})]
    if not shared:
        return True, f"no Yahoo quarter to cross-check ({label} only)"
    return True, (f"{', '.join(only)} from {label} only (Yahoo not yet updated)" if only else None)


def spikes(inc, w):
    m = {e: inc[e]["operatingIncome"] / inc[e]["totalRevenue"] for e in w
         if inc[e].get("operatingIncome") is not None and inc[e].get("totalRevenue")}
    if len(m) < 4:
        return []
    med = sorted(m.values())[1:3]
    med = sum(med) / 2
    return [e for e, v in m.items() if med > 0 and v > SPIKE * med]


def odd_quarter(quarters, w, key):
    """(quarter, reason) of the first quarter in `w` whose `key` is negative or above
    LINE_SPIKE x the median of the others, else None."""
    vals = {e: (quarters.get(e) or {}).get(key) for e in w}
    for e, v in vals.items():
        if v is None:
            continue
        if v < 0:
            return e, f"{e} is negative ({v:,.0f})"
        others = sorted(x for q, x in vals.items() if q != e and x is not None and x >= 0)
        if len(others) >= 2:
            med = others[len(others) // 2] if len(others) % 2 else sum(others[len(others) // 2 - 1:len(others) // 2 + 1]) / 2
            if med > 0 and v > LINE_SPIKE * med:
                return e, f"{e} is {v / med:.1f}x the other quarters' ({v:,.0f} vs {med:,.0f})"
    return None


def _remove_one_off(alt, inc, w, e, ccy, moved):
    """2026-12-17 (user decision): a quarter whose operating margin is over SPIKE x the
    others' carries a one-time item (NVO Q1 2026: a DKK 26.8B 340B rebate-provision
    reversal, non-cash, in both sales and operating profit). Damodaran values the
    recurring base, so the excess over the other quarters' median margin is taken out of
    revenue, operating income and pre-tax income (net income after that quarter's tax).
    Measured on NVO: 26.2B removed vs 26.8B disclosed; adjusted sales 70.6B vs 70.1B.
    If the item sat below revenue (an asset sale), revenue is cut too far: the note
    names the amount so a reader can see it."""
    def margin(q):
        r, o = inc[q].get("totalRevenue"), inc[q].get("operatingIncome")
        return o / r if r and o is not None else None
    others = sorted(m for m in (margin(q) for q in w if q != e) if m is not None)
    rev, oi = inc[e].get("totalRevenue"), inc[e].get("operatingIncome")
    if len(others) < 2 or not rev or oi is None:
        return f"operating margin in {e} is over {SPIKE}x the other quarters' (not removed: too few quarters)"
    med = others[len(others) // 2] if len(others) % 2 else sum(others[len(others) // 2 - 1:len(others) // 2 + 1]) / 2
    excess = oi - rev * med
    if excess <= 0:
        return f"operating margin in {e} is over {SPIKE}x the other quarters' (no excess to remove)"
    ibt, tax = inc[e].get("incomeBeforeTax"), inc[e].get("incomeTaxExpense")
    rate = min(max(tax / ibt, 0.0), 0.5) if ibt and tax is not None and ibt > 0 else 0.0
    for name, cut in (("revenue", excess), ("operating_income", excess),
                      ("income_before_tax", excess), ("net_income", excess * (1 - rate))):
        if name in moved and getattr(alt, name, None) is not None:
            alt.set(name, getattr(alt, name) - cut, alt.provenance.get(name, "") + f" less one-off {e}")
    return (f"หักรายการพิเศษไตรมาส {e} ออก {excess / 1e9:,.1f} พันล้าน {ccy} จากรายได้และกำไรจากการดำเนินงาน "
            f"(operating margin ไตรมาสนั้น {margin(e):.0%} เทียบไตรมาสอื่น {med:.0%}; ถ้ารายการนี้ไม่ได้อยู่ในรายได้ "
            f"รายได้จะถูกหักเกิน)")


# balance-sheet definitions tried in turn against the filed fiscal-year figure
def _bs(q, *keys):
    vals = [q.get(k) for k in keys]
    return None if vals[0] is None else sum(v or 0 for v in vals)


CASH_DEFS = (("cash + short-term investments", ("cashAndCashEquivalentsAtCarryingValue", "shortTermInvestments")),
             ("cash", ("cashAndCashEquivalentsAtCarryingValue",)))
DEBT_DEFS = (("total debt", ("shortLongTermDebtTotal",)),
             ("long-term + current portion", ("longTermDebt", "currentLongTermDebt")),
             ("long-term + short-term", ("longTermDebt", "shortTermDebt")),
             ("total debt + leases", ("shortLongTermDebtTotal", "capitalLeaseObligations")),
             ("long-term + current portion + leases", ("longTermDebt", "currentLongTermDebt", "capitalLeaseObligations")))


def _calibrated(defs, at_fy, now, target, tol=FIELD_TOL):
    """(value now, definition) for the first definition that reproduces `target` at the
    fiscal year end, else (None, None)."""
    for name, keys in defs:
        if _close(_bs(at_fy, *keys), target, tol):
            return _bs(now, *keys), name
    return None, None


def build(ff, inc, bs, cf, yq, ccy, fx_rate, label="Alpha Vantage", src_id="alphavantage"):
    """(alt FinancialFacts in `ccy`, notes) or (None, reason).

    `ff` holds the filed fiscal year in USD at `fx_rate` (USD per unit of `ccy`);
    `inc`/`bs`/`cf` are parse_quarters() of the three AV statements; `yq` is Yahoo's."""
    if not (inc and fx_rate):
        return None, "no quarterly statements"
    fy = getattr(ff, "fiscal_year", None)
    w_now, w_fy = window(inc), window(inc, fy) if fy else None
    if not w_now:
        return None, f"{label} has no four consecutive quarters"
    if not w_fy or abs((_date(w_fy[0]) - _date(fy)).days) > FY_MATCH_DAYS:
        return None, f"{label} has no quarters ending at the filed year end {fy}"
    if _date(w_now[0]) <= _date(fy) + dt.timedelta(days=FY_MATCH_DAYS):
        return None, f"no quarter after {fy}"
    local = lambda v: None if v is None else v / fx_rate      # noqa: E731  (ff is USD)
    rev_fy = _sum(inc, w_fy, "totalRevenue")
    if not _close(rev_fy, local(ff.revenue), REVENUE_TOL):
        return None, (f"{label} FY revenue {rev_fy or 0:,.0f} does not reproduce the filed "
                      f"{local(ff.revenue) or 0:,.0f} {ccy}")
    checks = (currency_check(inc, w_now, ccy, label), yahoo_check(inc, w_now, yq, label))
    for chk in checks:
        if not chk[0]:
            return None, chk[1]
    notes = [n for _, n in checks if n]
    alt = FinancialFacts(ff.ticker)
    alt.currency, alt.fiscal_year = ccy, w_now[0]
    src = f"{src_id} quarterly TTM to {w_now[0]}"
    moved, skipped = [], []
    odd_lines = []

    def _odd(quarters, w, name, key, filed):
        """True when the line's TTM is not used (odd quarter); the filed year stands in."""
        hit = odd_quarter(quarters, w, key) if (key in CHECKED_LINES and w) else None
        if not hit:
            return False
        if filed is not None:
            alt.set(name, abs(filed), f"filed {fy} (quarterly {hit[0]} odd)")
        odd_lines.append(f"{name} {hit[1]}")
        return True

    for name, key in INCOME.items():
        filed, mine = local(getattr(ff, name, None)), _sum(inc, w_fy, key)
        if name == "interest_expense" and filed is not None and not any(q.get(key) for q in inc.values()):
            # the source has no such line (Webull): the filed year stands in, as for an odd quarter
            alt.set(name, abs(filed), f"filed {fy} ({label} has no interest line)")
            continue
        tol = REVENUE_TOL if name == "revenue" else FIELD_TOL
        if _odd(inc, w_now, name, key, filed):
            continue
        if filed is not None and _close(mine, filed, tol):
            alt.set(name, _sum(inc, w_now, key), src)
            moved.append(name)
        else:
            skipped.append(name)
    cfq = cf or {}
    cw_fy, cw_now = window(cfq, fy) if cfq else None, window(cfq) if cfq else None
    for name, key in CASH.items():
        filed = local(getattr(ff, name, None))
        if _odd(cfq, cw_now, name, key, filed):
            continue
        mine = _sum(cfq, cw_fy, key) if cw_fy else None
        if cw_now and cw_now[0] == w_now[0] and filed is not None and _close(abs(mine or 0) or None, abs(filed), FIELD_TOL):
            alt.set(name, abs(_sum(cfq, cw_now, key)), src)
            moved.append(name)
        else:
            skipped.append(name)
    b_fy, b_now = (bs or {}).get(w_fy[0]), (bs or {}).get(w_now[0]) or {}
    kept = []
    filed_debt = (getattr(ff, "total_debt", None) or 0) + (getattr(ff, "operating_leases", None) or 0)
    balance = (("cash", CASH_DEFS, getattr(ff, "cash", None)),
               ("total_debt", DEBT_DEFS, filed_debt or None),
               ("equity", (("equity", ("totalShareholderEquity",)),), getattr(ff, "equity", None)),
               ("total_assets", (("assets", ("totalAssets",)),), getattr(ff, "total_assets", None)))
    for name, defs, filed_usd in balance:
        v, how = _calibrated(defs, b_fy, b_now, local(filed_usd)) if b_fy else (None, None)
        if how and v is not None:
            alt.set(name, v, f"{src} ({how})")
            moved.append(name)
        elif filed_usd is not None:
            # A balance is a point in time, not a flow: the filed year-end figure is
            # the nearest true value when the quarter cannot be read on the same
            # definition (ASML's Q3 2026 balance sheet leaves its debt lines blank).
            alt.set(name, local(filed_usd), f"filed {fy} (quarterly not reproducible)")
            kept.append(name)
    if odd_lines:
        notes.append(f"as filed at {fy}, the quarterly TTM has an odd quarter: " + "; ".join(odd_lines))
    if kept:
        notes.append(f"balance as filed at {fy} (the quarter could not be read on the filed "
                     f"definition): {', '.join(kept)}")
    for name in ("revenue", "operating_income"):
        if name not in moved:
            return None, f"{label} {name} does not reproduce the filed fiscal year"
    for e in spikes(inc, w_now):
        notes.append(_remove_one_off(alt, inc, w_now, e, ccy, moved))
    notes.append(f"TTM base to {w_now[0]} from quarterly statements: {', '.join(moved)}"
                 + (f"; not reproduced, cleared: {', '.join(skipped)}" if skipped else ""))
    return alt, notes


def apply(ff, alt, notes, sec_currency, sec_fx, fetch_rate):
    """Move the calibrated TTM scalars onto ff through the registered conversion site,
    keeping the fiscal-year series. Returns True when applied."""
    applied, more = dataquality.apply_stale_fallback(ff, alt, sec_currency, sec_fx, fetch_rate,
                                                      keep_series=True)
    if applied:
        ff.flags.extend(f"QUARTERLY {n}" for n in notes)
    else:
        ff.flags.extend(f"QUARTERLY not used: {n}" for n in more)
    return applied


XCHECK_PCT = 2.0          # E: Bigdata vs Alpha Vantage TTM, same quarter end


def _import_records(t):
    """The imported records for `t`, in the order to try: the one with the newest quarter
    (Webull's on a tie), then Bigdata.com's in case the first does not reproduce the filing."""
    import config
    from sources import quarterly_import as qi
    if not config.QUARTERLY_IMPORT_ENABLED:
        return []
    try:
        bigdata = qi.load(config.QUARTERLY_IMPORT_PATH, config.QUARTERLY_IMPORT_NAME, _today())
    except Exception as e:
        log.info("%s quarterly import unreadable: %s", t, e)
        bigdata = {}
    try:
        webull = qi.load_webull(config.WEBULL_QUARTERLY_PATH, config.WEBULL_QUARTERLY_NAME, _today())
    except Exception as e:
        log.info("%s Webull quarters unreadable: %s", t, e)
        webull = {}
    return [r[t] for r in (qi.newest(webull, bigdata), bigdata) if t in r]


def _today():
    import store as store_mod                  # the app's clock, as the rest of a refresh
    d = store_mod.today()
    return d if isinstance(d, dt.date) else dt.date.fromisoformat(str(d)[:10])


def _from_import(ff, rec, yq, sec_currency, sec_fx, fetch_rate):
    """A: build and apply an imported record's quarters. True when applied."""
    from sources import quarterly_import as qi
    inc, bs, cf = qi.to_av_shape(rec)
    ccy = rec["currency"]
    fx_rate = dataquality.fallback_rate(ccy, sec_currency, sec_fx, fetch_rate)
    alt, notes = build(ff, inc, bs, cf, yq, ccy, fx_rate, label=qi.label(rec),
                       src_id="webull" if rec["source"] == "webull" else "bigdata")
    if alt is None:
        ff.flags.append(f"QUARTERLY ({qi.label(rec)}) not used: {notes}")
        return False
    if rec["age_days"] > qi.FRESH_DAYS:
        notes = list(notes) + [f"ไฟล์งบรายไตรมาสจาก {qi.label(rec)} อายุ {rec['age_days']} วัน "
                               f"(นำเข้า {rec['as_of']}; ใช้ได้ไม่เกิน {qi.STALE_MAX_DAYS} วัน)"]
    return apply(ff, alt, notes, sec_currency, sec_fx, fetch_rate)


def _crosscheck(ff, t, rec, key, cache_dir):
    """E: Bigdata's TTM against Alpha Vantage's for the same quarter end. Uses a spare
    (non-priority) call at most once a week; never moves a number."""
    from sources import alphavantage, quarterly_import as qi
    raw, calls = alphavantage.cached(
        "q_income_statement", t, key,
        lambda s, k: alphavantage.fetch_statement("INCOME_STATEMENT", s, k), cache_dir,
        ttl_days=alphavantage.STATEMENT_TTL_DAYS, priority=False,
        stale_ok_days=qi.STALE_MAX_DAYS)
    if not isinstance(raw, dict) or raw.get("_refused"):
        return calls
    inc = alphavantage.parse_quarters(raw)
    w = window(inc)
    mine = sorted(rec["quarters"])[-4:]
    if not w or not mine or abs((_date(w[0]) - _date(mine[-1])).days) > FY_MATCH_DAYS:
        return calls
    for field, key_av in (("revenue", "totalRevenue"), ("operating_income", "operatingIncome")):
        a, b = qi.ttm(rec, field), _sum(inc, w, key_av)
        if a and b and abs(a / b - 1) * 100 > XCHECK_PCT:
            ff.flags.append(f"DATA[warn] งบรายไตรมาส {field} 4 ไตรมาสถึง {mine[-1]}: {qi.label(rec)} "
                            f"{a:,.0f} vs Alpha Vantage {b:,.0f} {rec['currency']} "
                            f"(ต่าง {abs(a / b - 1):.1%}) — ใช้ของ {qi.label(rec)}")
    return calls


def run(ff, t, sec_currency, sec_fx, key, cache_dir, fetch_rate):
    """Bigdata.com's quarters (the import file) first, else Alpha Vantage's (cached 7
    days, mirrored to Drive, a refused day served from the last answer up to 100 days).
    Returns AV calls spent. Never raises."""
    from sources import alphavantage, quarterly_import as qi, yahoo
    # any base 6+ months old: interim_not_used (6-15 months) or stale_financials (more,
    # e.g. TSM on its FY2024 SEC base the day the FMP fallback could not run)
    if not any(d["code"] in ("interim_not_used", "stale_financials") for d in dataquality.assess(ff)):
        return 0
    calls, raw = 0, {}
    try:
        try:
            yq = yahoo.parse_quarterly_timeseries(yahoo.fetch_quarterly_timeseries(t))
        except Exception as e:
            log.info("%s Yahoo quarterly failed: %s", t, e)
            yq = {}
        tried = []
        for rec in _import_records(t):
            if rec in tried:
                continue
            tried.append(rec)
            if _from_import(ff, rec, yq, sec_currency, sec_fx, fetch_rate):
                return _crosscheck(ff, t, rec, key, cache_dir)
        # no key is not a reason to stay silent (live 2026-10-25); a cached answer still
        # serves, and `cached` names the missing key otherwise
        for fn in alphavantage.STATEMENTS:
            raw[fn], c = alphavantage.cached(
                f"q_{fn.lower()}", t, key, lambda s, k, fn=fn: alphavantage.fetch_statement(fn, s, k),
                cache_dir, ttl_days=alphavantage.STATEMENT_TTL_DAYS, priority=True,
                stale_ok_days=qi.STALE_MAX_DAYS)
            calls += c
        refused = next((raw[fn]["_refused"] for fn in alphavantage.STATEMENTS
                        if isinstance(raw[fn], dict) and raw[fn].get("_refused")), None)
        if refused:
            ff.flags.append(f"QUARTERLY not used: {refused} {batch.RETRY_MARK}")
            return calls
        stale = max((raw[fn].get("_stale_days") or 0) for fn in alphavantage.STATEMENTS)
        inc = alphavantage.parse_quarters(raw["INCOME_STATEMENT"])
        ccy = next((q["currency"] for _, q in sorted(inc.items(), reverse=True) if q.get("currency")), None)
        fx_rate = dataquality.fallback_rate(ccy, sec_currency, sec_fx, fetch_rate) if ccy else None
        alt, notes = build(ff, inc, alphavantage.parse_quarters(raw["BALANCE_SHEET"]),
                           alphavantage.parse_quarters(raw["CASH_FLOW"]), yq, ccy, fx_rate)
        if alt is None:
            ff.flags.append(f"QUARTERLY not used: {notes}")
            return calls
        if stale:
            notes = list(notes) + [f"Alpha Vantage ปฏิเสธวันนี้ ใช้คำตอบเดิมอายุ {stale} วัน "
                                   f"(ใช้ได้ไม่เกิน {qi.STALE_MAX_DAYS} วัน)"]
        apply(ff, alt, notes, sec_currency, sec_fx, fetch_rate)
    except Exception as e:
        log.warning("%s quarterly base failed: %s", t, e)
        ff.flags.append(f"QUARTERLY not used: {type(e).__name__}: {str(e)[:60]}")
    return calls
