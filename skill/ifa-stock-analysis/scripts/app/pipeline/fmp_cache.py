"""
FMP answers kept on disk, and mirrored to Drive like the risk cache, so a refresh
re-buys a ticker's statements, estimates and profile only when they can have changed.

One rule per kind (RULES). A statement-bound kind also expires the moment SEC lists a
10-Q / 10-K / 20-F / 40-F filed on or after the day the answer was fetched: FMP's
statements can only be as new as the last filing, so a filing the cache has not seen
means the cache may be one quarter behind. The newest filing date comes from the SEC
documents the refresh already read (sources.sec_gap.newest_filing), so this check
sends nothing to SEC.

Every lookup returns a Use, which says where the data came from in one line for the
ticker's provenance: "live", "cache <day>" or "refetched: <why>".
"""
import json
import logging
import os
import threading
import time
from dataclasses import dataclass

import config

log = logging.getLogger("portfolio.fmp_cache")

REMOTE_NAME = "fmp_cache.json"


@dataclass(frozen=True)
class Rule:
    ttl_days: int
    filing_bound: bool


RULES = {
    "profile": Rule(30, False),
    "statements": Rule(7, True),       # fmp.fetch: income / balance / cash flow / key metrics
    "estimates": Rule(7, True),        # analyst-estimates, annual
}


@dataclass(frozen=True)
class Use:
    data: object
    source: str            # one provenance line
    hit: bool


def _day(epoch):
    return time.strftime("%Y-%m-%d", time.localtime(epoch))


def stale_reason(entry, rule, newest_filed, now):
    """Why a cached entry may not be served (None = it may)."""
    age = now - entry.get("at", 0)
    if age >= rule.ttl_days * 86400:
        return f"cache {_day(entry.get('at', 0))} older than {rule.ttl_days} days"
    if rule.filing_bound and newest_filed and newest_filed >= _day(entry.get("at", 0)):
        return f"SEC filing {newest_filed} on/after cache {_day(entry.get('at', 0))}"
    return None


class FmpCache:
    def __init__(self, path, remote_name=REMOTE_NAME):
        self.path, self.remote_name = path, remote_name
        self._lock = threading.Lock()
        self._entries = None

    def _load(self):
        """Disk, merged once per process with the Drive copy (newest entry wins)."""
        if self._entries is not None:
            return self._entries
        try:
            with open(self.path, encoding="utf-8") as fh:
                self._entries = json.load(fh).get("entries") or {}
        except (OSError, ValueError):
            self._entries = {}
        try:
            from sources import gdrive_store
            remote = gdrive_store.drive_pull_json(self.remote_name) or {}
        except Exception:
            remote = {}
        for k, e in (remote.get("entries") or {}).items():
            if e.get("at", 0) > self._entries.get(k, {}).get("at", 0):
                self._entries[k] = e
        return self._entries

    def _save(self, now):
        keep = max(r.ttl_days for r in RULES.values()) * 86400
        self._entries = {k: e for k, e in self._entries.items() if now - e.get("at", 0) < keep}
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"entries": self._entries}, fh)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("FMP cache not written: %s", e)
            return
        try:
            import store_sync
            store_sync.schedule_push_named(self.path, self.remote_name)
        except Exception:
            pass

    def get(self, kind, ticker, fetch, ok, newest_filed=None, now=None):
        """Use for `kind` of `ticker`: the cached answer while RULES[kind] allows it,
        else `fetch()`, stored when `ok(answer)`. A failed refetch never falls back to
        the expired entry: an expired statement is exactly what this guards against."""
        rule, now = RULES[kind], time.time() if now is None else now
        key = f"{kind}:{ticker}"
        with self._lock:
            entry = self._load().get(key)
        why = stale_reason(entry, rule, newest_filed, now) if entry else "no cache"
        if entry and why is None:
            filing = f", newest SEC filing {newest_filed}" if rule.filing_bound and newest_filed else ""
            return Use(entry["data"], f"cache {_day(entry['at'])}{filing}", True)
        data = fetch()
        if ok(data):
            with self._lock:
                self._load()[key] = {"at": now, "data": data}
                self._save(now)
        return Use(data, "live" if why == "no cache" else f"refetched: {why}", False)


CACHE = FmpCache(os.path.join(config.CACHE_DIR, "fmp_cache.json"))


# --------------------------------------------------------------------------- #
#  Plan refusals                                                               #
# --------------------------------------------------------------------------- #
REFUSAL_TTL_DAYS = 7
REFUSALS_REMOTE_NAME = "fmp_refusals.json"


def _today(epoch):
    return time.strftime("%Y-%m-%d", time.localtime(epoch))


class Refusals:
    """FMP's "your plan does not cover this" answers (402), per (endpoint, ticker), for
    REFUSAL_TTL_DAYS. The free plan refuses analyst-estimates for every symbol outside
    its sample list, and the 7-day estimates cache stored only answers with rows, so each
    refusal was bought again on every refresh (live 2026-11-21: 250/250).

    Every entry carries the key id it was refused under (a hash of the API key and
    FMP_PLAN), so a new key or plan starts clean. Once a day per endpoint one refused
    call is let through as a probe: a 200 there means the plan changed, and every
    refusal for that endpoint is dropped. Mirrored to Drive like the FMP cache, because
    Render's disk does not survive a restart."""

    def __init__(self, path, remote_name=REFUSALS_REMOTE_NAME, clock=time.time):
        self._store = FmpCache(path, remote_name)
        self.clock = clock

    def _entries(self):
        return self._store._load()

    def _live(self, key_id, now):
        """{(endpoint, ticker): entry} under `key_id` and inside the TTL."""
        out = {}
        for k, e in self._entries().items():
            if not k.startswith("refusal|"):
                continue
            _, ep, t = k.split("|", 2)
            d = e.get("data") or {}
            if d.get("key_id") == key_id and now - e.get("at", 0) < REFUSAL_TTL_DAYS * 86400:
                out[(ep, t)] = dict(d, at=e.get("at", 0), endpoint=ep, ticker=t)
        return out

    def blocks(self, key_id, endpoint, ticker):
        """True when this call is a known refusal and is not today's probe."""
        now = self.clock()
        with self._store._lock:
            live = self._live(key_id, now)
            if (endpoint, ticker) not in live:
                return False
            today = _today(now)
            probe = f"probe|{endpoint}|{key_id}"
            if self._entries().get(probe, {}).get("data") != today:
                self._entries()[probe] = {"at": now, "data": today}
                self._store._save(now)
                return False
            return True

    def record(self, key_id, endpoint, ticker, status, reason):
        now = self.clock()
        with self._store._lock:
            self._entries()[f"refusal|{endpoint}|{ticker}"] = {
                "at": now, "data": {"key_id": key_id, "status": status, "reason": reason}}
            self._entries()[f"probe|{endpoint}|{key_id}"] = {"at": now, "data": _today(now)}
            self._store._save(now)

    def answered(self, key_id, endpoint, ticker):
        """A 200 for a call refused before: the plan now covers the endpoint."""
        now = self.clock()
        with self._store._lock:
            if (endpoint, ticker) not in self._live(key_id, now):
                return
            for k in [k for k in self._entries() if k.startswith(f"refusal|{endpoint}|")]:
                del self._entries()[k]
            self._store._save(now)

    def for_ticker(self, key_id, ticker):
        """Live refusals of `ticker`, each with endpoint, status, reason and until."""
        now = self.clock()
        with self._store._lock:
            rows = [e for (_ep, t), e in self._live(key_id, now).items() if t == ticker]
        for e in rows:
            e["until"] = _today(e["at"] + REFUSAL_TTL_DAYS * 86400)
        return sorted(rows, key=lambda e: e["endpoint"])

    def count(self, key_id):
        with self._store._lock:
            return len(self._live(key_id, self.clock()))


REFUSALS = Refusals(os.path.join(config.CACHE_DIR, "fmp_refusals.json"))
