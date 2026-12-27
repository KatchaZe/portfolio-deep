"""Did a high fair value / price lead to a higher return? The app's own engine, run on what
SEC had on file at each 30 June from 2013, against what the share did next.

The rules were fixed before any result was seen (project doc backtest-2026-12-27-fair-value-rules):
one headline number, the rank correlation of FV / price with the 3-year total return, averaged
over the years. PASS = mean above 0, the low end of its 90% interval above 0, and the best fifth
beating the worst fifth. WORTH IT = PASS and not behind EBIT / EV.

    # https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip (about 1.4 GB)
    python -m tools.fv_backtest run companyfacts.zip data/cache/fv_backtest

Four steps, each kept in the folder, so a stopped run goes on where it was: `scan` (companies
large enough), `prices` (Yahoo, one call each), `value` (the engine), `score` (the report).

What it cannot see. Yahoo drops most delisted shares, so companies that were bought or failed
are missing; the report counts them. No history of analysts' estimates is free, so growth is
the company's own record, not consensus. Damodaran's industry tables are today's.
"""
import argparse
import datetime as dt
import json
import multiprocessing as mp
import os
import random
import statistics
import sys
import time
import zipfile

import config
from tools.moat_durability import MARKET, NOT_OPERATING

YEARS = range(2013, 2026)
MIN_REVENUE, MIN_MCAP = 500e6, 2e9
MAX_PERIOD_AGE = 250            # days from the period the statements end on to the valuation
HORIZONS = (1, 3)
MAIN = 3
ACQUIRER = 0.05                 # amortization of intangibles / revenue
HEALTH = ("drug", "health", "hospital", "heathcare")
REVENUE_TAGS = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet")


def june(year):
    return f"{year}-06-30"


def as_of(cf, day):
    """The company's facts with every figure filed after `day` taken out."""
    facts = {}
    for ns, concepts in (cf.get("facts") or {}).items():
        kept = {}
        for tag, c in concepts.items():
            units = {u: [e for e in rows if (e.get("filed") or "9999") <= day]
                     for u, rows in (c.get("units") or {}).items()}
            units = {u: rows for u, rows in units.items() if rows}
            if units:
                kept[tag] = dict(c, units=units)
        facts[ns] = kept
    _retired_revenue(facts.get("us-gaap") or {})
    return dict(cf, facts=facts)


def _retired_revenue(gaap):
    """Until 2018 a company that sells only goods could file its top line as
    SalesRevenueGoodsNet (PFE 2015-2018). The tag is retired, so the app does not read it;
    here it stands in for SalesRevenueNet where it is the only current one."""
    usd = lambda t: ((gaap.get(t) or {}).get("units") or {}).get("USD") or []   # noqa: E731
    newest = lambda t: max((e["end"] for e in usd(t)), default="")              # noqa: E731
    goods = "SalesRevenueGoodsNet"
    if newest(goods) > max(newest(t) for t in REVENUE_TAGS if t != goods):
        have = {(e.get("start"), e["end"]) for e in usd("SalesRevenueNet")}
        gaap["SalesRevenueNet"] = {"units": {"USD": usd("SalesRevenueNet") + [
            e for e in usd(goods) if (e.get("start"), e["end"]) not in have]}}


# --- scan -------------------------------------------------------------------------------
def large_enough(cf):
    """The years whose newest annual revenue on file by 30 June was MIN_REVENUE or more."""
    gaap = (cf.get("facts") or {}).get("us-gaap") or {}
    if not gaap or any(t in gaap for t in NOT_OPERATING):
        return []
    rows = [e for t in REVENUE_TAGS for e in ((gaap.get(t) or {}).get("units") or {}).get("USD", [])
            if e.get("start") and e.get("form", "").startswith("10-K") and 340 <= _days(e["start"], e["end"]) <= 380]
    out = []
    for y in YEARS:
        known = [e for e in rows if e["filed"] <= june(y) and _days(e["end"], june(y)) <= 550]
        if known:
            last = max(e["end"] for e in known)
            if max(e["val"] for e in known if e["end"] == last) >= MIN_REVENUE * 0.8:
                out.append(y)
    return out


def _days(a, b):
    return (dt.date.fromisoformat(b[:10]) - dt.date.fromisoformat(a[:10])).days


def _scan_one(task):
    path, name = task
    try:
        with zipfile.ZipFile(path) as z:
            cf = json.loads(z.read(name))
        years = large_enough(cf)
        return {"cik": int(cf.get("cik") or 0), "file": name, "name": cf.get("entityName"),
                "years": years} if years else None, None
    except Exception as e:                     # one bad file must not stop 20,000
        return None, f"{name}: {type(e).__name__}: {e}"


def _pooled(fn, tasks, out_path, label, chunk=16, init=None, args=()):
    """Each result as a line of out_path, written whole or not at all."""
    bad, tmp = [], out_path + ".part"
    with mp.Pool(initializer=init, initargs=args) as pool, open(tmp, "w", encoding="utf-8") as fh:
        for i, (row, err) in enumerate(pool.imap_unordered(fn, tasks, chunk), 1):
            for r in (row if isinstance(row, list) else [row] if row else []):
                fh.write(json.dumps(r) + "\n")
            if err:
                bad.append(err)
            if i % 500 == 0:
                print(f"  {label}: {i:,} of {len(tasks):,}", file=sys.stderr, flush=True)
    os.replace(tmp, out_path)
    if bad:
        print(f"  {label}: {len(bad)} failed, the first: {bad[0]}")


def _lines(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(x) for x in fh]


def scan(zip_path, folder):
    out = os.path.join(folder, "companies.jsonl")
    if not os.path.exists(out):
        with zipfile.ZipFile(zip_path) as z:
            names = [n for n in z.namelist() if n.startswith("CIK") and n.endswith(".json")]
        _pooled(_scan_one, [(zip_path, n) for n in names], out, "scan", 32)
    return _lines(out)


# --- prices -----------------------------------------------------------------------------
def parse_chart(res):
    """{"june": {year: [close as traded that day, total-return index]}, "splits": [[day, ratio]]}.
    Yahoo restates closes for every later split; the filings of the day did not, so the later
    splits are taken back out."""
    splits = []
    for ev in ((res.get("events") or {}).get("splits") or {}).values():
        num, den = float(ev.get("numerator") or 0), float(ev.get("denominator") or 0)
        if num > 0 and den > 0:
            splits.append([_day(ev["date"]), num / den])
    ind = res.get("indicators") or {}
    closes = ((ind.get("quote") or [{}])[0]).get("close") or []
    adj = ((ind.get("adjclose") or [{}])[0]).get("adjclose") or []
    months = {}
    for ts, c, a in zip(res.get("timestamp") or [], closes, adj):
        # a monthly bar is stamped at its first moment in New York
        d = _day(ts + 43200)
        if d[5:7] == "06" and c and a:
            later = 1.0
            for day, ratio in splits:
                if day > f"{d[:4]}-06-30":
                    later *= ratio
            months[d[:4]] = [c * later, a]
    return {"june": months, "splits": sorted(splits)}


def _day(ts):
    return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).strftime("%Y-%m-%d")


def _chart(ticker):
    from sources import yahoo
    start = int(dt.datetime(YEARS[0], 5, 1, tzinfo=dt.timezone.utc).timestamp())
    return parse_chart(yahoo._chart_result(ticker, {"period1": start, "period2": int(time.time()),
                                                    "interval": "1mo", "events": "div,splits"}))


def prices(companies, folder, fetch=_chart, wait=0.25):
    """{cik: chart} for each company with a listing today. A ticker Yahoo does not know is kept
    as null; twenty failures in a row stop the run, since that is Yahoo refusing, not delistings."""
    path = os.path.join(folder, "prices.jsonl")
    got = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    got[r["cik"]] = r["chart"]
                except ValueError:             # the last line of a run that was stopped
                    pass
    tickers = first_tickers()
    todo = [c for c in companies if c["cik"] not in got and c["cik"] in tickers]
    failed = []
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n") if got else None
        for i, c in enumerate(todo, 1):
            try:
                chart = fetch(tickers[c["cik"]])
                for cik in failed:             # Yahoo answers, so these really are unknown to it
                    fh.write(json.dumps({"cik": cik, "chart": None}) + "\n")
                    got[cik] = None
                failed = []
                fh.write(json.dumps({"cik": c["cik"], "chart": chart}) + "\n")
                got[c["cik"]] = chart
            except Exception as e:
                failed.append(c["cik"])
                if len(failed) >= 20:
                    sys.exit(f"Yahoo refused 20 tickers in a row ({type(e).__name__}). Wait an hour and run "
                             "the same command again: it goes on from here.")
            if i % 100 == 0:
                fh.flush()
                print(f"  prices: {i:,} of {len(todo):,}", file=sys.stderr, flush=True)
            time.sleep(wait)
    return got


def first_tickers():
    """{cik: its first ticker in SEC's list, the main listing}."""
    from pipeline.cik import ticker_map
    out = {}
    for t, cik in ticker_map()[0].items():
        out.setdefault(cik, t)
    return out


def risk_free(folder, fetch=_chart):
    """{year: the 10-year Treasury yield at 30 June}."""
    path = os.path.join(folder, "treasury.json")
    if not os.path.exists(path):
        got = {y: v[0] / 100 for y, v in fetch("^TNX")["june"].items()}
        missing = [y for y in YEARS if str(y) not in got]
        if missing or not all(0.001 < v < 0.10 for v in got.values()):
            sys.exit(f"the 10-year Treasury history from Yahoo is not usable (missing {missing}, {got})")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(got, fh)
    with open(path, encoding="utf-8") as fh:
        return {int(y): v for y, v in json.load(fh).items()}


# --- value ------------------------------------------------------------------------------
def use_industries(by_ticker):
    """Every company in its Damodaran industry, none of the owner's per-ticker choices: a
    rule tuned on his 25 names would be tested on them."""
    from sources import industries
    industries.INDUSTRY_BY_TICKER.clear()
    industries.INDUSTRY_BY_TICKER.update(by_ticker)
    config.INDUSTRY_MIX, config.REVENUE_MIX, config.REVENUE_MIX_MANUAL = {}, {}, {}


def facts_on(cf, ticker, year, splits):
    """The app's facts of one company from what SEC had on file at 30 June `year`."""
    from pipeline import normalize
    from sources.industries import securities_are_operating
    day = june(year)
    return normalize.build(ticker, as_of(cf, day), splits=[(d, r) for d, r in splits if d <= day],
                           cash_excludes_securities=securities_are_operating(ticker))


def value_on(cf, ticker, year, price, splits, rf, roc, country=None, ff=None):
    """What the engine says of one company at 30 June `year`, or {"why": ...}."""
    from domain.engine.deep_v82 import DeepV82Engine
    from domain.facts import claims_before_common
    from pipeline import finish
    from sources.industries import is_financial
    day = june(year)
    ff = ff or facts_on(cf, ticker, year, splits)
    if ff.currency != "USD" or not ff.revenue or ff.revenue < MIN_REVENUE:
        return {"why": "revenue"}
    if not ff.fiscal_year or _days(ff.fiscal_year, day) > MAX_PERIOD_AGE:
        return {"why": "old statements"}
    shares = ff.shares_current or ff.shares_diluted
    if not shares or ff.operating_income is None and ff.income_before_tax is None:
        return {"why": "no share count or profit"}
    ff.set("price", price, "yahoo")
    ff.set("market_cap", price * shares, "price x shares on file")
    ff.set("country", country, "damodaran")
    if ff.market_cap < MIN_MCAP:
        return {"why": "market cap"}
    config.ERP, config.ERP_AS_OF = MARKET[year - 1][1], f"{year}-01"
    finish.finish(ff, ticker, rf, roc)
    if is_financial(ff.damodaran_industry) or not ff.damodaran_industry:
        return {"why": "financial or no industry"}
    v = DeepV82Engine().evaluate(ff, rf=rf)
    km, kind = v.key_metrics or {}, str(getattr(v.company_type, "value", v.company_type))
    if kind not in ("standard", "cyclical"):
        return {"why": f"valued as {kind}"}
    dcf = (v.dcf or {}).get("per_share")
    if v.anchor_method != "FCFF DCF" and dcf:
        return {"why": f"valued by {v.anchor_method}"}
    ev = ff.market_cap + (ff.total_debt or 0) + claims_before_common(ff) - (ff.cash or 0)
    return {"fv": dcf if v.anchor_method == "FCFF DCF" else None, "price": price, "mcap": ff.market_cap,
            "ebit_ev": ff.operating_income / ev if ev > 0 and ff.operating_income is not None else None,
            "moat": ((km.get("labels") or {}).get("moat") or {}).get("value"),
            "amort": (ff.intangible_amortization or 0) / ff.revenue, "growth": ff.growth_lt,
            "industry": ff.damodaran_industry, "wacc": km.get("wacc_pct"), "rating": v.recommendation}


_W = {}


def _start(industries_, rf, roc):
    import logging
    logging.disable(logging.CRITICAL)
    from domain.engine import scenarios
    from sources import damodaran
    use_industries(industries_)
    # one read for every row (its live page is asked each time when it cannot be reached), and
    # no Monte Carlo band: it is half the time and no value comes from it
    capital = damodaran.fetch_wacc_detail_table(cache_dir=config.CACHE_DIR, user_agent=config.SEC_USER_AGENT)
    damodaran.fetch_wacc_detail_table = lambda **_: capital
    scenarios.story_mc_operating = lambda *a, **k: None
    _W.update(rf=rf, roc=roc)


def _value_one(task):
    path, c, ticker, chart, country = task
    rows = []
    try:
        with zipfile.ZipFile(path) as z:
            cf = json.loads(z.read(c["file"]))
        for y in c["years"]:
            now = chart["june"].get(str(y))
            if not now:
                rows.append({"cik": c["cik"], "t": ticker, "year": y, "why": "no price on the day"})
                continue
            try:
                r = value_on(cf, ticker, y, now[0], chart["splits"], _W["rf"][y], _W["roc"], country)
            except Exception as e:
                r = {"why": f"error {type(e).__name__}: {str(e)[:80]}"}
            for h in HORIZONS:
                then = chart["june"].get(str(y + h))
                r[f"ret{h}"] = then[1] / now[1] - 1 if then else None
            rows.append(dict(r, cik=c["cik"], t=ticker, year=y))
        return rows, None
    except Exception as e:
        return None, f"{c['file']}: {type(e).__name__}: {e}"


def value(zip_path, companies, charts, rf, folder, one=_value_one, name="values.jsonl"):
    out = os.path.join(folder, name)
    if not os.path.exists(out):
        from pipeline import finish
        from sources import country_risk, damodaran, damodaran_companies
        rows, note = damodaran_companies.load_indname(config.CACHE_DIR, config.SEC_USER_AGENT)
        if not rows:
            sys.exit(f"Damodaran's company list could not be read: {note}")
        for table in (damodaran.fetch_beta_table, damodaran.fetch_margin_table, damodaran.fetch_s2c_table,
                      damodaran.fetch_wacc_detail_table, country_risk.fetch_crp_table):
            table(cache_dir=config.CACHE_DIR, user_agent=config.SEC_USER_AGENT)   # once, before the workers
        tickers = first_tickers()
        tasks = [(zip_path, c, tickers[c["cik"]], charts[c["cik"]],
                  "US" if (rows.get(tickers[c["cik"]]) or [0, 0, ""])[2] == "United States" else None)
                 for c in companies if charts.get(c["cik"])]
        _pooled(one, tasks, out, "value", 4, _start,
                ({t: r[0] for t, r in rows.items() if r[0]}, rf, finish.fetch_roc_table()))
    return _lines(out)


# --- score ------------------------------------------------------------------------------
def ranks(vals):
    order = sorted(range(len(vals)), key=vals.__getitem__)
    out, i = [0.0] * len(vals), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2
        i = j + 1
    return out


def rank_corr(a, b):
    if len(a) < 10:
        return None
    try:
        return statistics.correlation(ranks(a), ranks(b))
    except statistics.StatisticsError:         # every value the same
        return None


def fv_signal(r):
    """FV / price; a value at or below zero is the worst there is, not a gap."""
    return r["fv"] / r["price"] if r.get("fv") and r["fv"] > 0 else 0.0


def cheap_signal(r):
    return r["ebit_ev"]


def by_year(rows, signal, h):
    """{year: (rank correlation, best fifth's mean return - worst fifth's, n)}."""
    out = {}
    for y in sorted({r["year"] for r in rows}):
        pairs = [(signal(r), r[f"ret{h}"]) for r in rows
                 if r["year"] == y and r.get(f"ret{h}") is not None and signal(r) is not None]
        ic = rank_corr([p[0] for p in pairs], [p[1] for p in pairs])
        if ic is None:
            continue
        pairs.sort(key=lambda p: p[0])
        k = max(1, len(pairs) // 5)
        out[y] = (ic, statistics.mean(p[1] for p in pairs[-k:]) - statistics.mean(p[1] for p in pairs[:k]),
                  len(pairs))
    return out


def interval(vals, block=MAIN, draws=5000, seed=7):
    """90% interval of the mean, resampling runs of `block` years in a row: 3-year returns of
    neighbouring years share most of their days."""
    if len(vals) < 2:
        return None
    rnd, n = random.Random(seed), len(vals)
    means = []
    for _ in range(draws):
        pick = []
        while len(pick) < n:
            s = rnd.randrange(n)
            pick += [vals[(s + i) % n] for i in range(block)]
        means.append(statistics.mean(pick[:n]))
    means.sort()
    return means[int(.05 * draws)], means[int(.95 * draws) - 1]


def verdict(rows):
    same = [r for r in rows if r.get("ebit_ev") is not None]
    fv, cheap = by_year(rows, fv_signal, MAIN), by_year(same, cheap_signal, MAIN)
    fv_same = by_year(same, fv_signal, MAIN)
    if not fv:
        return None
    ics = [v[0] for v in fv.values()]
    mean, ci, spread = statistics.mean(ics), interval(ics), statistics.mean(v[1] for v in fv.values())
    ok = mean > 0 and bool(ci) and ci[0] > 0 and spread > 0
    m = lambda d: statistics.mean(v[0] for v in d.values()) if d else None   # noqa: E731
    beats = m(fv_same) is not None and m(cheap) is not None and m(fv_same) >= m(cheap)
    return {"mean_ic": mean, "interval_90": ci, "spread": spread, "years": fv, "cheap_ic": m(cheap),
            "fv_ic_same_rows": m(fv_same), "passed": ok, "worth_it": ok and beats}


def groups(rows):
    g = sorted(r["growth"] for r in rows if r.get("growth") is not None)
    mid = g[len(g) // 2] if g else 0
    health = lambda r: any(w in (r.get("industry") or "").lower() for w in HEALTH)   # noqa: E731
    return {"moat wide": lambda r: r.get("moat") == "wide", "moat narrow": lambda r: r.get("moat") == "narrow",
            "moat none": lambda r: r.get("moat") == "none",
            "heavy acquirer": lambda r: (r.get("amort") or 0) >= ACQUIRER,
            "not a heavy acquirer": lambda r: (r.get("amort") or 0) < ACQUIRER,
            "healthcare": health, "not healthcare": lambda r: not health(r),
            f"growth above {mid:.1%}": lambda r: (r.get("growth") or 0) > mid,
            f"growth up to {mid:.1%}": lambda r: (r.get("growth") or 0) <= mid}


def score(all_rows, companies, charts):
    rows = [r for r in all_rows if "why" not in r]
    v = verdict(rows)
    if not v:
        print("not enough companies to score")
        return None
    pc = lambda x: "-" if x is None else f"{x * 100:+.1f}%"                # noqa: E731
    ic = lambda x: "-" if x is None else f"{x:+.3f}"                       # noqa: E731
    lo, hi = v["interval_90"] or (None, None)
    print("\nRESULT:", "PASS" if v["passed"] else "FAIL", "| worth the complexity:", "yes" if v["worth_it"] else "no")
    print(f"FV/price vs {MAIN}-year return: mean rank correlation {ic(v['mean_ic'])} (90% {ic(lo)} to {ic(hi)}), "
          f"best fifth minus worst fifth {pc(v['spread'])}")
    print(f"on the same rows: FV/price {ic(v['fv_ic_same_rows'])}, EBIT/EV {ic(v['cheap_ic'])}")
    one = by_year(rows, fv_signal, 1)
    print("\nyear   n    IC 3y   spread 3y    IC 1y   median FV/price   no value")
    for y in sorted({r["year"] for r in rows}):
        yr, a, b = [r for r in rows if r["year"] == y], v["years"].get(y), one.get(y)
        print(f"{y} {len(yr):5}  {ic(a and a[0]):>7} {pc(a and a[1]):>10}  {ic(b and b[0]):>7}"
              f"   {statistics.median(fv_signal(r) for r in yr):10.2f}   {sum(not fv_signal(r) for r in yr):8}")
    if one:
        ci1 = interval([x[0] for x in one.values()], 1) or (None, None)
        print(f"1-year mean {ic(statistics.mean(x[0] for x in one.values()))} (90% {ic(ci1[0])} to {ic(ci1[1])})")
    print("\ngroup (3-year)            rows   mean IC    spread   median FV/price")
    for name, keep in groups(rows).items():
        g = [r for r in rows if keep(r)]
        d = by_year(g, fv_signal, MAIN)
        print(f"{name:24} {len(g):6}   {ic(statistics.mean(x[0] for x in d.values()) if d else None):>7}"
              f" {pc(statistics.mean(x[1] for x in d.values()) if d else None):>9}"
              f"   {statistics.median(fv_signal(r) for r in g) if g else 0:8.2f}")
    print("\ncoverage: companies large enough by year, and with a price today")
    print("  " + ", ".join(f"{y} {sum(y in c['years'] for c in companies)}/"
                           f"{sum(y in c['years'] and bool((charts.get(c['cik']) or {}).get('june', {}).get(str(y))) for c in companies)}"
                           for y in YEARS))
    whys = {}
    for r in all_rows:
        if "why" in r:
            whys[r["why"]] = whys.get(r["why"], 0) + 1
    print("not scored:", dict(sorted(whys.items(), key=lambda kv: -kv[1])[:12]))
    print("valued, but no price 3 years on:",
          sum(r.get("ret3") is None and r["year"] + 3 <= YEARS[-1] + 1 for r in rows))
    return v


def run(zip_path, folder):
    os.makedirs(folder, exist_ok=True)
    print("1/4 companies", flush=True)
    companies = scan(zip_path, folder)
    print(f"    {len(companies):,} large enough in some year\n2/4 prices", flush=True)
    rf, charts = risk_free(folder), prices(companies, folder)
    print(f"    {sum(bool(c) for c in charts.values()):,} with a price\n3/4 values", flush=True)
    rows = value(zip_path, companies, charts, rf, folder)
    print("4/4 score")
    return score(rows, companies, charts)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["run"])
    ap.add_argument("zip")
    ap.add_argument("folder")
    a = ap.parse_args(argv)
    run(a.zip, a.folder)


if __name__ == "__main__":
    main()
