"""
Configuration for the DEEP portfolio app. Secrets come from the environment only:
    Windows PowerShell:  $env:FMP_API_KEY="your_key_here"
    macOS / Linux:       export FMP_API_KEY=your_key_here

Deployment/auth env vars (APP_TOKEN, RENDER, WEB_CONCURRENCY, ...) are read by app.py
and Drive credentials (GDRIVE_*) by sources/gdrive_store.py, at import time there.
"""
import os

# --- data-source keys and endpoints ------------------------------------------
FMP_API_KEY = os.environ.get("FMP_API_KEY", "")
FMP_BASE = "https://financialmodelingprep.com/stable"     # stable endpoints (?symbol=)
FMP_LEGACY = "https://financialmodelingprep.com/api/v3"   # fallback path style
QUOTA_CAP = 250            # FMP free-tier daily call budget (single source of truth)
# Calls kept back below the cap on every FMP path: FMP also counts requests our
# counter never records (one that failed after it reached FMP).
QUOTA_RESERVE = 1

# Optional consensus cross-check sources; without a key the source is skipped.
#   Finnhub:        free 60 req/min  -- EPS surprise history
#   Alpha Vantage:  free 25 req/day  -- historical quarterly EPS surprise
FINNHUB_API_KEY = os.environ.get("FINNHUB_API_KEY", "")
ALPHAVANTAGE_API_KEY = os.environ.get("ALPHAVANTAGE_API_KEY", "")

# SEC fair-access requires a contact in the User-Agent; keep the address out of git.
SEC_CONTACT_EMAIL = os.environ.get("SEC_CONTACT_EMAIL", "your-email@example.com")
SEC_USER_AGENT = f"PortfolioDeepApp {SEC_CONTACT_EMAIL}"

# --- engine -------------------------------------------------------------------
DEEP_VERSION = "8.2"         # active DEEP framework version; change this ONE line to swap engines

# Equity risk premium (Damodaran implied, US). No free live feed, so it is refreshed
# by hand; the engine and the validate sanity band both read it from here (a value
# saved from the dashboard overrides it at runtime, see store._apply_assumptions).
# The ifa-stock-analysis skill takes the ERP as a run input (skill/.../scripts/value.py).
ERP = 0.0420                 # decimal, not percent (Damodaran implied, 1 Oct 2026)
ERP_AS_OF = "2026-10"        # year-month this ERP was last set
# Where the ERP in force came from: "config-default", "manual" (dashboard form) or
# "damodaran-live" (read off his home page by sources/damodaran.fetch_implied_erp).
ERP_SOURCE = "config-default"
ERP_STALE_MONTHS = 3         # flag the ERP as stale once it is older than this

# --- paths and caches -----------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")          # SEC companyfacts + CIK map cache
FIXTURE_DIR = os.path.join(BASE_DIR, "tests", "fixtures")

# SEC fair-access: stay well under 10 req/s and cache filings (they change quarterly)
SEC_MIN_INTERVAL = 0.15      # seconds between SEC requests (~6-7/s)
SEC_CACHE_TTL_HOURS = 12     # re-use cached companyfacts within this window
PRICE_CACHE_TTL_HOURS = 18   # R4: re-use the long (2y) price series within a trading day

# --- reference data ---------------------------------------------------------------
# Core 12 (ticker -> SEC CIK) — used for SEC cross-check
CIKS = {
    "NVDA": "0001045810", "MSFT": "0000789019", "AVGO": "0001730168", "TSM": "0001046179",
    "GOOGL": "0001652044", "ORCL": "0001341439", "MELI": "0001099590", "ABBV": "0001551152",
    "TMDX": "0001756262", "LLY": "0000059478", "TSLA": "0001318605", "NVO": "0000353278",
}

# Tickers used to validate the data layer in Phase 1 (the ones that broke v1).
PROBE_TICKERS = ["AVGO", "ABBV", "ORCL", "NVO", "MSFT"]

# Known-good reference values (from multi-source cross-check) to sanity-check the
# probe output. Ranges, not exact, because TTM windows shift with the date.
KNOWN_GOOD = {
    "AVGO": {"net_income_ttm_bn": (20, 28), "revenue_ttm_bn": (60, 72), "note": "v1 wrongly got 2.99B; tag switched to ProfitLoss"},
    "ORCL": {"revenue_ttm_bn": (54, 72), "note": "v1 wrongly got 161B; TTM grows past FY2025 57.4B"},
    "ABBV": {"net_income_ttm_bn": (3, 6), "note": "GAAP genuinely low (amortization); adjusted ~$10 EPS"},
    "MSFT": {"revenue_ttm_bn": (290, 340), "note": "v1 was correct ~312B"},
    "NVO":  {"note": "reports in DKK -> convert to USD in normalize"},
}

# --- Damodaran S6: trading costs & taxes are a real drag on net returns -------
# ASSUMPTIONS (no live feed; set here like ERP). Anything derived from these is
# labelled net-of-cost/tax in the UI, with the gross shown alongside.
# Investor taxes, for a Thai tax resident holding US stocks. The US does not tax a
# non-resident's gains on US shares; Thailand taxes foreign gains only when they are
# remitted (progressive 0-35%, Revenue Dept. order Por.161/2566). The owner keeps gains
# abroad, so 0. Set the top marginal rate here if gains are brought into Thailand.
CAPGAINS_TAX_RATE = 0.0      # tax on realized gains (0 = gains stay abroad)
DIVIDEND_WITHHOLDING = 0.15  # US withholding on dividends, US-Thailand treaty rate (W-8BEN)
TRADING_COST_BPS = 20        # round-trip trading cost in bps (bid-ask + impact); 20 = 0.20%

# The most a moat may earn over its cost of capital FOREVER (terminal ROIC - stable WACC,
# decimal), by moat class. None = no cap beyond the industry rule. Decision 2026-12-24: the
# number is the median tools/moat_durability.py measures on every US filer (return on new
# capital less WACC, years 8-10 after the class was earned, floor 0), never a guess.
# Run of 2026-12-26 on 5,438 companies: wide +1.8% (90% -0.3% to +5.2%, 209 companies),
# narrow -0.1% (-1.1% to +1.1%, 349). One decade; over half the cases have no reading.
MOAT_EXCESS_CAP = {"wide": 0.018, "narrow": 0.0}

# --- Damodaran S32/33: market-valuation overlay (manual, refresh monthly like ERP)
# S&P 500 trailing P/E; no free API, update from multpl.com / Damodaran monthly.
# Overridden at runtime by a dashboard-saved value, like ERP.
MARKET_PE = 25.1
MARKET_PE_AS_OF = "2026-06"

# --- Damodaran S3 (bonds) + S38-41 (alternatives): multi-asset-class support ---
# Map ticker -> asset class so the risk engine treats bonds/gold/crypto correctly
# (default "equity"). Crypto/collectibles have NO cash flow -> PRICING plays (S40-41);
# the UI labels them so and caps their weight.
ASSET_CLASS_MAP = {
    "TLT": "bond", "IEF": "bond", "SHY": "bond", "AGG": "bond", "BND": "bond",
    "LQD": "bond", "TIP": "bond", "GOVT": "bond",
    "GLD": "gold", "IAU": "gold",
    "BTC-USD": "crypto", "ETH-USD": "crypto", "IBIT": "crypto",
}
# Effective-duration proxy (years) for bond ETFs (S3); empirical value (price vs
# ^TNX) overrides when computable. [JUDG-PROXY]
DURATION_PROXY = {
    "SHY": 1.9, "IEF": 7.5, "TLT": 16.5, "AGG": 6.0, "BND": 6.0,
    "LQD": 8.5, "TIP": 7.0, "GOVT": 6.0,
}
# Annual vol proxy by asset class (decimals) when price history is thin.
CLASS_PROXY_VOL = {"equity": 0.18, "bond": 0.06, "gold": 0.15, "crypto": 0.70,
                   "collectible": 0.30, "cash": 0.01}
# P1-11 (S40-41): assets with NO cash flow (crypto/collectible) are PRICING plays —
# harder single-position weight cap than ordinary equities (position_sizing).
PRICING_ASSET_CAP = 0.05
# Most of the whole portfolio one FMP sector may hold (equities with a known sector).
# Above it every name in the sector is trimmed pro rata and none may be added to.
SECTOR_CAP = 0.40

# Where a company earns its revenue, for its country risk premium (sources/
# country_risk.py). Markets are country names, ISO-2 codes or a region from
# country_risk.REGIONS; weights need not sum to 1. A company missing here is priced
# on its FMP domicile instead, so add one only when its revenue sits mostly OUTSIDE
# its home country. Edit freely: each line cites the filing it came from.
REVENUE_MIX = {
    # MercadoLibre FY2025 10-K, net revenues by country ($m): Brazil 15,201,
    # Mexico 6,475, Argentina 5,962, other countries 1,255 (total 28,893)
    "MELI": {"Brazil": 15201, "Mexico": 6475, "Argentina": 5962, "Latin America": 1255},
    # Novo Nordisk Annual Report 2025, sales by region (DKKm): US 173,166, EUCAN 66,091,
    # Emerging Markets 30,436, APAC 20,713, Region China 18,658 (total 309,064)
    "NVO": {"United States": 173166, "Western Europe": 66091, "Emerging Markets": 30436,
            "Asia Pacific": 20713, "China": 18658},
    # TSMC: ~70% of revenue is billed to North American customers, but the risk that
    # matters is where the fabs are. Judgment call (Damodaran allows an operations-
    # based weighting): Taiwan 100%. Replace with a revenue mix to price it the other way.
    "TSM": {"Taiwan": 1.0},
}
# Mixes typed on the dashboard (Assumptions -> Revenue mix) are stored in the store and
# overlaid here at load; a ticker in REVENUE_MIX above wins over them. Any US filer
# without either gets its split from its latest 10-K on Fundamental Refresh.
REVENUE_MIX_MANUAL = {}
# A company running several businesses gets Damodaran's bottom-up treatment: its
# industry beta, margin, sales-to-capital and terminal ROIC are the revenue-weighted
# average of its businesses' industries (names exactly as in Damodaran's tables).
# Its largest business is its industry for everything else (e.g. the model choice).
INDUSTRY_MIX = {
    # MercadoLibre FY2025 release (2026-02-24): commerce $16.3B, fintech $12.6B
    "MELI": {"Retail (General)": 16.3, "Financial Svcs. (Non-bank & Insurance)": 12.6},
}

# Build stamp — bump together with DASH_BUILD in static/js/app.js (frontend/deploy guard).
BUILD = "2026-12-31a"

# --- data sources (2026-11-29) --------------------------------------------------------
# Consensus import: a Claude scheduled task writes Bigdata.com consensus to
# consensus_import.json in the store's Drive folder (docs/consensus_import_schema.md).
# On unless CONSENSUS_IMPORT=0; it does nothing until the file exists. FMP stays the
# primary source: the file fills a ticker only when FMP has no estimates for it.
CONSENSUS_IMPORT_ENABLED = os.environ.get("CONSENSUS_IMPORT", "1") != "0"
CONSENSUS_IMPORT_NAME = "consensus_import.json"
CONSENSUS_IMPORT_PATH = os.path.join(CACHE_DIR, CONSENSUS_IMPORT_NAME)
CONSENSUS_IMPORT_MAX_AGE_DAYS = 30   # as lastgood; the card says so past 9 days (consensus_import.FRESH_DAYS)
# D36: Bigdata.com filed-statement history, written by the same weekly task; a cross-check
# on SEC and a filler for what SEC lacks (sources/fundamentals_import.py)
FUNDAMENTALS_IMPORT_ENABLED = os.environ.get("FUNDAMENTALS_IMPORT", "1") != "0"
FUNDAMENTALS_IMPORT_NAME = "fundamentals_import.json"
FUNDAMENTALS_IMPORT_PATH = os.path.join(CACHE_DIR, FUNDAMENTALS_IMPORT_NAME)
QUARTERLY_IMPORT_ENABLED = os.environ.get("QUARTERLY_IMPORT", "1") != "0"
QUARTERLY_IMPORT_NAME = "quarterly_import.json"
QUARTERLY_IMPORT_PATH = os.path.join(CACHE_DIR, QUARTERLY_IMPORT_NAME)
# the same quarters from Webull, written by tools/webull_sync.py on the user's PC
WEBULL_QUARTERLY_NAME = "webull_quarterly.json"
WEBULL_QUARTERLY_PATH = os.path.join(CACHE_DIR, WEBULL_QUARTERLY_NAME)
# Yahoo's estimates read by the same script, for a refresh Yahoo refuses (sources/yahoo_import.py)
YAHOO_IMPORT_NAME = "yahoo_consensus.json"
YAHOO_IMPORT_PATH = os.path.join(CACHE_DIR, YAHOO_IMPORT_NAME)
# FMP plan refusals (402) are remembered 7 days per endpoint and ticker, keyed to a hash
# of FMP_API_KEY + FMP_PLAN: a new key, or a new FMP_PLAN value after an upgrade on the
# same key, starts with no refusals. FMP_REFUSAL_CACHE=0 turns the cache off.
FMP_PLAN = os.environ.get("FMP_PLAN", "")
FMP_REFUSAL_CACHE = os.environ.get("FMP_REFUSAL_CACHE", "1") != "0"
# Yahoo quoteSummary through curl_cffi's Chrome TLS fingerprint. Off unless
# YAHOO_IMPERSONATE=1; without the package installed it falls back to requests.
YAHOO_IMPERSONATE = os.environ.get("YAHOO_IMPERSONATE", "") == "1"
# Stooq has required an API key since March 2026 (docs/data_sources.md); no key, no call.
STOOQ_API_KEY = os.environ.get("STOOQ_API_KEY", "")
