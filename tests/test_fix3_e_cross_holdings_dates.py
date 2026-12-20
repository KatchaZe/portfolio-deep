"""Round 3, review N1 (C9 residual), N12, C8 residual / N10: which balance-sheet date and
which lines the cross holdings (E4) are read from.

N1: only aggregate filers were protected from a "partial" newer date. A filer with
components only swung to a 10-Q that re-tagged one component (ORCL-style 3.0B equity-method
+ 0.42B non-marketable read as 3.1B), and a date carrying only EquitySecuritiesFvNiCurrent
became the pick, read as None with no provenance: the bridge silently added nothing.
N12: an aggregate below its components was dropped with no word.
N10: IFRS associates / joint ventures were not read (NVO: DKK 366M), so NVO was told SEC
data had no investment line.

The rule (sources/sec_edgar.py, above NONOP_AGGREGATE_TAGS): the newest date with a
reading; since round 4 (review P2) a line of an older reading (within 370 days) that the
newest date does not file is carried alone from its latest date, the lines present are read
at their newest values (tests/test_fix4_e_cross_holdings_lines.py); skipped dates and
carried lines are named in the provenance."""
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from sources import sec_edgar                     # noqa: E402
from domain import facts as facts_mod             # noqa: E402
from domain.facts import FinancialFacts           # noqa: E402
from domain.engine import deep_v82 as E           # noqa: E402
from tests._harness import check, cut_network     # noqa: E402

cut_network()
FIELD = "nonop_investments_to_assets"
EQM = "EquityMethodInvestments"
NONMKT = "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount"
CUR = "EquitySecuritiesFvNiCurrent"


def _read(tags, ref_end="2026-02-28", ns="us-gaap", unit="USD", assets_unit=None):
    """(dollars, provenance, notes) from hand-built facts {tag: {date: value}}; total assets
    100,000 on every date, so ratio x 100,000 is the reading."""
    body = {}
    dates = {d for v in tags.values() for d in v} | {ref_end}
    for tag, by_date in tags.items():
        body[tag] = {"units": {unit: [{"end": d, "val": v, "form": "10-Q", "filed": d}
                                      for d, v in by_date.items()]}}
    body["Assets"] = {"units": {assets_unit or unit: [
        {"end": d, "val": 100_000, "form": "10-Q", "filed": d} for d in dates]}}
    x = sec_edgar._Xbrl({ns: body})
    at = sec_edgar._Anchor(ref_end, [])
    fn, ladder = sec_edgar.FIELD_LADDERS[FIELD]
    r = fn(x, ladder, at)
    return (None if r is None else round(r * 100_000, 3)), at.nonop_source, list(at.notes)


ORCL_10K = {EQM: {"2025-05-31": 3_000}, NONMKT: {"2025-05-31": 417}}


def _with(extra):
    out = {k: dict(v) for k, v in ORCL_10K.items()}
    for tag, by_date in extra.items():
        out.setdefault(tag, {}).update(by_date)
    return out


def test_component_only_partial_quarter_keeps_the_full_date():
    # round 4 (review P2): the line the 10-Q re-tags is read at its new value and only the
    # missing non-marketable line is carried from the 10-K (was: the whole 10-K reading)
    got, src, _ = _read(_with({EQM: {"2026-02-28": 3_100}}))
    check(got == 3_517, "a 10-Q that re-tags only the equity-method line (3,100) keeps the 10-K's "
          "417 non-marketable line: 3,100 + 417, never 3,100 alone", f"{got} [{src}]")
    check(src and "at 2026-02-28" in src and "carried from 2025-05-31" in src and NONMKT in src,
          "the provenance names the date read and the line carried with its date", str(src))
    got, src, _ = _read(_with({EQM: {"2026-02-28": 100}}))
    check(got == 517, "a smaller one-line 10-Q (100) lowers the reading: 100 + 417", f"{got} [{src}]")


def test_current_leg_only_date_is_not_a_reading():
    got, src, _ = _read(_with({CUR: {"2026-02-28": 200}}))
    check(got == 3_417, "a newest date with only EquitySecuritiesFvNiCurrent falls back to the "
          "newest date with a reading", f"{got} [{src}]")
    check(src and "2026-02-28 skipped: only " + CUR in src,
          "the provenance says why the newest date was skipped", str(src))


def test_current_leg_only_everywhere_says_so():
    got, src, _ = _read({CUR: {"2026-02-28": 200, "2025-11-30": 150}})
    check(got is None and src == sec_edgar.NONOP_CURRENT_ONLY,
          "only current equity securities on every date: no reading, and a provenance that says why",
          f"{got} [{src}]")
    check(facts_mod.NONOP_CURRENT_ONLY == sec_edgar.NONOP_CURRENT_ONLY,
          "domain.facts and sources.sec_edgar carry the same literal")
    ff = FinancialFacts("CURONLY")
    sec_edgar.populate(ff, {"facts": {"us-gaap": {
        CUR: {"units": {"USD": [{"end": "2026-02-28", "val": 200, "form": "10-Q", "filed": "2026-03-20",
                                 "fy": 2026, "fp": "Q3"}]}},
        "Assets": {"units": {"USD": [{"end": "2026-02-28", "val": 100_000, "form": "10-Q",
                                      "filed": "2026-03-20", "fy": 2026, "fp": "Q3"}]}},
        "Revenues": {"units": {"USD": [{"start": "2025-12-01", "end": "2026-02-28", "val": 50,
                                        "form": "10-Q", "filed": "2026-03-20", "fy": 2026, "fp": "Q3"}]}},
    }}})
    check(ff.provenance.get(FIELD) == facts_mod.NONOP_CURRENT_ONLY,
          "populate keeps that provenance on the facts", str(ff.provenance.get(FIELD)))
    ff.flags = []
    E._nonop_note(ff, None)
    check(E.NONOP_CURRENT_ONLY_NOTE in ff.flags,
          "the card says the bridge adds none because only current securities are filed", str(ff.flags))


def test_genuine_decline_and_larger_partial_still_move():
    got, src, _ = _read(_with({EQM: {"2026-02-28": 2_000}, NONMKT: {"2026-02-28": 400}}))
    check(got == 2_400, "the same lines, smaller: a real decline is read", f"{got} [{src}]")
    got, src, _ = _read(_with({EQM: {"2026-02-28": 3_600}}))
    check(got == 4_017, "a newer date that lacks a line but reads larger carries the line too "
          "(round 4: 3,600 + 417)", f"{got} [{src}]")
    got, src, _ = _read({EQM: {"2024-12-31": 5_000, "2026-02-28": 3_100},
                         NONMKT: {"2024-12-31": 900}})
    check(got == 3_100, "a full date more than 370 days older does not hold the reading back",
          f"{got} [{src}]")


def test_aggregate_below_components_is_flagged():
    got, src, notes = _read({"LongTermInvestments": {"2026-02-28": 3_000},
                             EQM: {"2026-02-28": 4_000}, NONMKT: {"2026-02-28": 2_000}})
    check(got == 6_000, "the larger reading (the components' 6,000) is used", f"{got} [{src}]")
    check(any("smaller than its components" in n and "may be understated" in n for n in notes),
          "and a flag says the aggregate was smaller, so the reading may be a lower bound", str(notes))


def test_ifrs_equity_method_lines():
    got, src, _ = _read({"InvestmentsInAssociatesAccountedForUsingEquityMethod": {"2025-12-31": 366},
                         "OtherNoncurrentFinancialAssets": {"2025-12-31": 2_141}},
                        ref_end="2025-12-31", ns="ifrs-full", unit="DKK")
    check(got == 366, "IFRS associates are read; OtherNoncurrentFinancialAssets (can hold loans "
          "or receivables) is not", f"{got} [{src}]")
    got, _, _ = _read({"InvestmentsInAssociatesAccountedForUsingEquityMethod": {"2025-12-31": 300},
                       "InvestmentsInJointVenturesAccountedForUsingEquityMethod": {"2025-12-31": 50}},
                      ref_end="2025-12-31", ns="ifrs-full", unit="DKK")
    check(got == 350, "associates and joint ventures are disjoint: summed", str(got))
    got, _, _ = _read({"InvestmentsInAssociatesAccountedForUsingEquityMethod": {"2025-12-31": 300},
                       "InvestmentsInJointVenturesAccountedForUsingEquityMethod": {"2025-12-31": 50},
                       "InvestmentsAccountedForUsingEquityMethod": {"2025-12-31": 350}},
                      ref_end="2025-12-31", ns="ifrs-full", unit="DKK")
    check(got == 350, "with the equity-method total filed too, not counted twice", str(got))
    got, src, _ = _read({"InvestmentsInAssociatesAccountedForUsingEquityMethod": {"2025-12-31": 366}},
                        ref_end="2025-12-31", ns="ifrs-full", unit="EUR", assets_unit="DKK")
    check(got is None, "a line in another currency than total assets is not divided by them",
          f"{got} [{src}]")


def test_nvo_reads_its_associates():
    with open(os.path.join(config.FIXTURE_DIR, "NVO", "sec_companyfacts.json"), encoding="utf-8") as fh:
        cf = json.load(fh)
    with contextlib.redirect_stdout(io.StringIO()):
        d = sec_edgar.extract(cf)
    dkk = (d.get(FIELD) or 0) * d["total_assets"]
    check(abs(dkk - 366e6) < 1e6, "NVO: InvestmentsInAssociatesAccountedForUsingEquityMethod "
          "DKK 366M at 2025-12-31 is read (was 'no investment line filed')",
          f"{dkk} [{d.get('nonop_source')}]")
    from pipeline import normalize
    with contextlib.redirect_stdout(io.StringIO()):
        ff = normalize.build("NVO", cf, None, None, fx_rate=0.155)
    usd = ff.nonop_investments_to_assets * ff.total_assets
    check(abs(usd - 366e6 * 0.155) < 0.5e6,
          "in USD it is converted with the balance sheet: DKK 366M x 0.155 = $56.7M", str(usd))
    ff.flags = []
    E._nonop_note(ff, None)
    check(E.NONOP_UNAVAILABLE not in ff.flags and any("$0.06B" in x for x in ff.flags),
          "the card says $0.06B was added, not 'no line the app reads'", str(ff.flags))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX3 E N1+N10+N12 CROSS HOLDINGS DATES OK")
