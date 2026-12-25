"""test_cache_sync — Drive-shared risk cache (build 2026-07-19b):
the local machine pays the FMP quota once and mirrors risk_cache.json to
Drive; another instance (Render) MERGES the shared cache instead of
re-fetching. Offline — gdrive + fetcher + push hook are monkeypatched."""
import datetime as dt
import os
import sys
import json
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import prices
from sources import gdrive_store
import store_sync


def _entry(n=80):
    return {"returns": [0.001] * n, "vol": 0.1, "source": "fmp",
            "as_of": "2026-07-17", "n": n}


class _Env:
    """Monkeypatch drive pull / push hook / fetcher; restore on exit."""

    def __init__(self, td, remote):
        self.td, self.remote, self.pushes, self.fetches = td, remote, [], []

    def __enter__(self):
        self._orig = (prices.RISK_CACHE_PATH, prices._fetch_one,
                      prices._last_remote_pull, gdrive_store.drive_pull_json,
                      store_sync.schedule_push_named, prices._remote_cache)
        prices._remote_cache = {}
        prices.RISK_CACHE_PATH = os.path.join(self.td, "risk_cache.json")
        prices._last_remote_pull = 0.0
        gdrive_store.drive_pull_json = lambda name: self.remote

        def dead_fetch(t, key, may, days):
            self.fetches.append(t)
            return None, "proxy", False
        prices._fetch_one = dead_fetch
        store_sync.schedule_push_named = lambda p, n: self.pushes.append(n)
        return self

    def __exit__(self, *a):
        (prices.RISK_CACHE_PATH, prices._fetch_one, prices._last_remote_pull,
         gdrive_store.drive_pull_json, store_sync.schedule_push_named,
         prices._remote_cache) = self._orig


def test_remote_merge_and_push():
    tks = ["AAA", "BBB"]
    remote = {"key": prices.holdings_key(tks), "data": {"AAA": _entry()}}
    with tempfile.TemporaryDirectory() as td, _Env(td, remote) as env:
        d, calls, meta = prices.fetch_returns(tks)
        assert d["AAA"]["n"] == 80, "must come from the Drive-shared cache"
        assert d["BBB"]["n"] == 0            # network dead
        assert calls == 0
        assert meta.get("drive_cache_merged") == 1, meta
        assert env.pushes == ["risk_cache.json"], "good data -> mirrored back"
        saved = json.load(open(prices.RISK_CACHE_PATH))
        assert "AAA" in saved["data"] and "BBB" not in saved["data"]
    print("remote merge + push OK")


def test_remote_copy_from_long_ago_is_ignored():
    tks = ["AAA", "BBB"]
    remote = {"key": "2020-01-01:deadbeef0000", "data": {"AAA": _entry()}}
    with tempfile.TemporaryDirectory() as td, _Env(td, remote) as env:
        d, calls, meta = prices.fetch_returns(tks)
        assert d["AAA"]["n"] == 0            # stale remote day must be IGNORED
        assert meta.get("drive_cache_merged") in (0, None)
        assert env.pushes == [], "nothing good -> must NOT overwrite remote"
    print("remote copy from long ago ignored OK")


def _days_ago(n):
    return (dt.date.today() - dt.timedelta(days=n)).isoformat()


def test_an_outage_uses_the_last_measured_series_not_an_assumed_vol():
    """2026-12-24: with every price source down, a two-day-old cache of the whole book was
    skipped (another day's key), replaced on disk by an empty one, and the Risk Desk ran on
    assumed vols (14.4% for a measured 20.5%). From the disk, or from Drive after a Render
    restart wiped the disk."""
    old = {"key": "2020-01-01:deadbeef0000",
           "data": {"AAA": dict(_entry(), as_of=_days_ago(2)), "BBB": dict(_entry(90), as_of=_days_ago(2))}}
    for where in ("disk", "drive"):
        with tempfile.TemporaryDirectory() as td, _Env(td, old if where == "drive" else None) as env:
            if where == "disk":
                with open(prices.RISK_CACHE_PATH, "w") as fh:
                    json.dump(old, fh)
            d, _calls, meta = prices.fetch_returns(["AAA", "BBB", "CCC"])
            assert (d["AAA"]["n"], d["BBB"]["n"], d["CCC"]["n"]) == (80, 90, 0), (where, d)
            assert d["AAA"]["source"] == prices.LAST_GOOD_SOURCE and d["CCC"]["source"] == "proxy"
            assert meta["last_good"] == {"AAA": _days_ago(2), "BBB": _days_ago(2)}, meta
            assert env.fetches == ["AAA", "BBB", "CCC"], "every source is still tried first"
            assert env.pushes == [], "nothing new: Drive keeps its copy"
            if where == "disk":
                assert json.load(open(prices.RISK_CACHE_PATH)) == old, "an outage must not empty the cache"
    print("outage falls back to the last measured series OK")


def test_a_partial_day_keeps_the_others_last_good_and_retries_them():
    tks, closes = ["AAA", "BBB"], {"closes": [100.0 + i % 3 for i in range(70)]}
    old = {"key": "2020-01-01:deadbeef0000", "data": {t: dict(_entry(), as_of=_days_ago(3)) for t in tks}}
    with tempfile.TemporaryDirectory() as td, _Env(td, None) as env:
        with open(prices.RISK_CACHE_PATH, "w") as fh:
            json.dump(old, fh)

        def only_aaa(t, key, may, days):
            env.fetches.append(t)
            return (closes, "yahoo", False) if t == "AAA" else (None, "proxy", False)
        prices._fetch_one = only_aaa
        for _run in range(2):
            d, _calls, meta = prices.fetch_returns(tks)
            assert d["AAA"]["source"] == "yahoo" and d["BBB"]["source"] == prices.LAST_GOOD_SOURCE, d
            assert list(meta["last_good"]) == ["BBB"], meta
        assert env.fetches == ["AAA", "BBB", "BBB"], "today's good one is served, the other retried"
        saved = json.load(open(prices.RISK_CACHE_PATH))
        assert list(saved["data"]) == ["AAA"] and list(saved["last_good"]) == ["BBB"], saved.keys()
    print("partial day keeps last good + retries OK")


def test_an_old_price_cache_series_never_beats_a_newer_one_or_passes_as_todays():
    """Independent check 2026-12-25: with every source down, a price-cache series from
    October was served over a risk-cache one from the day before yesterday, with no banner,
    and saved as today's."""
    closes = {"closes": [100.0 + i % 3 for i in range(70)], "dates": None}
    for old_days, expect in ((60, "risk"), (2, "price")):
        day0 = dt.date.fromisoformat(_days_ago(old_days))
        series = dict(closes, dates=[(day0 - dt.timedelta(days=69 - i)).isoformat() for i in range(70)])
        cached = {"key": "x", "data": {"AAA": dict(_entry(), as_of=_days_ago(4))}}
        with tempfile.TemporaryDirectory() as td, _Env(td, None):
            with open(prices.RISK_CACHE_PATH, "w") as fh:
                json.dump(cached, fh)
            prices._fetch_one = lambda t, key, may, days: (series, prices.STALE_TIER, False)
            d, _calls, meta = prices.fetch_returns(["AAA", "BBB"])
            want = _days_ago(4 if expect == "risk" else 2)
            assert d["AAA"]["as_of"] == want, (expect, d["AAA"]["as_of"])
            assert meta["last_good"] == {"AAA": want, "BBB": _days_ago(old_days)}, meta
            assert json.load(open(prices.RISK_CACHE_PATH)) == cached, "nothing fresh: the cache stays"
    print("old price-cache series is a last-good one OK")


def test_a_series_past_the_age_limit_is_not_used():
    old = {"key": "x", "data": {"AAA": dict(_entry(), as_of=_days_ago(prices.LAST_GOOD_MAX_DAYS + 1))}}
    with tempfile.TemporaryDirectory() as td, _Env(td, old):
        d, _calls, meta = prices.fetch_returns(["AAA"])
        assert d["AAA"]["source"] == "proxy" and "last_good" not in meta, (d, meta)
    print("age limit OK")


def test_drive_full_hit_no_fetch():
    tks = ["AAA", "BBB"]
    remote = {"key": prices.holdings_key(tks),
              "data": {"AAA": _entry(), "BBB": _entry(90)}}
    with tempfile.TemporaryDirectory() as td, _Env(td, remote) as env:
        d, calls, meta = prices.fetch_returns(tks)
        assert d["AAA"]["n"] == 80 and d["BBB"]["n"] == 90
        assert calls == 0 and env.fetches == [], "full drive hit -> zero fetches"
        assert meta["cache"] == "drive-hit", meta
    print("drive full-hit OK")


def test_disabled_env_noops():
    """FORCE-disable Drive during this test — the machine running the suite may
    have real GDRIVE_* creds (the fix for the leak found 2026-07-20: the old
    version silently hit the real Drive API and would break once
    risk_cache.json exists remotely)."""
    env_keys = ("GDRIVE_SA_JSON", "GDRIVE_FOLDER_ID", "GDRIVE_OAUTH_CLIENT_ID",
                "GDRIVE_OAUTH_CLIENT_SECRET", "GDRIVE_OAUTH_REFRESH_TOKEN")
    saved = {k: os.environ.pop(k, None) for k in env_keys}
    orig = (gdrive_store._enabled, gdrive_store._service, gdrive_store._ids)
    gdrive_store._enabled = gdrive_store._service = None
    gdrive_store._ids = {}
    try:
        assert gdrive_store.enabled() is False
        assert gdrive_store.drive_pull_json("risk_cache.json") is None
        assert gdrive_store.drive_push_json("risk_cache.json", "/tmp/x.json") is False
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v
        (gdrive_store._enabled, gdrive_store._service, gdrive_store._ids) = orig
    print("disabled-env no-ops OK")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "ALL test_cache_sync OK")
