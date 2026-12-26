"""Fair value and rating before and after the equity-bridge fixes, per ticker, and at a
moat cap (config.MOAT_EXCESS_CAP) before it is switched on.

    python -m tools.bridge_before_after [path/to/portfolio.json] [--erp 4.62] [--rf 5.01]
    python -m tools.bridge_before_after store.json --read fields.json      # no network
    python -m tools.bridge_before_after --cap 4.0 1.5        # wide, narrow: % over WACC

Reads SEC for each stored ticker (the app's own cache, else the network), takes only the
fields the fixes touch, and values the stored facts with each group on its own and with
all of them. Everything else stays as stored, so the difference is the fixes' alone.
`--read` takes those fields from a file instead: {"HCA": {"shares_diluted": 217212000}}.
Read-only: the store is never written.
"""
import argparse
import contextlib
import dataclasses
import json

import config
from domain.engine.deep_v82 import DeepV82Engine
from domain.facts import FinancialFacts

FIELDS = ("shares_diluted", "shares_current", "preferred_stock", "contingent_consideration", "capital_beside_equity",
          "capital_beside_equity_prior", "ic_components_dated")
CASH = ("cash", "cash_prior")               # taken only when client funds came out of it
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
        ends, held = x.get("latest_period_end") or "", facts.get("fiscal_year") or ""
        print(f"{ticker}: " + (f"SEC has {ends}, the store {held}: refresh the store first" if ends > held else
                               f"files with SEC to {ends}, the store's {held} is an import: nothing to compare"))
        return {}
    client = any("taken out of cash" in f for f in x["xbrl_flags"])
    return {n: x[n] for n in FIELDS + (CASH if client else ()) if x.get(n) is not None}


def groups(new, stored):
    """The touched fields cut into the fixes they belong to. The yearly balance sheets carry
    two of them: customer money out of cash, and the capital beside stockholders' equity."""
    years, was = new.get("ic_components_dated") or {}, stored.get("ic_components_dated") or {}
    out = {"shares": {n: new[n] for n in ("shares_diluted", "shares_current") if n in new},
           "preferred": {n: new[n] for n in ("preferred_stock",) if n in new},
           "contingent": {n: new[n] for n in ("contingent_consideration",) if n in new},
           "client funds": {n: new[n] for n in CASH if n in new},
           "capital": {n: new[n] for n in ("capital_beside_equity", "capital_beside_equity_prior") if n in new}}
    if out["client funds"]:
        out["client funds"]["ic_components_dated"] = {
            d: {**c, "cash": years[d]["cash"]} if d in years else c for d, c in was.items()}
    if out["capital"]:
        out["capital"]["ic_components_dated"] = {
            d: {**c, "beside_equity": (years.get(d) or {}).get("beside_equity") or 0} for d, c in was.items()}
    merged = {k: v for p in out.values() for k, v in p.items() if k != "ic_components_dated"}
    if out["client funds"] or out["capital"]:
        cash, beside = (out[g].get("ic_components_dated") or was for g in ("client funds", "capital"))
        merged["ic_components_dated"] = {
            d: {**cash[d], "beside_equity": beside[d].get("beside_equity") or 0} for d in was}
    return {g: p for g, p in out.items() if p}, merged


@contextlib.contextmanager
def moat_cap(wide, narrow):
    before = dict(config.MOAT_EXCESS_CAP)
    config.MOAT_EXCESS_CAP.update(wide=wide, narrow=narrow)
    try:
        yield
    finally:
        config.MOAT_EXCESS_CAP.update(before)


def rows(store, rf, read, cap=None):
    for t, facts in sorted(store["facts"].items()):
        parts, new = groups(read(t, facts), facts)
        base = value(facts, rf).anchor_value
        by_group = {g: value(facts, rf, **p).anchor_value for g, p in parts.items()}
        after = value(facts, rf, **new)
        if cap:
            with moat_cap(*cap):
                by_group["moat cap"] = value(facts, rf).anchor_value
                after = value(facts, rf, **new)
        yield {"ticker": t, "price": facts.get("price"), "before": base, "after": after.anchor_value,
               "rating_before": (store["results"].get(t) or {}).get("recommendation"),
               "rating_after": after.recommendation, "new": new,
               "parts": by_group}


def _pct(a, b):
    return f"{(b / a - 1) * 100:+.1f}%" if a and b else "-"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("store", nargs="?", default="data/portfolio.json")
    ap.add_argument("--erp", type=float, default=config.ERP * 100)
    ap.add_argument("--rf", type=float, default=5.0)
    ap.add_argument("--read", help="JSON of the touched fields per ticker, instead of SEC")
    ap.add_argument("--cap", nargs=2, type=float, metavar=("WIDE", "NARROW"),
                    help="terminal ROIC at most this many points over WACC")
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
    for r in rows(store, a.rf / 100, read, a.cap and [c / 100 for c in a.cap]):
        moved = r["rating_before"] != r["rating_after"]
        rating = f"{r['rating_before']} -> {r['rating_after']}" if moved else f"{r['rating_after']}"
        parts = ", ".join(f"{g} {_pct(r['before'], v)}" for g, v in r["parts"].items())
        print(f"{r['ticker']:7}{r['price'] or 0:9.2f}{r['before'] or 0:10.2f}{r['after'] or 0:10.2f}"
              f"{_pct(r['before'], r['after']):>8}  {rating:44}{parts}")


if __name__ == "__main__":
    main()
