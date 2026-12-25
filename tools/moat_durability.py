"""How long a moat lasts, measured: the excess return a wide- or narrow-moat company earns
on NEW capital eight to ten years after it earned the class.

The rule was fixed before any number was seen (Katcha, 2026-12-24): the cap on a moat's
excess return forever = the median of (return on new invested capital - WACC) in years 8-10
after the classification, by class, floor 0, over every US company SEC has data for.

    # 1. once, about 1.4 GB: https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip
    python -m tools.moat_durability build companyfacts.zip rows.jsonl
    # 2. seconds
    python -m tools.moat_durability run rows.jsonl

`run` prints the two numbers for config.MOAT_EXCESS_CAP and how far to trust them.

Definitions, all the app's own: moat class = deep_v82.moat_class on the five fiscal years
ending in year T, against that year's WACC. Return on new capital = change in NOPAT / change
in invested capital from the end of year T+7 to the end of year T+10 (as
trend.incremental_roic_pct, and also from capital at or below zero), R&D capitalized as the
terminal ROIC it caps is. WACC in a past
year = the industry's cost of capital today (Damodaran), moved by the change in the market's
own cost of capital since; the market's where no industry is known. NOPAT is taxed at one
rate in every year so a tax law is not read as a moat.

Change in NOPAT / change in capital credits new capital with everything profits did,
inflation and price rises on the old capital included. That is what the DCF needs: its
terminal value reinvests g / ROIC, so all of g, inflation included, comes from that ratio.
It is not what a dollar of new investment earns by itself, and it is wild when capital
barely grows, so `run` also prints the median where capital grew 15% or more over the
three years, the return with capital taken a year earlier, and the class as one company.

What it cannot see. SEC data starts around fiscal 2009, so only classes earned in 2013-2015
have ten later years: one decade, mostly low rates, ending in an inflation. A company with no
reading is counted. The low bound puts every one that failed (bought, bankrupt, in loss),
shrank or cannot be read at the bottom; the high bound puts every one that raised profits
without new capital, came back from a loss or cannot be read at the top. Operating leases are left out of capital here and are in it in the app.
"""
import argparse
import datetime as dt
import json
import multiprocessing as mp
import random
import statistics
import sys
import zipfile

from domain import trend
from domain.engine import deep_v82 as E

# Damodaran, histimpl.html (read 2026-12-25): year end -> (10-year T-bond, implied ERP)
MARKET = {2009: (.0384, .0436), 2010: (.0329, .0520), 2011: (.0188, .0601), 2012: (.0176, .0578),
          2013: (.0304, .0496), 2014: (.0217, .0578), 2015: (.0227, .0612), 2016: (.0245, .0569),
          2017: (.0241, .0508), 2018: (.0268, .0596), 2019: (.0192, .0520), 2020: (.0093, .0472),
          2021: (.0151, .0424), 2022: (.0388, .0594), 2023: (.0388, .0460), 2024: (.0458, .0433),
          2025: (.0418, .0423)}
MARKET_DEBT = 0.15               # debt / (debt + equity) of US non-financials, about
TAX = E._MARGINAL_TAX
CLASS_YEARS, FIRST, LAST = 5, 7, 10
ALL_YEARS = 40
# a lender, an insurer or a property company: its capital is not what this measures
NOT_OPERATING = ("Deposits", "PremiumsEarnedNet", "InterestAndDividendIncomeOperating",
                 "RealEstateInvestmentPropertyNet")
LOSS = "a loss at year 7, and still at year 10"
TURNED = "a loss at year 7, a profit by year 10"
GONE = "stopped filing before year 10"
UNTAGGED = "a year is missing"
FREE = "profit rose without new capital"
IDLE = "neither profit nor capital grew"
SOLID_GROWTH = 0.15              # capital growth over the three years that a ratio can rest on


def market_wacc(year):
    rf, erp = MARKET[min(max(year, min(MARKET)), max(MARKET))]
    return ((1 - MARKET_DEBT) * (rf + erp)
            + MARKET_DEBT * (rf + E.DEFAULT_KD_SPREAD) * (1 - TAX))


def wacc_in(year, industry_now=None):
    now = market_wacc(max(MARKET))
    return market_wacc(year) + ((industry_now - now) if industry_now else 0.0)


# --- build: one line per company --------------------------------------------------------
def company_row(cf):
    """The dated operating income and invested-capital legs of one US operating company, or
    None (a foreign filer, a financial, or fewer years than one class and its ten years)."""
    from sources import sec_edgar as S
    facts = cf.get("facts") or {}
    gaap = facts.get("us-gaap") or {}
    if not gaap or any(t in gaap for t in NOT_OPERATING) or S._Xbrl(facts).foreign:
        return None
    x = S.extract(cf, fy_years=ALL_YEARS)
    oi, ic = x.get("operating_income_annuals_dated") or [], x.get("ic_components_dated") or {}
    book = S._Xbrl(facts)
    if x.get("currency") != "USD" or len(set(d for d, _ in oi) & set(ic)) < CLASS_YEARS:
        return None
    return {"cik": int(cf.get("cik") or 0), "name": cf.get("entityName"), "oi": oi,
            "rnd": book.annual_series_dated("ResearchAndDevelopmentExpense"),
            "last": max(book.latest_end(t) or "" for t in ("Assets", "StockholdersEquity")),
            "ic": {d: {k: c.get(k) or 0 for k in ("equity", "beside_equity", "cash", "debt")}
                   for d, c in ic.items()}}


def _read(task):
    path, name = task
    try:
        with zipfile.ZipFile(path) as z:
            return company_row(json.loads(z.read(name))), None
    except Exception as e:                     # one bad file must not stop 19,000
        return None, f"{name}: {type(e).__name__}: {e}"


def build(zip_path, out_path):
    with zipfile.ZipFile(zip_path) as z:
        names = [n for n in z.namelist() if n.startswith("CIK") and n.endswith(".json")]
    kept, bad = 0, []
    with mp.Pool() as pool, open(out_path, "w", encoding="utf-8") as fh:
        for i, (row, err) in enumerate(pool.imap_unordered(_read, [(zip_path, n) for n in names], 32), 1):
            if row:
                kept += 1
                fh.write(json.dumps(row) + "\n")
            if err:
                bad.append(err)
            if i % 1000 == 0:
                print(f"{i:,} of {len(names):,} read, {kept:,} kept", file=sys.stderr)
    print(f"{kept:,} US operating companies kept of {len(names):,}; {len(bad)} files failed")
    for e in bad[:10]:
        print("  ", e)


# --- run ----------------------------------------------------------------------------------
def fiscal_year(day):
    """The year a fiscal year end belongs to. A 52/53-week year can end in the first days of
    January (JNJ's fiscal 2022 ended 2023-01-01), so the date is read a week earlier."""
    return (dt.date.fromisoformat(day[:10]) - dt.timedelta(days=7)).year


def _by_fiscal_year(pairs):
    return {f"{fiscal_year(d)}-12-31": v for d, v in sorted(pairs)}


def _capital(oi, ic, rnd, days):
    """[(nopat, invested capital)] on each of `days`, any sign, R&D capitalized
    (deep_v82.rd_capitalize) when every one of them has R&D of its own: a tag that stops
    half way would read as capital handed back."""
    out = []
    for d in days:
        c = ic[d]
        profit, capital = oi[d], c["debt"] + c["equity"] + c.get("beside_equity", 0) - c["cash"]
        if all(y in rnd for y in days):
            spent = [rnd[y] for y in sorted(rnd, reverse=True) if y <= d]
            adj = E.rd_capitalize(spent, profit, 1.0, TAX)
            if adj:
                profit, capital = adj[0], capital + adj[1] - 1.0
        out.append((profit * (1 - TAX), capital))
    return out


def observations(row, industry_now=None, last_fy=max(MARKET)):
    """[{class, year, excess | why}] for every fiscal year T this company can be classed in
    and whose year T+10 has already happened."""
    oi, ic = _by_fiscal_year(row["oi"]), _by_fiscal_year(row["ic"].items())
    rnd = _by_fiscal_year(row.get("rnd") or [])
    roic, light = trend.roic_series(list(oi.items()), ic, TAX), trend.asset_light_years(list(oi.items()), ic)
    by_year = {int(d[:4]): d for d in sorted(set(roic) | set(light))}
    year_end = max(d[5:10] for d, _ in row["oi"]).replace("02-29", "02-28")
    out = []
    for t, day in by_year.items():
        past = [d for d in set(roic) | set(light) if d <= day]
        if t + LAST > last_fy or len(trend._window(past, years=CLASS_YEARS)) < CLASS_YEARS:
            continue
        cls, _ = E.moat_class({d: roic[d] for d in past if d in roic}, wacc_in(t, industry_now),
                              asset_light={d: light[d] for d in past if d in light})
        obs = {"cik": row["cik"], "class": cls, "year": t}
        ahead = [by_year.get(y) for y in range(t + FIRST, t + LAST + 1)]
        if None in ahead:
            # the last report came before the end of year T+10 (ten days' grace for its date)
            gone = (row.get("last") or "9999")[:10] < f"{t + LAST}-{year_end}" and _days(
                row["last"], f"{t + LAST}-{year_end}") > 10
            obs["why"] = GONE if gone else UNTAGGED
        else:
            before = [by_year[t + FIRST - 1]] if t + FIRST - 1 in by_year else []
            if any(y not in rnd for y in before) and all(y in rnd for y in ahead):
                before = []              # one year without its R&D must not strip the other four
            years = _capital(oi, ic, rnd, before + ahead)
            hurdle = statistics.mean(wacc_in(y, industry_now) for y in range(t + FIRST + 1, t + LAST + 1))
            obs.update(_measure(years[-4:], years[0] if before else None, hurdle))
        out.append(obs)
    return out


def _days(a, b):
    return (dt.date.fromisoformat(b[:10]) - dt.date.fromisoformat(a[:10])).days


def _spent(a, b):
    """Capital added from a to b, or None when the base barely moved."""
    return b - a if b - a > trend.MIN_IC_DELTA_FRAC * max(abs(a), abs(b)) else None


def _measure(ahead, before, hurdle):
    """The reading of years T+7..T+10, each (nopat, capital), or why there is none. Profit
    that ends in a loss is a reading, a bad one; profit that starts from a loss is not a
    return on what was added. `before` = year T+6, for the capital a year earlier."""
    (p0, c0), (p1, c1) = ahead[0], ahead[-1]
    spent = _spent(c0, c1)
    if p0 <= 0:
        return {"why": TURNED if p1 > 0 else LOSS}
    if spent is None:
        return {"why": FREE if p1 > p0 else IDLE}
    out = {"excess": (p1 - p0) / spent - hurdle, "hurdle": hurdle, "gain": p1 - p0, "spent": spent,
           "growth": spent / c0 if c0 > 0 else float("inf")}
    lagged = _spent(before[1], ahead[-2][1]) if before else None
    return dict(out, lagged=(p1 - p0) / lagged - hurdle) if lagged else out


def _median(vals):
    return statistics.median(vals) if vals else None


def summarize(obs, draws=1000, seed=7):
    """{class: numbers}. The interval resamples companies, not company-years: one
    company's three classes share seven of their ten years."""
    out = {}
    for cls in ("wide", "narrow", "none"):
        rows = [o for o in obs if o["class"] == cls]
        measured = [o["excess"] for o in rows if "excess" in o]
        firms = {}
        for o in rows:
            if "excess" in o:
                firms.setdefault(o["cik"], []).append((o["year"], o["excess"]))
        rnd, groups = random.Random(seed), [[e for _, e in v] for v in firms.values()]
        meds = sorted(_median([e for g in rnd.choices(groups, k=len(groups)) for e in g])
                      for _ in range(draws)) if groups else []
        low, high = (sum(o.get("why") in w for o in rows)
                     for w in ((GONE, LOSS, IDLE, TURNED, UNTAGGED), (FREE, TURNED, UNTAGGED)))
        solid = [o for o in rows if o.get("growth", 0) >= SOLID_GROWTH]
        read = [o for o in rows if "spent" in o]
        spent = sum(o["spent"] for o in read)
        whys = {}
        for o in rows:
            if "why" in o:
                whys[o["why"]] = whys.get(o["why"], 0) + 1
        med = _median(measured)
        out[cls] = {
            "median": med, "cap": None if med is None else round(max(0.0, med), 3),
            "interval_90": (meds[int(.05 * draws)], meds[int(.95 * draws) - 1]) if meds else None,
            "low_bound": _median(measured + [-1e9] * low), "high_bound": _median(measured + [1e9] * high),
            "capital_grew_15pct": _median([o["excess"] for o in solid]),
            "capital_a_year_earlier": _median([o["lagged"] for o in rows if "lagged" in o]),
            "class_as_one_company": (sum(o["gain"] for o in read) / spent
                                     - sum(o["hurdle"] * o["spent"] for o in read) / spent) if spent else None,
            "first_class_only": _median([min(v)[1] for v in firms.values()]),
            "by_year": {y: _median([o["excess"] for o in rows if o["year"] == y and "excess" in o])
                        for y in sorted({o["year"] for o in rows})},
            "company_years": len(measured), "companies": len(firms), "not_measured": whys}
    return out


def _pp(v):
    return ("-" if v is None else "a failed company" if v < -1e6 else "no limit" if v > 1e6
            else f"{v * 100:+.1f}%")


def industries():
    """{cik: today's cost of capital of its Damodaran industry}; {} when a list is missing."""
    import config
    from pipeline.cik import ticker_map
    from sources import damodaran, damodaran_companies
    table = damodaran.fetch_wacc_table(config.CACHE_DIR)
    rows, note = damodaran_companies.load_indname(config.CACHE_DIR, config.SEC_USER_AGENT)
    if note:
        print("industries:", note)
    out = {}
    for t, cik in ticker_map()[0].items():
        w = damodaran.industry_value(table, ((rows or {}).get(t) or [None])[0])
        if w:
            out.setdefault(cik, w)
    return out


def run(rows_path, by_industry=None):
    by_industry = industries() if by_industry is None else by_industry
    obs, n = [], 0
    with open(rows_path, encoding="utf-8") as fh:
        for line in fh:
            row, n = json.loads(line), n + 1
            obs += observations(row, by_industry.get(row["cik"]))
    out = summarize(obs)
    print(f"{n:,} companies, {len(by_industry):,} with an industry cost of capital\n")
    for cls, s in out.items():
        lo, hi = s["interval_90"] or (None, None)
        print(f"{cls:7} median {_pp(s['median'])}  (90% {_pp(lo)} to {_pp(hi)}; with what has no reading "
              f"{_pp(s['low_bound'])} to {_pp(s['high_bound'])})")
        print(f"        capital grew 15%+ {_pp(s['capital_grew_15pct'])}, capital a year earlier "
              f"{_pp(s['capital_a_year_earlier'])}, the class as one company {_pp(s['class_as_one_company'])}, "
              f"first class only {_pp(s['first_class_only'])}")
        print(f"        {s['company_years']:,} company-years, {s['companies']:,} companies; by year "
              + ", ".join(f"{y} {_pp(v)}" for y, v in s["by_year"].items()))
        print(f"        not measured: {s['not_measured']}")
    print("\nconfig.MOAT_EXCESS_CAP =", {c: out[c]["cap"] for c in ("wide", "narrow")})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="step", required=True)
    b = sp.add_parser("build")
    b.add_argument("zip")
    b.add_argument("rows")
    r = sp.add_parser("run")
    r.add_argument("rows")
    a = ap.parse_args(argv)
    build(a.zip, a.rows) if a.step == "build" else run(a.rows)


if __name__ == "__main__":
    main()
