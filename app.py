"""
FastAPI app — DEEP portfolio dashboard (engine version = config.DEEP_VERSION).

Run:
    set FMP_API_KEY (optional, for sector/beta via FMP profile)
    set APP_TOKEN   (protects the app when deployed publicly)
    pip install -r requirements.txt
    uvicorn app:app --port 8000

Concurrency model:
  * Every endpoint is a plain sync `def`, so FastAPI runs it in its threadpool and
    the event loop is never blocked (an `async` endpoint waiting on store.LOCK once
    froze the whole server, /healthz included).
  * Slow network work (SEC / FMP / Yahoo) runs OUTSIDE store.LOCK; the lock is held
    only for a fast load -> merge -> save (store.transaction).
  * Single-user trade-off: two overlapping refreshes can both pass the FMP quota
    pre-check; the counter is still committed correctly afterwards.
  * Run exactly ONE worker process. store.LOCK, the Drive push worker and the pull
    guard are per-process; multiple workers would silently break all of them.

Auth (env APP_TOKEN): open https://your-app/?token=YOUR_TOKEN once and a cookie is
stored. /healthz stays open for Render health checks.
"""
import os
import hmac
import logging
from typing import List, Optional

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import config
import store as st
import store_sync
from pipeline import fundamentals, watchlist, portfolio, allocation, risk_report, batch
from pipeline import screen as screen_mod
from sources import french, yahoo
from pipeline import daily as daily_mod
from pipeline import performance as perf_pipe
from domain.ledger import LedgerError

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("portfolio")

app = FastAPI(title=f"Portfolio DEEP v{config.DEEP_VERSION}")
BASE = os.path.dirname(os.path.abspath(__file__))

if os.path.isdir(os.path.join(BASE, "static")):          # dashboard CSS / JS / fonts, no CDN
    app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")

# Read at import (not from config) so reloading this module re-reads the env.
_workers = os.environ.get("WEB_CONCURRENCY") or os.environ.get("UVICORN_WORKERS")
SINGLE_WORKER_OK = not (_workers and str(_workers).isdigit() and int(_workers) > 1)
if not SINGLE_WORKER_OK:
    log.error("MULTI-WORKER CONFIG DETECTED (%s workers) — store lock/Drive guard "
              "are per-process. Run exactly ONE worker or data loss is possible.", _workers)


# --------------------------------------------------------------------------- #
#  Auth                                                                        #
# --------------------------------------------------------------------------- #
APP_TOKEN = os.environ.get("APP_TOKEN", "")
# No token is fine on localhost, where the socket is the boundary. On a public URL it
# would hand every route (holdings, assumption writes, FMP quota) to the internet, so
# the app fails closed instead. ALLOW_PUBLIC_NO_AUTH=1 is the deliberate opt-out.
PUBLIC_DEPLOY = bool(os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_URL")
                     or os.environ.get("PUBLIC_DEPLOY"))
ALLOW_PUBLIC_NO_AUTH = os.environ.get("ALLOW_PUBLIC_NO_AUTH", "") == "1"
AUTH_REQUIRED_BUT_MISSING = PUBLIC_DEPLOY and not APP_TOKEN and not ALLOW_PUBLIC_NO_AUTH
if AUTH_REQUIRED_BUT_MISSING:
    log.error("APP_TOKEN is not set but this looks like a PUBLIC deployment. "
              "Every route is refused until you set APP_TOKEN (or set "
              "ALLOW_PUBLIC_NO_AUTH=1 to deliberately serve it open).")

_NO_TOKEN_ON_PUBLIC = {
    "error": "APP_TOKEN is not set on a public deployment — refusing to "
             "serve the portfolio. Set APP_TOKEN in the environment and "
             "open /?token=YOUR_APP_TOKEN once, or set "
             "ALLOW_PUBLIC_NO_AUTH=1 to serve it open on purpose."}
_UNAUTHORIZED = {"error": "unauthorized — open /?token=YOUR_APP_TOKEN once"}


def auth_ok(supplied: Optional[str], expected: Optional[str] = None) -> bool:
    """Constant-time token check. Empty expected token == auth disabled."""
    exp = APP_TOKEN if expected is None else expected
    if not exp:
        return True
    return bool(supplied) and hmac.compare_digest(str(supplied), exp)


def _is_https(request: Request) -> bool:
    """HTTPS as the browser sees it: behind Render's proxy the app itself speaks HTTP and
    the proxy says so in X-Forwarded-Proto."""
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",")[0]
    return proto.strip().lower() == "https"


def _strip_token(request: Request):
    """303 to the same path and query minus `token`, with the session cookie set."""
    from urllib.parse import urlencode
    rest = [(k, v) for k, v in request.query_params.multi_items() if k != "token"]
    target = request.url.path + ("?" + urlencode(rest) if rest else "")
    resp = RedirectResponse(target, status_code=303)
    resp.set_cookie("app_token", APP_TOKEN, httponly=True, secure=True,
                    samesite="lax", max_age=30 * 86400)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@app.middleware("http")
async def _auth_middleware(request: Request, call_next):
    # /static holds only code (no portfolio data). Serving it without a token keeps the
    # dashboard able to show its own "open /?token=" message when the cookie is missing.
    is_static = request.url.path.startswith("/static/")
    if request.url.path != "/healthz" and not is_static:
        if AUTH_REQUIRED_BUT_MISSING:
            return JSONResponse(_NO_TOKEN_ON_PUBLIC, status_code=503)
        supplied = (request.query_params.get("token")
                    or request.headers.get("x-app-token")
                    or request.cookies.get("app_token"))
        if not auth_ok(supplied):
            return JSONResponse(_UNAUTHORIZED, status_code=401)
        # A10: a page opened with ?token= over HTTPS gets the cookie and is sent straight
        # to the same address without the token, so the secret leaves the address bar and
        # browser history, and later page loads stop writing it into the host's access log.
        # Only for pages (an API client keeps its ?token=) and only over HTTPS, where the
        # secure cookie sticks (on http://localhost it would loop back to "unauthorized").
        if (request.method == "GET" and APP_TOKEN and _is_https(request)
                and not request.url.path.startswith("/api/")
                and auth_ok(request.query_params.get("token"))):
            return _strip_token(request)
    resp = await call_next(request)
    if is_static:
        # revalidate every load (cheap: ETag -> 304), so a deploy never mixes the new
        # index.html with yesterday's cached JS
        resp.headers["Cache-Control"] = "no-cache"
        return resp
    # Remember a valid ?token= in a cookie. secure=True keeps the token off plain
    # HTTP; on http://localhost the browser skips it and ?token= / X-App-Token still
    # work. Never on /healthz: it is unauthenticated, and minting there would hand
    # out sessions and write the raw token into the platform's access log.
    if (request.url.path != "/healthz" and APP_TOKEN
            and auth_ok(request.query_params.get("token"))):
        resp.set_cookie("app_token", APP_TOKEN, httponly=True, secure=True,
                        samesite="lax", max_age=30 * 86400)
    return resp


# --------------------------------------------------------------------------- #
#  Helpers                                                                     #
# --------------------------------------------------------------------------- #
def _quota(s):
    from sources import fmp
    cap = config.QUOTA_CAP
    sent = st.fmp_sent_today(s)
    left = batch.usable_quota(st.fmp_used_today(s), cap)
    refused = (s.get("fmp_refused") or {}).get(st.today()) or fmp.LEDGER.refused_at()
    return {"used": sent, "cap": cap, "pct": round(sent / cap * 100),
            "warn": sent >= 0.9 * cap or bool(refused),
            "exhausted": bool(refused) or fmp.LEDGER.exhausted(),
            # "used N" and "FMP refused at N" are different facts: a refusal can come
            # well before the cap (live 2026-11-21 read 250/250 for a refusal)
            "refused_at": refused,
            "reset_bkk": fmp.reset_time_bkk(),
            "holdings": len(s.get("holdings", {})),
            "reserved": config.QUOTA_RESERVE,
            "per_ticker": batch.FMP_CALLS_PER_TICKER,
            # calls, and how many full ticker refreshes they pay for (worst case each)
            "headroom_calls": left,
            "headroom_tickers": left // batch.FMP_CALLS_PER_TICKER,
            **_source_notes()}


def _source_notes():
    """The FMP plan-refusal cache (calls not sent today, refusals held) and sources the
    refresh skips for want of a key, for the quota badge."""
    from pipeline import fmp_cache
    from sources import fmp, stooq
    refusals = fmp._refusals() if config.FMP_API_KEY else None
    return {"plan_saved_today": fmp.LEDGER.saved(),
            "plan_refusals": refusals.count(fmp.key_id(config.FMP_API_KEY)) if refusals else 0,
            "plan_refusal_days": fmp_cache.REFUSAL_TTL_DAYS,
            "source_notes": [n for n in (stooq.status(),) if n],
            "av": _av_usage()}


def _av_usage():
    """D (2026-12-16): Alpha Vantage calls today, by kind, for the quota line."""
    try:
        from sources import alphavantage
        u = alphavantage.usage(config.CACHE_DIR)
    except Exception:
        return None
    kinds = {}
    for c in u["calls"]:
        k = str(c.get("kind") or "?")
        kinds[k] = kinds.get(k, 0) + 1
    refused = [c for c in u["calls"] if c.get("result") != "ok"]
    return {"n": u["n"], "cap": u["cap"], "by_kind": kinds, "refused_by_av": u["refused_by_av"],
            "last_refusal": (refused[-1]["result"][:80] if refused else None)}


def _view(s):
    """portfolio.view(s), with each holding row carrying its per-ticker overrides
    ({field: {value, set_on, reason}}, review C17) so the card can show a setting that the
    next refresh will apply."""
    view = portfolio.view(s)
    for row in view.get("rows") or []:
        row["overrides"] = st.overrides_of(s, row.get("ticker"))
    return view


def _holding_tickers():
    return list(st.load().get("holdings", {}).keys())


def _commit_fmp_usage():
    """Persist only the FMP counter (from the request ledger); returns the saved store."""
    with st.transaction() as s:
        st.sync_fmp_usage(s)
    return s


def _fetch_and_commit(tickers):
    """Fundamentals + daily momentum for `tickers`: slow fetch with no lock, then a
    locked merge into a freshly loaded store. Returns (result_meta, saved_store)."""
    from sources import fmp
    before = st.load()
    used = st.fmp_used_today(before)
    sent0 = fmp.LEDGER.used()
    fetched, errors, calls, rf_pct, rf_live = fundamentals.fetch_fundamentals(
        tickers, config.FMP_API_KEY, used, config.QUOTA_CAP, prev_facts=before.get("facts"),
        prev_results=before.get("results"), refreshed_at=before.get("refreshed_at"),
        overrides=before.get("overrides"))
    daily = daily_mod.fetch_daily(tickers, config.FMP_API_KEY, prev_market=before.get("market"))
    with st.transaction() as s:
        fundamentals.commit_fundamentals(s, fetched,
                                         skipped={t: "FMP quota" if f"{t} (quota)" in errors
                                                  else "fetch failed"
                                                  for t in tickers if t not in fetched})
        daily_mod.commit_daily(s, daily)
    if fmp.LEDGER.exhausted():
        errors.append("FMP เกินโควตาวันนี้ — ช่องที่มาจาก FMP ใช้ Yahoo/ข้อมูลรอบก่อนแทน")
    meta = {"refreshed": sorted(fetched.keys()), "errors": errors,
            # what FMP saw this run (the ledger), not the pipeline's own tally
            "fmp_calls": fmp.LEDGER.used() - sent0, "fmp_used_today": st.fmp_used_today(s),
            "rf_pct": rf_pct, "rf_live": rf_live}
    return meta, s


def _assumption_values():
    return {"erp_pct": round(config.ERP * 100, 2), "erp_as_of": config.ERP_AS_OF,
            "market_pe": config.MARKET_PE, "market_pe_as_of": config.MARKET_PE_AS_OF}


def _invalid(message):
    return JSONResponse({"error": message}, status_code=422)


def _ledger_conflict(e):
    return JSONResponse({"error": str(e)}, status_code=409)


# --------------------------------------------------------------------------- #
#  Read endpoints                                                              #
# --------------------------------------------------------------------------- #
@app.get("/healthz")
def healthz():
    return {"status": "ok", "version": config.DEEP_VERSION, "build": config.BUILD,
            "single_worker_ok": SINGLE_WORKER_OK}


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(os.path.join(BASE, "index.html"))


@app.get("/api/portfolio")
def api_portfolio():
    s = st.load()
    view = _view(s)
    view["quota"] = _quota(s)
    view["version"] = config.DEEP_VERSION
    return JSONResponse(view)


@app.get("/api/quota")
def api_quota():
    return JSONResponse(_quota(st.load()))


@app.get("/api/persist")
def api_persist():
    """Drive persistence health, shown as a header badge so a silent backup
    failure is visible BEFORE data is lost."""
    return JSONResponse(store_sync.status())


@app.get("/api/watchlist")
def api_watchlist():
    """The names and the last run's rows (D9: shown on load; run only on demand)."""
    s = st.load()
    rows = portfolio.watch_rows(s)
    portfolio.rank_watch(s, list(rows.values()))
    for t, r in rows.items():           # the value-driver picks, as on a holding card
        r["overrides"] = st.overrides_of(s, t)
    return JSONResponse({"names": s.get("watchlist", []),
                         "rows": [rows[t] for t in s.get("watchlist", []) if t in rows]})


@app.get("/api/screen")
def api_screen():
    """GARP screen (D12): moat class x MoS against the MoS its uncertainty asks for,
    for every analysed name. Read-only."""
    s = st.load()
    facts = s.get("facts", {})
    items = []
    for t, v in (s.get("results", {}) or {}).items():
        ff = facts.get(t, {}) or {}
        items.append(screen_mod.item(t, v, ff.get("price"), company=ff.get("company"), sector=ff.get("sector")))
    return JSONResponse({"items": screen_mod.rank(items)})


# --------------------------------------------------------------------------- #
#  Sector scout (display only: no score reads it)                              #
# --------------------------------------------------------------------------- #
@app.get("/api/scout")
def api_scout():
    """The job's status, every industry it can run, and which hold the user's names."""
    from pipeline import scout_job
    s = st.load()
    held = scout_job.holding_industries(s)
    counts = scout_job.all_industries()
    runs = scout_job.status().get("runs") or {}
    names = sorted(set(counts) | set(held))
    return JSONResponse({"status": scout_job.status(), "default": sorted(held),
                         "industries": [{"name": n, "members": counts.get(n), "held": held.get(n, []),
                                         "run": runs.get(n)} for n in names]})


@app.get("/api/scout/view")
def api_scout_view(industry: str):
    from domain import scout
    from pipeline import scout_job
    d = scout_job.load(industry)
    if not d:
        return JSONResponse({"error": "ยังไม่มีข้อมูลของอุตสาหกรรมนี้ กดรันก่อน"}, status_code=404)
    s = st.load()
    book = {t: ((m.get("v2") or {}).get("beta_calc"), (m.get("v2") or {}).get("price_date"))
            for t, m in (s.get("momentum") or {}).items() if (m.get("v2") or {}).get("beta_calc") is not None}
    return JSONResponse(scout.slim(scout.build(d, list(s.get("holdings") or {}), book=book,
                                               defaults=scout_job.industry_defaults(d.get("industry")),
                                               one_offs=scout_job.one_offs())))


@app.post("/api/scout/run")
def api_scout_run(industry: List[str] = Query(default=[])):
    """Queue industries. With none, continue an interrupted queue (the tab's "ทำต่อ"
    button, E89); with none and nothing to continue, 422."""
    from pipeline import scout_job
    if not industry:
        s = scout_job.status()
        if s.get("state") != "interrupted" or not (s.get("queue") or s.get("current")):
            return _invalid("no industry given and no interrupted run to continue")
        return JSONResponse(scout_job.enqueue([]))
    known = set(scout_job.all_industries()) | set(scout_job.holding_industries(st.load()))
    bad = [i for i in industry if i not in known]
    if bad:
        return _invalid("unknown industry: " + ", ".join(bad))
    return JSONResponse(scout_job.enqueue(industry))


@app.get("/api/allocation")
def api_allocation():
    res, _ = allocation.build(st.load())
    return JSONResponse(res)


@app.get("/api/risk")
def api_risk(risk_tolerance_pct: float = 20.0, horizon_years: float = 1.0, enrich: str = "auto"):
    """Risk-desk analysis of the current portfolio. enrich='auto' uses FMP adjusted
    history when quota allows, else free stooq; enrich='free' never spends quota."""
    s = st.load()
    try:
        payload, calls = risk_report.build(
            s, config.FMP_API_KEY, st.fmp_used_today(s), config.QUOTA_CAP,
            risk_tolerance_pct, horizon_years, enrich != "free",
            fetch_fx=yahoo.fetch_fx_series, fetch_window=yahoo.fetch_window_return,
            fetch_factors=french.fetch_factors)
    except Exception as e:      # a bare 500 would crash the frontend's JSON.parse
        log.exception("risk analysis failed")
        return JSONResponse({"status": "error", "snapshot": None,
                             "message": f"Risk analysis failed: {type(e).__name__}: {e}"})
    payload["quota"] = _quota(_commit_fmp_usage())
    return JSONResponse(payload)


# --------------------------------------------------------------------------- #
#  Monthly assumptions (ERP / MARKET_PE). store.load() overlays saved values    #
#  onto config, so the engine, validate band and market overlay read them.     #
# --------------------------------------------------------------------------- #
@app.get("/api/assumptions")
def api_assumptions():
    from domain.engine.deep_v82 import erp_months_old
    a = st.load().get("assumptions") or {}      # load() also applies the override
    return JSONResponse({
        **_assumption_values(),
        "source": {"erp": getattr(config, "ERP_SOURCE", "config-default"),
                   "market_pe": "manual" if a.get("market_pe") else "config-default"},
        "erp_months_old": erp_months_old(),
        "erp_stale": erp_months_old() > config.ERP_STALE_MONTHS,
        "updated": a.get("updated"),
    })


@app.post("/api/assumptions")
def api_set_assumptions(erp_pct: float = None, market_pe: float = None):
    """Save the monthly manual values (Damodaran implied ERP %, S&P trailing P/E)."""
    if erp_pct is None and market_pe is None:
        return _invalid("provide erp_pct and/or market_pe")
    if erp_pct is not None and not (1.0 <= erp_pct <= 10.0):
        return _invalid("erp_pct out of sane band 1-10 (percent, e.g. 4.45)")
    if market_pe is not None and not (5.0 <= market_pe <= 60.0):
        return _invalid("market_pe out of sane band 5-60")
    with st.transaction() as s:
        a = st.set_assumptions(s, erp_pct, market_pe)
    return JSONResponse({
        "ok": True, "assumptions": a, **_assumption_values(),
        "note": "มีผลกับ Ke/WACC/market overlay ทันที — กด Run Fundamental Refresh เพื่อคำนวณ fair value ใหม่ด้วยค่านี้",
    })


# --------------------------------------------------------------------------- #
#  Revenue mix (country risk): where each company earns its revenue             #
# --------------------------------------------------------------------------- #
@app.get("/api/revenue_mix")
def api_revenue_mix():
    """Per holding/watchlist ticker: the mix in force, where it came from (config,
    dashboard, latest 10-K, or the domicile) and the CRP it gave at the last refresh."""
    s = st.load()
    manual = (s.get("assumptions") or {}).get("revenue_mix") or {}
    rows = []
    for t in sorted(set(s.get("holdings") or {}) | set(s.get("watchlist") or [])):
        f = (s.get("facts") or {}).get(t) or {}
        rows.append({"ticker": t, "manual": manual.get(t),
                     "config": (getattr(config, "REVENUE_MIX", {}) or {}).get(t),
                     "crp_pct": round(f["crp"] * 100, 2) if isinstance(f.get("crp"), (int, float)) else None,
                     "basis": f.get("crp_basis")})
    return JSONResponse({"rows": rows})


@app.post("/api/revenue_mix")
def api_set_revenue_mix(ticker: str, mix: str = ""):
    """Save a revenue mix typed as 'US 56, China 20, Western Europe 24'; an empty mix
    clears the ticker's dashboard entry (the 10-K or domicile applies again)."""
    t = st.clean_ticker(ticker)
    if not t:
        return _invalid("invalid ticker")
    parsed = None
    if mix.strip():
        parsed, err = st.parse_revenue_mix(mix)
        if err:
            return _invalid(err)
    with st.transaction() as s:
        st.set_revenue_mix(s, t, parsed)
    return JSONResponse({"ok": True, "ticker": t, "mix": parsed,
                         "note": "มีผลกับ CRP ตอนกด Run Fundamental Refresh ครั้งถัดไป"})


# --------------------------------------------------------------------------- #
#  Per-ticker overrides (review C17): values the user sets on a card             #
# --------------------------------------------------------------------------- #
YOUNG_YEAR_INVALID = "ปีที่ margin ถึงเป้าต้องเป็นปีเต็ม 1–10"


@app.post("/api/override/young_margin_year")
def api_set_young_margin_year(ticker: str, year: str = "", reason: str = ""):
    """Set the young-company DCF's margin-target year for one ticker (a whole year 1-10),
    or clear it with an empty year (year 10, the default, applies again). Kept in the
    store and applied to the facts at every refresh, so a refresh never drops it."""
    from domain.facts import override_value
    t = st.clean_ticker(ticker)
    if not t:
        return _invalid("invalid ticker")
    if year.strip():
        try:
            override_value("young_margin_year", year.strip())
        except ValueError:
            return _invalid(YOUNG_YEAR_INVALID)
    with st.transaction() as s:
        if year.strip():
            entry = st.set_override(s, t, "young_margin_year", year.strip(), reason)
        else:
            st.clear_override(s, t, "young_margin_year")
            entry = None
    return JSONResponse({"ok": True, "ticker": t, "override": entry,
                         "note": "มีผลกับมูลค่าเมื่อกด Run Fundamental Refresh ครั้งถัดไป"})


DRIVER_INVALID = "แหล่งนี้ใช้กับ driver นี้ไม่ได้"


@app.post("/api/override/driver")
def api_set_driver_source(ticker: str, driver: str, source: str = "", reason: str = ""):
    """Pick the source of one FCFF DCF value driver for one ticker (plan step 4): one of
    domain.facts.DRIVER_SOURCES[driver], never a typed number, or clear it with an empty
    source (the rule's default applies again). Kept in the store and applied at every
    refresh, holdings and watchlist alike."""
    from domain.facts import DRIVER_SOURCES, override_value
    t = st.clean_ticker(ticker)
    if not t:
        return _invalid("invalid ticker")
    if driver not in DRIVER_SOURCES:
        return _invalid(DRIVER_INVALID)
    field = "driver_" + driver
    if source.strip():
        try:
            override_value(field, source.strip())
        except ValueError:
            return _invalid(DRIVER_INVALID)
    with st.transaction() as s:
        if source.strip():
            entry = st.set_override(s, t, field, source.strip(), reason)
        else:
            st.clear_override(s, t, field)
            entry = None
    return JSONResponse({"ok": True, "ticker": t, "driver": driver, "override": entry,
                         "note": "มีผลกับมูลค่าเมื่อกด Run Fundamental Refresh ครั้งถัดไป"
                                 " (watchlist: เมื่อกด Run watchlist)"})


# --------------------------------------------------------------------------- #
#  Holdings                                                                    #
# --------------------------------------------------------------------------- #
@app.post("/api/holding")
def api_set_holding(ticker: str, shares: float = None, avg_cost: float = None):
    t = st.clean_ticker(ticker)
    if not t:
        return _invalid("invalid ticker")
    try:                                # user input only: a ValueError from save() is a 500
        st.validate_holding(shares, avg_cost)
    except ValueError as e:
        return _invalid(str(e))
    try:
        with st.transaction() as s:
            st.set_holding(s, t, shares, avg_cost)
    except LedgerError as e:
        return _ledger_conflict(e)
    meta = None
    if t not in s["facts"]:                     # new name: slow fetch OUTSIDE the lock
        meta, s = _fetch_and_commit([t])
    return JSONResponse({"view": _view(s),
                         "quota": _quota(s), "result": meta})


@app.post("/api/cash")
def api_set_cash(usd: float):
    """Uninvested cash (USD): the Risk Desk measures loss and volatility on the whole
    portfolio, invested names plus this cash."""
    try:
        with st.transaction() as s:
            st.set_cash(s, usd)
    except LedgerError as e:
        return _ledger_conflict(e)
    except ValueError as e:
        return _invalid(str(e))
    return JSONResponse({"view": _view(s)})


@app.post("/api/holding/remove")
def api_remove_holding(ticker: str):
    try:
        with st.transaction() as s:
            st.remove_holding(s, ticker)
    except LedgerError as e:
        return _ledger_conflict(e)
    return JSONResponse(_view(s))


# --------------------------------------------------------------------------- #
#  Ledger: every buy, sell, deposit; holdings and cash are derived from it     #
# --------------------------------------------------------------------------- #
class Txn(BaseModel):
    """One ledger transaction (domain/ledger.py names the fields each type needs)."""
    id: Optional[int] = None
    type: str = ""
    date: str = ""
    ticker: Optional[str] = None
    shares: Optional[float] = None
    price: Optional[float] = None
    fee: Optional[float] = None
    amount: Optional[float] = None
    thb: Optional[float] = None
    ratio: Optional[float] = None
    withheld: Optional[float] = None
    mkt_price: Optional[float] = None
    acquired: Optional[str] = None
    note: Optional[str] = None


def _ledger_payload(s, meta=None):
    return {"ledger": perf_pipe.ledger_view(s), "view": _view(s),
            "quota": _quota(s), "result": meta}


@app.get("/api/ledger")
def api_ledger():
    return perf_pipe.ledger_view(st.load())


@app.get("/api/fv-track")
def api_fv_track():
    return perf_pipe.fv_track_view(st.load())


@app.get("/api/signal-track")
def api_signal_track():
    from pipeline import signal_log
    return signal_log.view(st.load())


@app.post("/api/ledger/start")
def api_ledger_start():
    try:
        with st.transaction() as s:
            st.ledger_start(s, ((s.get("market") or {}).get("usdthb") or {}).get("rate"))
    except LedgerError as e:
        return _ledger_conflict(e)
    return _ledger_payload(s)


@app.post("/api/ledger/txn")
def api_ledger_txn(txn: Txn):
    try:
        with st.transaction() as s:
            saved = st.ledger_save(s, txn.model_dump())
    except (LedgerError, ValueError, TypeError) as e:
        return _invalid(str(e))
    meta = None
    t = saved.get("ticker")
    if t and t in s.get("holdings", {}) and t not in s.get("facts", {}):
        meta, s = _fetch_and_commit([t])        # a new name: slow fetch OUTSIDE the lock
    return _ledger_payload(s, meta)


@app.post("/api/ledger/delete")
def api_ledger_delete(id: int):
    try:
        with st.transaction() as s:
            st.ledger_delete(s, id)
    except LedgerError as e:
        return _invalid(str(e))
    return _ledger_payload(s)


@app.post("/api/refresh")
def api_refresh():
    meta, s = _fetch_and_commit(_holding_tickers())
    return {"result": meta, "view": _view(s), "quota": _quota(s)}


@app.post("/api/daily")
def api_daily():
    daily = daily_mod.fetch_daily(_holding_tickers(), config.FMP_API_KEY,
                                  prev_market=st.load().get("market"))
    with st.transaction() as s:
        before = daily_mod.close_dates(s)
        updated = daily_mod.commit_daily(s, daily)
        st.sync_fmp_usage(s)
    view = _view(s)
    view["daily"] = daily_mod.run_summary(before, s, updated)
    return JSONResponse(view)


# --------------------------------------------------------------------------- #
#  Watchlist                                                                   #
# --------------------------------------------------------------------------- #
@app.post("/api/watchlist/add")
def api_watch_add(ticker: str):
    with st.transaction() as s:
        st.add_watch(s, ticker)
    return JSONResponse({"names": s["watchlist"]})


@app.post("/api/watchlist/remove")
def api_watch_remove(ticker: str):
    with st.transaction() as s:
        st.remove_watch(s, ticker)
    return JSONResponse({"names": s["watchlist"]})


@app.post("/api/watchlist/run")
def api_watch_run(ticker: str = None):
    s0 = st.load()
    names = [st.clean_ticker(ticker)] if ticker else list(s0.get("watchlist", []))
    res = watchlist.fetch_watchlist([n for n in names if n], config.FMP_API_KEY,
                                  st.fmp_used_today(s0), config.QUOTA_CAP,
                                  prev=s0.get("watch_cache"), overrides=s0.get("overrides"))
    with st.transaction() as s:
        st.sync_fmp_usage(s)
        st.commit_watch_cache(s, res.pop("cache", {}))
    portfolio.rank_watch(s, res.get("rows") or [])
    for r in res.get("rows") or []:
        r["overrides"] = st.overrides_of(s, r.get("ticker"))
    from sources import fmp
    if fmp.LEDGER.exhausted():
        res["errors"] = list(res.get("errors") or []) + [
            "FMP เกินโควตาวันนี้ — ช่องที่มาจาก FMP ใช้ Yahoo/ข้อมูลรอบก่อนแทน"]
    res["names"] = s.get("watchlist", [])
    res["quota"] = _quota(s)
    return JSONResponse(res)


@app.post("/api/watchlist/promote")
def api_watch_promote(ticker: str, shares: float = None, avg_cost: float = None):
    """Move a watchlist ticker into the portfolio."""
    t = st.clean_ticker(ticker)
    if not t:
        return _invalid("invalid ticker")
    try:
        with st.transaction() as s:
            if st.ledger_active(s):             # a promotion is a purchase on the ledger
                if not shares or not avg_cost:
                    raise LedgerError("ใส่จำนวนหุ้นและราคาที่ซื้อ (บันทึกเป็น BUY วันนี้)")
                st.ledger_save(s, {"type": "BUY", "date": st.today(), "ticker": t,
                                   "shares": shares, "price": avg_cost})
            else:
                st.set_holding(s, t, shares, avg_cost)
            st.remove_watch(s, t)
    except LedgerError as e:
        return _ledger_conflict(e)
    meta, s = _fetch_and_commit([t])
    return {"view": _view(s), "names": s.get("watchlist", []),
            "quota": _quota(s), "result": meta}


# --------------------------------------------------------------------------- #
#  What-if allocation                                                          #
# --------------------------------------------------------------------------- #
class WhatIfBuy(BaseModel):
    """One what-if purchase. Pydantic turns a non-numeric amount into a 422."""
    ticker: str = ""
    amount: Optional[float] = None


@app.post("/api/allocation/whatif")
def api_whatif(items: List[WhatIfBuy], risk_tolerance_pct: float = 20.0, horizon_years: float = 1.0):
    body = [{"ticker": i.ticker, "amount": i.amount} for i in items]
    s = st.load()
    res, calls = allocation.build(s, body, config.FMP_API_KEY)  # may hit FMP: no lock
    try:                                   # S2: the risk the buys ADD, at market value
        res["risk"] = (risk_report.whatif(s, res["added"], risk_tolerance_pct, horizon_years)
                       if res.get("added") else None)
    except Exception as e:
        log.exception("what-if risk failed")
        res["risk"] = {"error": f"{type(e).__name__}: {e}"}
    res["quota"] = _quota(_commit_fmp_usage())
    return JSONResponse(res)
