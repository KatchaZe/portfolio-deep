"""
FMP source adapter — fetch (network) separated from parse (pure).
Includes historical-price (adjClose) for the momentum composite.
"""
import datetime as dt
import hashlib
import json
import os
import re
import threading
import time

import config
from sources.surprise import grade

BASE = config.FMP_BASE

# Shared requests.Session for connection reuse (TLS handshake once, not per call). An injected requests_mod (unit tests) is passed through untouched.
_session_cached = None


def _http(requests_mod=None):
    global _session_cached
    if requests_mod is not None:
        return requests_mod
    import requests as _r
    if _session_cached is None:
        _session_cached = _r.Session()
    return _session_cached


BKK = dt.timezone(dt.timedelta(hours=7))      # Thailand keeps no daylight saving


def reset_time_bkk(now=None):
    """HH:MM in Bangkok at which the ledger's day ends: the server's next local
    midnight (Render runs on UTC, so 07:00). `now` carries the server's zone."""
    now = now or dt.datetime.now().astimezone()
    midnight = (now + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(BKK).strftime("%H:%M")


class Ledger:
    """Today's FMP requests as FMP counts them: every request sent, a refused one
    and a 4xx included. Live 2026-10-25: the app said 231/250 while FMP's dashboard
    said 274, because a /stable miss went on to /api/v3 (1-2 uncounted calls) and
    the store's counter came back lower after a restart. One small file, max-only:
    it never goes down within a day.

    `n` is what was sent. A refusal (429 / "limit reach") is kept apart, with the
    Bangkok time it came: before 2026-11-22 it set n to the cap, so "250/250" on the
    badge could mean FMP refused at 97."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                u = json.load(fh)
        except (OSError, ValueError):
            u = {}
        return u if u.get("date") == dt.date.today().isoformat() else {}

    def _write(self, u, **change):
        u = {"n": 0, "exhausted": False, "refused_at": None, **u, **change,
             "date": dt.date.today().isoformat()}
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = f"{self.path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(u, fh)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def used(self):
        """Requests sent today."""
        return self._read().get("n", 0)

    def exhausted(self):
        return bool(self._read().get("exhausted"))

    def refused_at(self):
        """Bangkok HH:MM of today's first refusal, or None."""
        return self._read().get("refused_at")

    def budget_used(self):
        """What the quota maths spends from: the whole cap once FMP has refused."""
        u = self._read()
        return config.QUOTA_CAP if u.get("exhausted") else u.get("n", 0)

    def take(self):
        """True and counted when one more request may go out."""
        with self._lock:
            u = self._read()
            if u.get("exhausted") or u.get("n", 0) >= config.QUOTA_CAP:
                return False
            self._write(u, n=u.get("n", 0) + 1)
            return True

    def exhaust(self, at=None):
        """FMP said the day's limit is reached: nothing more goes out today. `at` is
        the Bangkok HH:MM to record (a restore from the store); the first one stays."""
        with self._lock:
            u = self._read()
            self._write(u, exhausted=True, refused_at=u.get("refused_at") or at
                        or dt.datetime.now(BKK).strftime("%H:%M"))

    def note_saved(self):
        """One request not sent because FMP refused it for this plan within 7 days."""
        with self._lock:
            u = self._read()
            self._write(u, saved=u.get("saved", 0) + 1)

    def saved(self):
        """Requests not sent today because of a remembered plan refusal."""
        return self._read().get("saved", 0)

    def raise_to(self, n):
        """Never below a figure the store already recorded for today."""
        with self._lock:
            u = self._read()
            if n > u.get("n", 0):
                self._write(u, n=n)


LEDGER = Ledger(os.path.join(config.CACHE_DIR, "fmp_ledger.json"))


def _over_limit(r):
    return r.status_code == 429 or "limit reach" in (getattr(r, "text", "") or "")[:300].lower()


_PLAN_WORDS = re.compile(r"subscription|upgrade|premium|exclusive|special endpoint|plan", re.I)


def plan_refusal(r):
    """The reason FMP gave for refusing this call under the current plan, or None.
    402 is FMP's plan refusal; a 403 counts only when its body names the plan (a 403
    for a bad key is not a plan answer). The body is JSON ("Error Message") or text."""
    status = getattr(r, "status_code", None)
    text = (getattr(r, "text", "") or "")[:600]
    if status != 402 and not (status == 403 and _PLAN_WORDS.search(text)):
        return None
    try:
        j = json.loads(text)
        if isinstance(j, dict):
            text = str(j.get("Error Message") or j.get("message") or j.get("error") or text)
    except ValueError:
        pass
    text = re.split(r"(?i)\s*please visit", text)[0]
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\s+", " ", text).strip(" .:'\"")
    return text[:160] or f"HTTP {status}"


def key_id(key):
    """The refusal cache's key: a new API key or FMP_PLAN value starts clean."""
    return hashlib.sha256(f"{key}|{config.FMP_PLAN}".encode()).hexdigest()[:12]


def endpoint_name(url, params):
    """'analyst-estimates (annual)': the plan refuses per endpoint and period."""
    ep = url[len(BASE) + 1:] if url.startswith(BASE + "/") else url.rsplit("/", 1)[-1]
    per = (params or {}).get("period")
    return f"{ep} ({per})" if per else ep


def _refusals():
    if not config.FMP_REFUSAL_CACHE:
        return None
    from pipeline import fmp_cache
    return fmp_cache.REFUSALS


# Thread-name prefixes whose threads must never reach FMP (the sector scout's job thread
# and its workers: the scout's sources are SEC, Damodaran and free prices only). A name,
# not a flag, so the scout's worker pool is covered and the app's own threads are not.
_REFUSED_PREFIXES = {}


def refuse_threads(prefix, reason):
    """From now on, any FMP request from a thread whose name starts with `prefix` raises
    RuntimeError(reason). Idempotent."""
    _REFUSED_PREFIXES[prefix] = reason


def _send(http, url, params, timeout):
    """The one place a request goes to FMP. Counts it on LEDGER when it goes through
    the real session (an injected fake sends nothing to FMP). None when the day is
    used up, on a network error, or on an over-limit answer (which ends the day)."""
    name = threading.current_thread().name
    for prefix, reason in _REFUSED_PREFIXES.items():
        if name.startswith(prefix):
            raise RuntimeError(reason)
    ledger = LEDGER if http is _session_cached else None
    refusals = _refusals() if ledger is not None else None
    sym = (params or {}).get("symbol")
    if refusals is not None and sym:
        kid, ep = key_id((params or {}).get("apikey", "")), endpoint_name(url, params)
        if refusals.blocks(kid, ep, sym):
            ledger.note_saved()
            return None
    if ledger is not None and not ledger.take():
        return None
    try:
        r = http.get(url, params=params, timeout=timeout)
    except Exception:
        return None
    if _over_limit(r):
        if ledger is not None:
            ledger.exhaust()
        return None
    if refusals is not None and sym:
        why = plan_refusal(r)
        if why:
            refusals.record(kid, ep, sym, r.status_code, why)
        elif r.status_code == 200:
            refusals.answered(kid, ep, sym)
    return r


def _get_json(http, url, params, timeout):
    r = _send(http, url, params, timeout)
    if r is None or r.status_code != 200:
        return None
    try:
        return r.json()
    except Exception:
        return None


def _nonempty_list(j):
    return j if isinstance(j, list) and j else None


def _first_accepted(http, attempts, timeout, accept):
    """`accept(json)` of the first (url, params) attempt that answers 200 with a body
    `accept` does not reject (None) or choke on; None when every attempt fails."""
    for url, params in attempts:
        j = _get_json(http, url, params, timeout)
        try:
            out = accept(j)
        except Exception:
            continue
        if out is not None:
            return out
    return None


def fetch_profile(ticker, key, requests_mod=None, timeout=15):
    """Company profile (sector/beta/price/currency) — stable endpoint, then
    legacy. Returns the raw json (list/dict) or [] on any failure."""
    requests_mod = _http(requests_mod)
    attempts = [
        (f"{BASE}/profile", {"symbol": ticker, "apikey": key}),
    ]
    return _first_accepted(requests_mod, attempts, timeout,
                           lambda j: j if isinstance(j, (list, dict)) and j else None) or []


ENDPOINTS = {
    "profile": {},
    "quote": {},
    "income_annual": {"_ep": "income-statement", "period": "annual", "limit": 5},
    "income_ttm": {"_ep": "income-statement-ttm"},
    "balance_annual": {"_ep": "balance-sheet-statement", "period": "annual", "limit": 2},
    "cashflow_annual": {"_ep": "cash-flow-statement", "period": "annual", "limit": 5},
    "key_metrics_ttm": {"_ep": "key-metrics-ttm"},
    "estimates": {"_ep": "analyst-estimates", "period": "annual", "limit": 5},  # free tier caps limit at 5
}


def fetch(ticker, key, sleep=1.2, requests_mod=None):
    requests_mod = _http(requests_mod)
    bundle, calls = {}, 0
    for name, spec in ENDPOINTS.items():
        ep = spec.get("_ep", name)
        params = {k: v for k, v in spec.items() if not k.startswith("_")}
        params.update({"symbol": ticker, "apikey": key})
        calls += 1
        r = _send(requests_mod, f"{BASE}/{ep}", params, 25)
        if r is None:
            data = {"_error": "no answer (network, or FMP's daily limit)"}
        elif r.status_code != 200:
            data = {"_status": r.status_code, "_body": (getattr(r, "text", "") or "")[:200]}
        else:
            try:
                data = r.json()
            except Exception:
                data = {"_status": 200, "_body": (getattr(r, "text", "") or "")[:200]}
        bundle[name] = data
        time.sleep(sleep)
    bundle["_calls"] = calls
    return bundle


def fetch_earnings(ticker, key, requests_mod=None, timeout=20, limit=5):
    """EPS+revenue actual-vs-estimate history. FREE-TIER LIMITS (verified live
    2026-07): 'limit' must be <= 5 or the stable endpoint 402s, and legacy
    /api/v3 endpoints 403 for accounts created after Aug 2025 (kept last for
    grandfathered users). The stable response carries epsActual/epsEstimated
    AND revenueActual/revenueEstimated, so it feeds BOTH circle rows. The /api/v3
    fallbacks are gone: they answered 403 to this account and each one cost a call
    (live 2026-10-25)."""
    requests_mod = _http(requests_mod)
    limit = min(limit, 5)                      # free tier caps 'limit' at 5 (402 above)
    attempts = [
        (f"{BASE}/earnings", {"symbol": ticker, "limit": limit, "apikey": key}),
    ]
    return _first_accepted(requests_mod, attempts, timeout, _nonempty_list) or []


def fetch_quote(ticker, key, requests_mod=None, timeout=15):
    requests_mod = _http(requests_mod)
    attempts = [
        (f"{BASE}/quote", {"symbol": ticker, "apikey": key}),
    ]
    return _first_accepted(requests_mod, attempts, timeout, _nonempty_list) or []


def fetch_history(ticker, key, requests_mod=None, timeout=25, days=400):
    """Daily historical prices (raw json) for the momentum composite. API-key based
    so it answers when Yahoo is IP-blocked from a cloud host. Tries the stable EOD
    endpoint, then legacy historical-price-full (adjClose+volume).
    Returns the raw json (dict or list); {} if all attempts fail. Costs 1 FMP call
    (tier-2 fallback, used only when Yahoo is short/blocked)."""
    requests_mod = _http(requests_mod)
    attempts = [
        (f"{BASE}/historical-price-eod/full", {"symbol": ticker, "apikey": key}),
    ]
    return _first_accepted(requests_mod, attempts, timeout,
                           lambda j: j if parse_history(j)["closes"] else None) or {}


def parse_history(j):
    """FMP historical prices -> {closes, volumes, dates} ascending by date, using
    adjClose when present (falls back to close). Handles both the legacy shape
    {'historical': [...]} and a bare list (stable). Newest-first input is sorted
    ascending. Pure; never raises."""
    if isinstance(j, dict):
        rows = j.get("historical") or j.get("results") or []
    elif isinstance(j, list):
        rows = j
    else:
        rows = []
    parsed = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        d = row.get("date")
        c = row.get("adjClose")
        if c is None:
            c = row.get("close")
        v = row.get("volume")
        if d is None or c is None:
            continue
        try:
            close = float(c)
            vol = float(v) if v is not None else 0.0
        except (TypeError, ValueError):
            continue
        parsed.append((str(d)[:10], close, vol))
    parsed.sort(key=lambda x: x[0])             # YYYY-MM-DD sorts chronologically
    return {"closes": [p[1] for p in parsed],
            "volumes": [p[2] for p in parsed],
            "dates": [p[0] for p in parsed]}


def fetch_estimates(ticker, key, requests_mod=None, timeout=20, limit=5):
    requests_mod = _http(requests_mod)
    limit = min(limit, 5)                      # free tier caps 'limit' at 5 (402 above)
    attempts = [
        (f"{BASE}/analyst-estimates", {"symbol": ticker, "period": "annual", "limit": limit, "apikey": key}),
    ]
    return _first_accepted(requests_mod, attempts, timeout, _nonempty_list) or []


def fetch_estimates_quarter(ticker, key, requests_mod=None, timeout=20, limit=12):
    """Analyst estimates at QUARTERLY granularity — gives a per-quarter EPS &
    revenue estimate we can pair with SEC actuals (surprise_backfill). Same endpoint
    family as fetch_estimates, just period=quarter. Returns a raw list or [].
    NOTE (2026-07): period=quarter is PREMIUM on the current free tier (402), so
    this usually returns [] — harmless: the caller only tries it when /earnings
    left EPS/Rev empty, and /earnings (limit<=5) now fills both on free tier."""
    requests_mod = _http(requests_mod)
    attempts = [
        (f"{BASE}/analyst-estimates", {"symbol": ticker, "period": "quarter", "limit": limit, "apikey": key}),
    ]
    return _first_accepted(requests_mod, attempts, timeout, _nonempty_list) or []


def parse_estimates_quarterly(estimates):
    """FMP quarterly analyst-estimates -> {quarter_end(YYYY-MM-DD): {eps_est, rev_est}}.
    Defensive about field names; skips rows missing a usable date. Pure.
    Paired with SEC actuals in pipeline.surprise_backfill."""
    out = {}
    for e in (estimates or []):
        if not isinstance(e, dict):
            continue
        d = e.get("date") or e.get("period")
        if not d:
            continue
        d = str(d)[:10]
        eps_est = _num(e, "epsAvg", "epsAvgEstimate", "estimatedEpsAvg", "estimatedEps")
        rev_est = _num(e, "revenueAvg", "estimatedRevenueAvg", "revenueAvgEstimate", "estimatedRevenue")
        if eps_est is None and rev_est is None:
            continue
        out[d] = {"eps_est": eps_est, "rev_est": rev_est}
    return out


def fetch_peers(ticker, key, requests_mod=None, timeout=15):
    requests_mod = _http(requests_mod)
    attempts = [
        (f"{BASE}/stock-peers", {"symbol": ticker, "apikey": key}),
    ]
    def peers(j):
        if not (isinstance(j, list) and j):
            return None
        if isinstance(j[0], dict) and j[0].get("peersList"):
            return list(j[0]["peersList"])
        return [e.get("symbol") for e in j if isinstance(e, dict)
                and e.get("symbol") and e.get("symbol") != ticker]
    return _first_accepted(requests_mod, attempts, timeout, peers) or []


def _num(d, *names):
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d.get(n)
    return None


def parse_profile(profile_json):
    p = profile_json[0] if isinstance(profile_json, list) and profile_json else (profile_json or {})
    return {
        "sector": _num(p, "sector"),
        "beta": _num(p, "beta"),
        "price": _num(p, "price"),
        "company": _num(p, "companyName"),
        "currency": _num(p, "currency"),
        "industry": _num(p, "industry"),
        "country": _num(p, "country"),
    }


def parse_earnings(earn_json):
    rows = earn_json if isinstance(earn_json, list) else []
    out = []
    for e in rows:
        if not isinstance(e, dict):
            continue
        act = _num(e, "epsActual", "actualEarningResult", "eps", "epsActuals")
        est = _num(e, "epsEstimated", "estimatedEarning", "epsEstimate", "estimatedEps")
        if act is None:
            continue
        sp = None
        if est not in (None, 0):
            sp = (act - est) / abs(est) * 100
        out.append({"quarter": e.get("date") or e.get("fillingDate") or e.get("period"),
                    "eps_actual": act, "eps_estimate": est,
                    "surprise_pct": round(sp, 1) if sp is not None else None,
                    "grade": grade(sp)})
    out.sort(key=lambda x: x["quarter"] or "")
    return out[-4:]


def parse_revenue_surprises(earn_json):
    """FMP earnings -> revenue beat/miss history (oldest->newest, last 4) from rows
    that carry BOTH a revenue actual and estimate. Same +/-2% grade as EPS."""
    rows = earn_json if isinstance(earn_json, list) else []
    out = []
    for e in rows:
        if not isinstance(e, dict):
            continue
        act = _num(e, "revenueActual", "revenue")
        est = _num(e, "revenueEstimated", "estimatedRevenue")
        if act is None or est in (None, 0):
            continue
        try:
            sp = (act - est) / abs(est) * 100
        except (TypeError, ZeroDivisionError):
            continue
        out.append({"quarter": e.get("date") or e.get("fillingDate")
                    or e.get("fiscalDateEnding") or e.get("period"),
                    "rev_actual": act, "rev_estimate": est,
                    "surprise_pct": round(sp, 1), "grade": grade(sp)})
    out.sort(key=lambda x: x["quarter"] or "")
    return out[-4:]


def parse_quote(quote_json):
    q = quote_json[0] if isinstance(quote_json, list) and quote_json else (quote_json or {})
    return {
        "price": _num(q, "price"),
        "shares": _num(q, "sharesOutstanding", "sharesOutstandingDil"),
    }


def parse_estimate_path(estimates, latest_fy=None, latest_revenue=None):
    from sources.consensus_source import reported_cutoff
    latest_fy = reported_cutoff(latest_fy)          # E157: a month-end date of the reported year
    rows = [e for e in (estimates or []) if isinstance(e, dict) and e.get("date")
            and _num(e, "revenueAvg") and _num(e, "revenueAvg") > 0]
    if len(rows) < 2:
        return {}
    rows.sort(key=lambda e: e["date"])
    future = [e for e in rows if (not latest_fy) or e["date"] > latest_fy] or rows
    if len(future) < 2:
        future = rows
    revs = [_num(e, "revenueAvg") for e in future]
    growths = [revs[i + 1] / revs[i] - 1 for i in range(len(revs) - 1) if revs[i]]
    out = {}
    # year-by-year path from the last actual year, each with its own analyst count.
    # The anchor is the filed revenue (USD filers) or, for a foreign filer whose ff
    # money is FX-converted, FMP's own row for the last reported year (same currency).
    past = [e for e in rows if latest_fy and e["date"] <= latest_fy]
    anchor = latest_revenue if (latest_revenue and latest_revenue > 0) else (
        _num(past[-1], "revenueAvg") if past else None)
    if future and future[0]["date"] > (latest_fy or "") and anchor:
        seq = [anchor] + revs
        out["rev_growth_path"] = [
            [round(seq[i + 1] / seq[i] - 1, 4), int(_num(future[i], "numberAnalystsEstimatedRevenue",
                                                       "numberAnalystEstimatedRevenue",
                                                       "numAnalystsRevenue") or 0)]
            for i in range(len(revs)) if seq[i]]
    if growths:
        out["fwd_growth_near"] = round(growths[0], 4)
        out["fwd_growth_far"] = round(growths[-1], 4)
    # next-FY growth against the last ACTUAL year (the path above starts a year later),
    # and the coverage of the second estimate year, which "near" rests on
    if latest_revenue and latest_revenue > 0 and future and future[0]["date"] > (latest_fy or ""):
        out["fwd_growth_y1"] = round(revs[0] / latest_revenue - 1, 4)
    if len(future) > 1:
        n2 = _num(future[1], "numberAnalystsEstimatedRevenue",
                  "numberAnalystEstimatedRevenue", "numAnalystsRevenue")
        if n2 is not None:
            out["n_analysts_y2"] = int(n2)
    na = _num(future[0], "numberAnalystsEstimatedRevenue",
              "numberAnalystEstimatedRevenue", "numAnalystsRevenue")
    if na is not None:
        try:
            out["n_analysts"] = int(na)
        except (TypeError, ValueError):
            pass
    return out


def parse_ntm_eps(estimates, today=None):
    """FMP analyst-estimates (annual) -> next-twelve-months epsAvg, or None."""
    from pipeline.consensus import ntm_eps
    rows = [(e["date"], _num(e, "epsAvg", "epsAvgEstimate", "estimatedEpsAvg"))
            for e in (estimates or []) if isinstance(e, dict) and e.get("date")]
    return ntm_eps([(d, v) for d, v in rows if v is not None], today)


def parse_forward_eps(estimates, latest_fy=None):
    """FMP analyst-estimates -> nearest future-year epsAvg, or None."""
    rows = [e for e in (estimates or []) if isinstance(e, dict) and e.get("date")]
    if not rows:
        return None
    rows.sort(key=lambda e: e["date"])
    future = [e for e in rows if (not latest_fy) or e["date"] > latest_fy]
    if not future:
        future = rows[-2:] if len(rows) >= 2 else rows
    eps = _num(future[0], "epsAvg", "epsAvgEstimate", "estimatedEpsAvg")
    try:
        return float(eps) if eps is not None else None
    except (TypeError, ValueError):
        return None


def _first(x):
    if isinstance(x, list) and x:
        return x[0]
    if isinstance(x, dict) and not any(k.startswith("_") for k in x):
        return x
    return {}


def parse(bundle, facts):
    SRC = "fmp"
    prof = _first(bundle.get("profile"))
    quote = _first(bundle.get("quote"))
    inc_list = bundle.get("income_annual") if isinstance(bundle.get("income_annual"), list) else []
    inc = inc_list[0] if inc_list else {}
    bal = _first(bundle.get("balance_annual"))
    cf = _first(bundle.get("cashflow_annual"))
    ttm = _first(bundle.get("income_ttm"))

    facts.set("company", _num(prof, "companyName"), SRC)
    facts.set("sector", _num(prof, "sector"), SRC)
    facts.set("industry", _num(prof, "industry"), SRC)
    facts.set("country", _num(prof, "country"), SRC)
    facts.set("beta", _num(prof, "beta"), SRC)
    facts.set("dividend_ps", _num(prof, "lastDiv"), SRC)   # dividend-aware split-only warning
    facts.set("price", _num(quote, "price") or _num(prof, "price"), SRC)
    # Market cap of the US-LISTED security — same unit as price, so it carries
    # the ADR ratio for free. Lets normalize derive a share count that price can be
    # multiplied by, instead of guessing a depositary ratio.
    facts.set("market_cap", _num(prof, "marketCap", "mktCap") or _num(quote, "marketCap", "mktCap"), SRC)
    facts.set("currency", _num(inc, "reportedCurrency") or _num(prof, "currency") or "USD", SRC)
    facts.set("fiscal_year", _num(inc, "date", "fiscalYear"), SRC)

    src_inc = ttm if (ttm and _num(ttm, "revenue")) else inc
    tag = SRC + ("/ttm" if src_inc is ttm else "/annual")
    facts.set("revenue", _num(src_inc, "revenue", "revenueTTM"), tag)
    facts.set("operating_income", _num(src_inc, "operatingIncome", "operatingIncomeTTM"), tag)
    facts.set("net_income", _num(src_inc, "netIncome", "netIncomeTTM", "bottomLineNetIncome"), tag)
    facts.set("eps_gaap", _num(src_inc, "epsDiluted", "epsdiluted", "eps"), tag)
    facts.set("shares_diluted", _num(src_inc, "weightedAverageShsOutDil", "weightedAverageShsOut"), tag)
    facts.set("income_before_tax", _num(src_inc, "incomeBeforeTax"), tag)
    facts.set("tax_expense", _num(src_inc, "incomeTaxExpense"), tag)
    facts.set("dep_amort", _num(src_inc, "depreciationAndAmortization") or _num(cf, "depreciationAndAmortization"), tag)
    facts.set("interest_expense", _num(src_inc, "interestExpense"), tag)
    facts.set("rnd_expense", _num(src_inc, "researchAndDevelopmentExpenses"), tag)

    facts.set("revenue_annuals", [_num(x, "revenue") for x in inc_list if _num(x, "revenue")], SRC + "/annual")

    facts.set("total_debt", _num(bal, "totalDebt"), SRC)
    # cash AND short-term investments, as the SEC path reads it (Damodaran nets both),
    # except where those securities back claim reserves (health insurers)
    from sources.industries import securities_are_operating
    cash_keys = (("cashAndCashEquivalents",) if securities_are_operating(facts.ticker, _num(prof, "industry"))
                 else ("cashAndShortTermInvestments", "cashAndCashEquivalents"))
    facts.set("cash", _num(bal, *cash_keys), SRC)
    facts.set("total_assets", _num(bal, "totalAssets"), SRC)
    facts.set("equity", _num(bal, "totalStockholdersEquity", "totalEquity"), SRC)

    capex = _num(cf, "capitalExpenditure")
    facts.set("capex", abs(capex) if capex is not None else None, SRC)
    facts.set("sbc", _num(cf, "stockBasedCompensation"), SRC)
    facts.set("cfo", _num(cf, "operatingCashFlow", "netCashProvidedByOperatingActivities"), SRC)

    fwd_eps, growth = _consensus(bundle.get("estimates"), facts.fiscal_year)
    facts.set("forward_eps", fwd_eps, SRC + "/estimates")
    facts.set("growth_lt", growth, SRC + "/estimates")
    return facts


def _consensus(estimates, latest_fy):
    if not isinstance(estimates, list) or not estimates:
        return None, None
    rows = [e for e in estimates if isinstance(e, dict) and e.get("date")]
    rows.sort(key=lambda e: e["date"])
    future = [e for e in rows if (not latest_fy) or e["date"] > latest_fy]
    if not future:
        future = rows[-2:] if len(rows) >= 2 else rows
    fwd_eps = _num(future[0], "epsAvg")
    growth = None
    revs = [(_num(e, "revenueAvg")) for e in future if _num(e, "revenueAvg")]
    if len(revs) >= 2 and revs[0] and revs[0] > 0:
        yrs = len(revs) - 1
        growth = (revs[-1] / revs[0]) ** (1 / yrs) - 1
    return fwd_eps, growth
