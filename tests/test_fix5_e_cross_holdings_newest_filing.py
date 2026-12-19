"""Round 5, review Q3: the "ended" test for cross holdings (E4) runs against the newest
balance sheet, not only the filing of the date that was read.

Round 4 read the newest date that carries an investment line. When the newest 10-Q tags no
investment line for its own date (the filer sold its only stake and the 10-Q shows the stake
only in its comparative column), the newest date with a reading was the 10-K's, so the 10-K's
10,000 was read whole and the ended test looked at the 10-K's filing, where the stake was
still live. The sale was invisible, the proceeds sat in the fresh cash, and the bridge counted
the stake twice; with any other line still tagged the same stake read 0.

The rule now (sources/sec_edgar.py, _share_of_assets): the newest balance sheet is the filing
that files Assets at the freshest date. When it tags no investment line for that date, each
line of the older reading is carried from its date (with a card flag), unless that filing
tags the line only for an earlier date: then the line ended and counts as 0."""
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
EQM = "EquityMethodInvestments"
NONMKT = "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount"
MKT = "MarketableSecuritiesNoncurrent"
AFS = "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent"
K_END, Q_END = "2025-05-31", "2026-02-28"
TEN_K = dict(form="10-K", filed="2025-06-20", accn="K")
TEN_Q = dict(form="10-Q", filed="2026-03-20", accn="Q")
CARRY_MARKS = ("is carried from", "ยกมาจากงบ")


def _read(rows):
    """(reading x 100,000, provenance, card notes about carried lines). Total assets
    100,000 on each date, filed by that date's own filing (distinct accession numbers)."""
    body = {}
    for tag, end, val, filing in rows:
        body.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(dict(end=end, val=val, **filing))
    for end, filing in ((K_END, TEN_K), (Q_END, TEN_Q)):
        body.setdefault("Assets", {"units": {"USD": []}})["units"]["USD"].append(
            dict(end=end, val=100_000, **filing))
    x = sec_edgar._Xbrl({"us-gaap": body})
    at = sec_edgar._Anchor(Q_END, [])
    fn, ladder = sec_edgar.FIELD_LADDERS[FIELD]
    r = fn(x, ladder, at)
    return (None if r is None else round(r * 100_000, 3)), at.nonop_source or "", \
        [n for n in at.notes if any(m in n for m in CARRY_MARKS)]


def test_sold_only_stake_reads_zero():
    # the reviewer's case (e4_edges.py): before this fix 10000.0 [EquityMethodInvestments at 2025-05-31]
    got, src, carried = _read([(EQM, K_END, 10_000, TEN_K), (EQM, K_END, 10_000, TEN_Q)])
    check(got == 0, "the 10-Q shows the only stake for 2025-05-31 but not for 2026-02-28: it "
          "ended, so the reading is 0, not the 10-K's 10,000", f"{got} [{src}]")
    check(src.startswith("no investment line at " + Q_END) and "counted as 0" in src and not carried,
          "the provenance says the newest balance sheet has no line and the stake counts as 0; "
          "nothing is carried", f"{src} {carried}")
    # same stake with another line still tagged: 450 (round 4), so the two shapes now agree
    got, src, _ = _read([(EQM, K_END, 10_000, TEN_K), (EQM, K_END, 10_000, TEN_Q),
                         (NONMKT, Q_END, 450, TEN_Q)])
    check(got == 450, "with a surviving line the sold stake is 0 too (450)", f"{got} [{src}]")


def test_ended_stake_and_untagged_line_on_a_stale_date():
    got, src, carried = _read([(EQM, K_END, 10_000, TEN_K), (NONMKT, K_END, 417, TEN_K),
                               (EQM, K_END, 10_000, TEN_Q)])
    check(got == 417, "the 10-Q ends the stake (comparative only) and does not tag the "
          "non-marketable line at all: 0 + the 417 carried from the 10-K", f"{got} [{src}]")
    check(len(carried) == 1 and "carried from %s" % K_END in src and "counted as 0" in src,
          "one card flag for the carried line; the provenance names both", f"{src} {carried}")


def test_untagged_lines_are_carried_with_a_flag():
    got, src, carried = _read([(EQM, K_END, 10_000, TEN_K), (NONMKT, K_END, 417, TEN_K)])
    check(got == 10_417, "a 10-Q that tags no investment line at all (no comparative either): "
          "the 10-K's lines are carried, value as before", f"{got} [{src}]")
    check(len(carried) == 2 and src.startswith("no investment line at " + Q_END),
          "each carried line gets a card flag (round 4 read this whole and said nothing on the "
          "card)", f"{src} {carried}")


def test_round4_cases_hold():
    got, _, _ = _read([(MKT, K_END, 91_000, TEN_K), (AFS, K_END, 85_000, TEN_K), (NONMKT, K_END, 417, TEN_K),
                       (MKT, Q_END, 80_000, TEN_Q), (NONMKT, Q_END, 450, TEN_Q)])
    check(got == 80_450, "AAPL shape: 80,000 + 450 (80.45B scaled)", str(got))
    stake = [(EQM, K_END, 10_000, TEN_K), (NONMKT, K_END, 417, TEN_K)]
    got, _, _ = _read(stake + [(EQM, K_END, 10_000, TEN_Q), (EQM, Q_END, 2_000, TEN_Q)])
    check(got == 2_417, "impairment: 2,000 + the 417 carried (2.42B scaled)", str(got))
    got, _, _ = _read(stake + [(EQM, K_END, 10_000, TEN_Q), (NONMKT, Q_END, 450, TEN_Q)])
    check(got == 450, "sale with another line: 450 (0.45B scaled)", str(got))
    got, _, _ = _read(stake + [(EQM, Q_END, 3_100, TEN_Q)])
    check(got == 3_517, "N1: 3,100 + the 417 carried, never 3,100 alone", str(got))


def _orcl():
    with open(os.path.join(config.FIXTURE_DIR, "ORCL", "sec_companyfacts.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _extract(cf):
    with contextlib.redirect_stdout(io.StringIO()):
        return sec_edgar.extract(cf)


def test_orcl_reading_from_its_10k_is_flagged():
    d = _extract(_orcl())
    got = d[FIELD] * d["total_assets"]
    flags = [f for f in d.get("xbrl_flags") or [] if any(m in f for m in CARRY_MARKS)]
    check(abs(got - 417e6) < 1e6, "ORCL (its 10-Q of 2026-02-28 tags no investment line): the "
          "417M of 2025-05-31 is still read", str(got))
    check(len(flags) == 1 and "carried from 2025-05-31" in (d.get("nonop_source") or ""),
          "and the card now says it is carried from the 10-K", f"{d.get('nonop_source')} {flags}")
    # the same filer, with its newest 10-Q tagging the line only for 2025-05-31: sold, 0
    cf = copy.deepcopy(_orcl())
    us = cf["facts"]["us-gaap"]
    q = next(e for e in us["Assets"]["units"]["USD"] if e["end"] == "2026-02-28")
    us[NONMKT]["units"]["USD"].append(dict(end="2025-05-31", val=417_000_000, accn=q["accn"],
                                           form=q["form"], filed=q["filed"], fy=q.get("fy"),
                                           fp=q.get("fp"), frame=None))
    d = _extract(cf)
    check(d[FIELD] == 0 and "counted as 0" in (d.get("nonop_source") or ""),
          "ORCL whose newest 10-Q shows the line only in its comparative column reads 0",
          f"{d[FIELD]} [{d.get('nonop_source')}]")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX5 E Q3 CROSS HOLDINGS NEWEST FILING OK")
