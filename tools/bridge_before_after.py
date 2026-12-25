"""Fair value and rating before and after the equity-bridge fixes, per ticker.

    python -m tools.bridge_before_after [path/to/portfolio.json] [--erp 4.62] [--rf 5.01]
    python -m tools.bridge_before_after store.json --read fields.json      # no network

Reads SEC for each stored ticker (the app's own cache, else the network), takes only the
fields the fixes touch, and values the stored facts with each group on its own and with
all of them. Everything else stays as stored, so the difference is the fixes' alone.
`--read` takes those fields from a file instead: {"HCA": {"shares_diluted": 217212000}}.
Read-only: the store is never written.
"""
import argparse
import dataclasses
import json

import config
from domain.engine.deep_v82 import DeepV82Engine
from domain.facts import FinancialFacts

GROUPS = {"shares": ("shares_diluted", "shares_current"),
          "preferred": ("preferred_stock",),
          "client funds": ("cash", "cash_prior", "ic_components_dated")}
KNOWN = {f.name for f in dataclasses.fields(FinancialFacts)}


def value(facts, rf, **changed):
    kw = {k: v for k, v in facts.items() if k in KNOWN}
    return DeepV82Engine().evaluate(FinancialFacts(**{**kw, "flags": [], **changed}), rf=rf)


def from_sec(ticker, facts):
    """The touched fields as today's code reads them from SEC, or {} with the reason printed."""
    from pipeline.cik import resolve_cik
    from sources import sec_edgar, sec_gap
    from sources.industries import securities_are_operating
    if (facts.get("currency") or "USD") != "USD":
        return {}
    cik, _ = resolve_cik(ticker)
    cf = cik and sec_edgar.fetch_companyfacts(cik, config.SEC_USER_AGENT, cache_dir=config.CACHE_DIR,
                                              ttl_hours=config.SEC_CACHE_TTL_HOURS,
                                              min_interval=config.SEC_MIN_INTERVAL)
    if not cf:
        print(f"{ticker}: no SEC companyfacts")
        return {}
    cf = sec_gap.complete(cik, cf, config.SEC_USER_AGENT, cache_dir=config.CACHE_DIR)
    x = sec_edgar.extract(cf, None, securities_are_operating(ticker, facts.get("industry")))
    if x.get("latest_period_end") != facts.get("fiscal_year"):
        print(f"{ticker}: SEC now ends {x.get('latest_period_end')}, the store {facts.get('fiscal_year')}: "
              "refresh the store first")
        return {}
    client = any("taken out of cash" in f for f in x["xbrl_flags"])
    fields = [n for g, names in GROUPS.items() for n in names if g != "client funds" or client]
    return {n: x[n] for n in fields if x.get(n) is not None}


def rows(store, rf, read):
    for t, facts in sorted(store["facts"].items()):
        new = read(t, facts)
        parts = {g: {n: new[n] for n in names if n in new} for g, names in GROUPS.items()}
        base = value(facts, rf).anchor_value
        after = value(facts, rf, **new)
        yield {"ticker": t, "price": facts.get("price"), "before": base, "after": after.anchor_value,
               "rating_before": (store["results"].get(t) or {}).get("recommendation"),
               "rating_after": after.recommendation, "new": new,
               "parts": {g: value(facts, rf, **p).anchor_value for g, p in parts.items() if p}}


def _pct(a, b):
    return f"{(b / a - 1) * 100:+.1f}%" if a and b else "-"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("store", nargs="?", default="data/portfolio.json")
    ap.add_argument("--erp", type=float, default=config.ERP * 100)
    ap.add_argument("--rf", type=float, default=5.0)
    ap.add_argument("--read", help="JSON of the touched fields per ticker, instead of SEC")
    a = ap.parse_args(argv)
    config.ERP = a.erp / 100
    with open(a.store, encoding="utf-8") as fh:
        store = json.load(fh)
    read = from_sec
    if a.read:
        with open(a.read, encoding="utf-8") as fh:
            given = json.load(fh)
        read = lambda t, _facts: given.get(t, {})        # noqa: E731
    print(f"{'ticker':7}{'price':>9}{'before':>10}{'after':>10}{'change':>8}  rating" + " " * 38 + "by group")
    for r in rows(store, a.rf / 100, read):
        moved = r["rating_before"] != r["rating_after"]
        rating = f"{r['rating_before']} -> {r['rating_after']}" if moved else f"{r['rating_after']}"
        parts = ", ".join(f"{g} {_pct(r['before'], v)}" for g, v in r["parts"].items())
        print(f"{r['ticker']:7}{r['price'] or 0:9.2f}{r['before'] or 0:10.2f}{r['after'] or 0:10.2f}"
              f"{_pct(r['before'], r['after']):>8}  {rating:44}{parts}")


if __name__ == "__main__":
    main()
