"""
One number of one SEC filer over its last twelve months, from the companyconcept API: a small
file per filer and concept, where companyfacts is megabytes.
"""
import json
import logging
import os
import time

from sources import sec_edgar

log = logging.getLogger(__name__)
URL = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/{ns}/{tag}.json"
CACHE = "sec_rivals_ttm.json"
REVENUE = ("us-gaap:Revenues", "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax")
TTL_DAYS = 7
MAX_AGE_DAYS = 250          # an older period end is not "the last twelve months"


def ttm_of(answer, ns, tag):
    """(value, period end) from a companyconcept answer, by the same rule the app's own facts use."""
    x = sec_edgar._Xbrl({ns: {tag: answer}})
    return x.ttm(tag), x.latest_end(tag)


def load_ttm(cache_dir, want, user_agent, as_of, requests_mod=None, now=None, timeout=30):
    """{cik: value} for `want` {cik: "us-gaap:Revenues", or None to read both current revenue
    concepts and keep the newer, then the larger}. A filer that fails, or whose newest period is
    old, is left out. Never raises."""
    import requests as _r
    now, rq = now or time.time(), requests_mod or _r
    path = os.path.join(cache_dir, CACHE)
    try:
        with open(path, encoding="utf-8") as fh:
            cache = json.load(fh)
    except (OSError, ValueError):
        cache = {}

    def read(cik, name):
        ns, _, tag = name.partition(":")
        sec_edgar._throttle(0.15)
        r = rq.get(URL.format(cik=int(cik), ns=ns, tag=tag), headers={"User-Agent": user_agent}, timeout=timeout)
        if r.status_code == 404:
            return None, None                   # the filer never used this concept
        r.raise_for_status()
        return ttm_of(r.json(), ns, tag)

    out, dirty = {}, False
    for cik, name in want.items():
        hit = cache.get(f"{cik} {name}")
        if not hit or now - hit["at"] > TTL_DAYS * 86400:
            try:
                got = [read(cik, n) for n in ([name] if name else REVENUE)]
            except Exception as e:
                log.warning("SEC revenue of %s failed: %s", cik, e)
                continue
            val, end = max(((v, e) for v, e in got if v and e), key=lambda g: (g[1], g[0]), default=(None, None))
            hit = cache[f"{cik} {name}"] = {"at": now, "val": val, "end": end}
            dirty = True
        if hit["val"] and hit["end"] and sec_edgar._days(hit["end"], as_of) <= MAX_AGE_DAYS:
            out[cik] = hit["val"]
    if dirty:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(cache, fh)
        except OSError as e:
            log.warning("rivals cache not written: %s", e)
    return out
