"""
Stooq source adapter — free daily OHLCV. Used as a price/momentum FALLBACK when Yahoo
is blocked (Yahoo often empties responses from datacenter IPs).

Since March 2026 Stooq answers the CSV endpoint with an HTML page unless the request
carries `apikey=<key>` (pandas-datareader issue #1012). The key comes from
https://stooq.com/q/d/?s=spy.us&get_apikey (a captcha, then the key is in the CSV
download link on that page) and is read from STOOQ_API_KEY. Without one, Stooq is
skipped with KEY_MISSING instead of failing on an HTML body.

Fetch (network) is separated from parse (pure) so the CSV parser is unit-testable
offline. Stooq CSV endpoint:

    https://stooq.com/q/d/l/?s=<symbol>&i=d

US tickers take a '.us' suffix (e.g. nvda.us). Response columns (ascending date):
    Date,Open,High,Low,Close,Volume
An unknown symbol returns the body 'N/D' (no header) -> empty series, never raises.
"""
import io
import csv

import config

_UA = {"User-Agent": "Mozilla/5.0"}
URL = "https://stooq.com/q/d/l/"
KEY_MISSING = "Stooq ต้องใช้ API key (ตั้ง STOOQ_API_KEY)"
HTML_ANSWER = "Stooq ตอบเป็นหน้า HTML แทน CSV (API key ไม่ถูกต้องหรือหมดอายุ?)"


class StooqUnavailable(RuntimeError):
    """Stooq was not asked (no key) or did not answer with CSV. The message never
    carries the request URL, which holds the key."""


def status():
    """None when a key is set, else the reason Stooq is skipped."""
    return None if config.STOOQ_API_KEY else KEY_MISSING


def to_symbol(ticker):
    """US ticker -> Stooq symbol: lower-case + '.us'; a class dot becomes a dash
    (BRK.B -> brk-b.us)."""
    t = (ticker or "").strip().lower()
    if not t:
        return ""
    if t.endswith(".us"):
        return t
    if "." in t:
        t = t.replace(".", "-")
    return f"{t}.us"


def parse_csv(text):
    """Stooq daily CSV -> {closes, volumes, dates} ascending by date. Rows with a
    missing/`N/D` close or volume are skipped. Bad/unknown-symbol bodies (no
    header) yield empty series."""
    closes, vols, dates = [], [], []
    if not text or "Date" not in text.split("\n", 1)[0]:
        return {"closes": closes, "volumes": vols, "dates": dates}
    for row in csv.DictReader(io.StringIO(text)):
        c, v = row.get("Close"), row.get("Volume")
        if c in (None, "", "N/D") or v in (None, "", "N/D"):
            continue
        try:
            close, vol = float(c), float(v)
        except (TypeError, ValueError):
            continue
        closes.append(close)
        vols.append(vol)
        dates.append(row.get("Date"))
    return {"closes": closes, "volumes": vols, "dates": dates}


def fetch_chart(ticker, requests_mod=None, timeout=15):
    """Daily closes+volumes+dates from Stooq (oldest -> newest). Raises
    StooqUnavailable with no key, on an HTTP error or an HTML answer; returns
    possibly-empty series for an unknown symbol."""
    if not config.STOOQ_API_KEY:
        raise StooqUnavailable(KEY_MISSING)
    import requests as _r
    requests_mod = requests_mod or _r
    sym = to_symbol(ticker)
    try:
        r = requests_mod.get(URL, params={"s": sym, "i": "d", "apikey": config.STOOQ_API_KEY},
                             headers=_UA, timeout=timeout)
    except Exception as e:
        raise StooqUnavailable(f"Stooq request failed: {type(e).__name__}") from None
    if r.status_code != 200:
        raise StooqUnavailable(f"Stooq HTTP {r.status_code}")
    if (r.text or "").lstrip().startswith("<"):
        raise StooqUnavailable(HTML_ANSWER)
    return parse_csv(r.text)
