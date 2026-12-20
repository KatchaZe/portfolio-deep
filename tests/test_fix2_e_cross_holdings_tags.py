"""Round 2, review C8 + C9: which SEC lines are cross holdings, and from which date.

C8: only four tags were read. ORCL files its stakes only as non-marketable equity, NVDA as
EquitySecuritiesFvNi, AAPL as MarketableSecuritiesNoncurrent; all three read as "no line".
C9: the newest tag won, so a 10-Q that tags only the equity-method line replaced the
aggregate (MSFT with its 2026-03-31 LongTermInvestments removed: $33.7B -> $11.1B).

The rule (sources/sec_edgar.py, above NONOP_AGGREGATE_TAGS): one balance-sheet date; the
aggregate line when it is at least the sum of the disjoint components, else that sum; a
newer date never swaps the newest aggregate reading for a smaller partial one."""
import contextlib
import copy
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from sources import sec_edgar                     # noqa: E402
from tests._harness import check, cut_network     # noqa: E402

cut_network()
FIELD = "nonop_investments_to_assets"


def _load(t):
    with open(os.path.join(config.FIXTURE_DIR, t, "sec_companyfacts.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _extract(cf):
    with contextlib.redirect_stdout(io.StringIO()):
        return sec_edgar.extract(cf)


def _dollars(d):
    r = d.get(FIELD)
    return r * d["total_assets"] if r and d.get("total_assets") else None


def _synthetic(tags, ref_end="2026-03-31"):
    """Cross holdings in $ read from hand-built facts: {tag: {date: value}}; total assets
    100,000 on every date, so the ratio x 100,000 is the dollar reading."""
    ns = {}
    dates = {d for v in tags.values() for d in v} | {ref_end}
    for tag, by_date in list(tags.items()) + [("Assets", {d: 100_000 for d in dates})]:
        ns[tag] = {"units": {"USD": [{"end": d, "val": v, "form": "10-Q", "filed": d}
                                     for d, v in by_date.items()]}}
    x = sec_edgar._Xbrl({"us-gaap": ns})
    at = sec_edgar._Anchor(ref_end, [])
    r = sec_edgar.FIELD_LADDERS[FIELD][0](x, sec_edgar.FIELD_LADDERS[FIELD][1], at)
    return None if r is None else round(r * 100_000, 3)


def test_orcl_nonmarketable_equity_is_read():
    d = _extract(_load("ORCL"))
    got = _dollars(d)
    check(got is not None and abs(got - 417e6) < 1e6,
          "ORCL: EquitySecuritiesWithoutReadilyDeterminableFairValueAmount 417M is a cross holding "
          "(its only investment line), added at its filed book value", str(got))


def test_msft_aggregate_unchanged():
    got = _dollars(_extract(_load("MSFT")))
    check(got is not None and abs(got - 33_683e6) < 1e6,
          "MSFT as filed: LongTermInvestments 33.68B (not summed with its 11.1B + 9.3B parts)", str(got))


def test_msft_quarter_without_the_total_reads_the_lines_filed():
    cf = copy.deepcopy(_load("MSFT"))
    u = cf["facts"]["us-gaap"]["LongTermInvestments"]["units"]["USD"]
    cf["facts"]["us-gaap"]["LongTermInvestments"]["units"]["USD"] = [
        e for e in u if e.get("end") != "2026-03-31"]
    d = _extract(cf)
    got = _dollars(d)
    check(got is not None and got > 20e9,
          "MSFT with the 2026-03-31 aggregate removed does not fall to the 11.1B equity-method line",
          str(got))
    # round 4 (review P2): the 10-Q still tags LongTermInvestments for its comparative date
    # but not for 2026-03-31, so that line ended: the parts filed now (11.1B + 9.3B) are read
    check(got is not None and abs(got - 20_400e6) < 1e6 and "counted as 0" in (d.get("nonop_source") or ""),
          "it reads 2026-03-31's parts (20.4B); the aggregate the same filing tags only for its "
          "comparative date counts as ended", f"{got} from {d.get('nonop_source')}")


def test_nvda_style_equity_securities():
    check(_synthetic({"EquitySecuritiesFvNi": {"2026-03-31": 4_000}}) == 4_000,
          "NVDA-style: EquitySecuritiesFvNi with no current/noncurrent split is read",
          str(_synthetic({"EquitySecuritiesFvNi": {"2026-03-31": 4_000}})))
    split = _synthetic({"EquitySecuritiesFvNi": {"2026-03-31": 4_000},
                        "EquitySecuritiesFvNiCurrent": {"2026-03-31": 1_000}})
    check(split == 3_000, "a filed current leg is cash, not a cross holding: 4,000 - 1,000", str(split))
    nc = _synthetic({"EquitySecuritiesFvNi": {"2026-03-31": 4_000},
                     "EquitySecuritiesFvNiNoncurrent": {"2026-03-31": 2_500}})
    check(nc == 2_500, "the noncurrent leg wins when filed", str(nc))


def test_aapl_style_noncurrent_securities():
    got = _synthetic({"MarketableSecuritiesNoncurrent": {"2026-03-31": 9_000},
                      "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent": {"2026-03-31": 8_000}})
    check(got == 9_000, "AAPL-style: MarketableSecuritiesNoncurrent holds the AFS debt line; "
          "the larger is read, never the sum", str(got))
    only = _synthetic({"AvailableForSaleSecuritiesDebtSecuritiesNoncurrent": {"2026-03-31": 8_000}})
    check(only == 8_000, "noncurrent AFS debt alone is read", str(only))


def test_no_double_count_with_the_aggregate():
    got = _synthetic({"LongTermInvestments": {"2026-03-31": 10_000},
                      "EquityMethodInvestments": {"2026-03-31": 4_000},
                      "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount": {"2026-03-31": 3_000}})
    check(got == 10_000, "aggregate >= its parts: the aggregate alone", str(got))
    small = _synthetic({"LongTermInvestments": {"2026-03-31": 3_000},
                        "EquityMethodInvestments": {"2026-03-31": 4_000},
                        "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount": {"2026-03-31": 2_000}})
    check(small == 6_000, "aggregate below the disjoint parts' sum: the sum (4,000 + 2,000)", str(small))


def test_one_date_never_mixed():
    got = _synthetic({"EquityMethodInvestments": {"2026-03-31": 5_000, "2025-12-31": 4_800},
                      "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount": {"2025-12-31": 2_000}})
    # round 4 (review P2): 2026-03-31 lacks the non-marketable line; the line present is read
    # at its newest value and only the missing line is carried from 2025-12-31
    check(got == 7_000, "the newest equity-method 5,000 + the non-marketable 2,000 carried from "
          "2025-12-31 (not the older 4,800)", str(got))
    newer_full = _synthetic({"LongTermInvestments": {"2025-12-31": 6_000},
                             "EquityMethodInvestments": {"2026-03-31": 4_000},
                             "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount": {"2026-03-31": 3_000}})
    check(newer_full == 7_000, "a newer components' sum at least the older aggregate wins (7,000 > 6,000)",
          str(newer_full))
    stale = _synthetic({"LongTermInvestments": {"2024-12-31": 9_000},
                        "EquityMethodInvestments": {"2026-03-31": 4_000}})
    check(stale == 4_000, "an aggregate more than a year older than the newest date is not used",
          str(stale))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX2 E C8+C9 CROSS HOLDINGS TAGS OK")
