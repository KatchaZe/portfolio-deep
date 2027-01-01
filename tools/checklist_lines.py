"""The checklist's two cash lines: each industry's median company, once a year in January.

    python -m tools.checklist_lines companyfacts.zip 2027-01-31

companyfacts.zip is SEC's bulk file (https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip).
Needs data/cache/company_tickers.json and damodaran_indname.json, which any Fundamental Refresh
leaves. Writes domain/checklist_lines.py; review the diff, then commit it.

A company counts when it files 10-Ks in dollars with a revenue of 400M or more, its statements
end within 250 days of the date, it has an operating profit, and it is no bank or insurer: the
sample the checklist was tested on. The groups are Damodaran's own list, without the app's per-ticker choices.
"""
import argparse
import datetime as dt
import json
import multiprocessing as mp
import os
import statistics
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools.moat_durability import NOT_OPERATING  # noqa: E402

MIN_REVENUE, MAX_AGE = 400e6, 250
REVENUE_TAGS = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax")
OUT = os.path.join(ROOT, "domain", "checklist_lines.py")


def _days(a, b):
    return (dt.date.fromisoformat(b[:10]) - dt.date.fromisoformat(a[:10])).days


def filed_by(cf, day):
    """The company's facts without anything filed after `day`."""
    facts = {}
    for ns, concepts in (cf.get("facts") or {}).items():
        facts[ns] = {}
        for tag, c in concepts.items():
            units = {u: [e for e in rows if (e.get("filed") or "9999") <= day]
                     for u, rows in (c.get("units") or {}).items()}
            if any(units.values()):
                facts[ns][tag] = dict(c, units={u: rows for u, rows in units.items() if rows})
    return dict(cf, facts=facts)


def large_enough(cf, day):
    gaap = (cf.get("facts") or {}).get("us-gaap") or {}
    if not gaap or any(t in gaap for t in NOT_OPERATING):
        return False
    rows = [e for t in REVENUE_TAGS for e in ((gaap.get(t) or {}).get("units") or {}).get("USD", [])
            if e.get("start") and str(e.get("form")).startswith("10-K") and 340 <= _days(e["start"], e["end"]) <= 380
            and e["filed"] <= day and _days(e["end"], day) <= 550]
    last = max((e["end"] for e in rows), default=None)
    return bool(last) and max(e["val"] for e in rows if e["end"] == last) >= MIN_REVENUE


def measure(cf, ticker, industry, day):
    """(industry, FCF after SBC, cash against profit) of one company, or None."""
    from domain import checklist
    from pipeline import normalize
    from sources.industries import securities_are_operating
    if not large_enough(cf, day):
        return None
    ff = normalize.build(ticker, filed_by(cf, day), splits=[],
                         cash_excludes_securities=securities_are_operating(ticker))
    if ff.currency != "USD" or not ff.revenue or (ff.operating_income or 0) <= 0:
        return None
    if not ff.fiscal_year or not 0 <= _days(ff.fiscal_year, day) <= MAX_AGE:
        return None
    r = checklist.ratios(ff.to_dict())
    if r["fcf_year"] or None in (r["fcf"], r["earnings_quality"]):
        return None
    return industry, r["fcf"], r["earnings_quality"]


def _one(task):
    path, name, ticker, industry, day = task
    try:
        with zipfile.ZipFile(path) as z:
            return ticker, measure(json.loads(z.read(name)), ticker, industry, day), None
    except Exception as e:                       # one bad file must not stop the rest
        return ticker, None, f"{type(e).__name__}: {e}"


def medians(rows):
    """{industry: (fcf, earnings_quality, n)} from measure()'s rows."""
    by = {}
    for ind, a, b in rows:
        by.setdefault(ind, []).append((a, b))
    return {ind: (round(statistics.median(a for a, _ in v), 4), round(statistics.median(b for _, b in v), 4), len(v))
            for ind, v in sorted(by.items())}


def source(lines, day):
    year = int(day[:4]) + (day[5:7] == "12")
    body = "".join(f'    "{ind}": {v},\n' for ind, v in lines.items())
    return (f'"""Written by tools/checklist_lines.py from SEC filings up to {day}: do not edit by hand.\n\n'
            '{Damodaran industry: (median FCF after SBC / revenue, median (CFO - core profit) / assets,\n'
            f'companies)}}, last twelve months."""\nYEAR, FILED_TO = {year}, "{day}"\nLINES = {{\n{body}}}\n')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zip")
    ap.add_argument("day", help="count filings up to this date, YYYY-MM-DD")
    a = ap.parse_args(argv)
    from pipeline.cik import ticker_map
    from sources.damodaran_companies import INDNAME_CACHE
    from sources.industries import is_financial
    import config
    with open(os.path.join(config.CACHE_DIR, INDNAME_CACHE), encoding="utf-8") as fh:
        listed = json.load(fh)["rows"]
    first = {}
    for t, cik in ticker_map()[0].items():
        if t in listed:
            first.setdefault(int(cik), t)
    with zipfile.ZipFile(a.zip) as z:
        names = set(z.namelist())
    todo = [(a.zip, f"CIK{c:010d}.json", t, listed[t][0], a.day) for c, t in first.items()
            if f"CIK{c:010d}.json" in names and not is_financial(listed[t][0])]
    rows, bad = [], []
    with mp.Pool() as pool:
        for i, (t, row, err) in enumerate(pool.imap_unordered(_one, todo, 8), 1):
            if row:
                rows.append(row)
            if err:
                bad.append(f"{t} {err}")
            if i % 500 == 0:
                print(f"{i:,} of {len(todo):,}", file=sys.stderr, flush=True)
    lines = medians(rows)
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(source(lines, a.day))
    print(f"{len(rows):,} companies in {len(lines)} industries -> {OUT}; {len(bad)} failed {bad[:3]}")


if __name__ == "__main__":
    main()
