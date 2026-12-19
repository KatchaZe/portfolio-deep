"""Round 4, review P1 + P2: which lines make up the cross-holdings reading (E4) when the
newest balance sheet does not re-tag every line an older one had.

P1: round 3 called a newer date "partial" when ANY line filed on an older date was missing,
including lines that were not in the reading (an AFS debt leg that
MarketableSecuritiesNoncurrent subsumes). An AAPL-shaped filer whose 10-Q reads 80B kept the
10-K's 91B for up to a year.
P2: a sale or an impairment looks like a partial re-tag, so the older, larger reading stayed
whole (stake impaired from 10B to 2B still read 10.4B), and only the provenance said so.

The rule now (sources/sec_edgar.py, above NONOP_AGGREGATE_TAGS): the lines present on the
newest date are read at their newest values; only a line that made up an older reading
(within 370 days) and is not filed on the newest date at all is carried from its latest
date. When the newest filing still tags that line for its comparative date, it ended (sold
or written off) and counts as zero. A card flag names each carried line, its amount and
its date."""
import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sources import sec_edgar                     # noqa: E402
from domain.facts import FinancialFacts           # noqa: E402
from domain.engine import deep_v82 as E           # noqa: E402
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


def _facts(rows):
    """companyfacts from rows (tag, end, value, filing); total assets 100,000 on each date,
    filed by that date's own filing."""
    body = {}
    for tag, end, val, filing in rows:
        body.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(dict(end=end, val=val, **filing))
    for end, filing in ((K_END, TEN_K), (Q_END, TEN_Q)):
        body.setdefault("Assets", {"units": {"USD": []}})["units"]["USD"].append(
            dict(end=end, val=100_000, **filing))
    return {"us-gaap": body}


def _read(rows):
    """(reading, provenance, card notes about carried lines) for the rows; ratio x 100,000
    is the reading."""
    x = sec_edgar._Xbrl(_facts(rows))
    at = sec_edgar._Anchor(Q_END, [])
    fn, ladder = sec_edgar.FIELD_LADDERS[FIELD]
    r = fn(x, ladder, at)
    return (None if r is None else round(r * 100_000, 3)), at.nonop_source or "", \
        [n for n in at.notes if "is carried from" in n]


TENK_STAKE = [(EQM, K_END, 10_000, TEN_K), (NONMKT, K_END, 417, TEN_K)]


def test_aapl_shaped_unused_leg_does_not_hold_the_10k():
    got, src, _ = _read([(MKT, K_END, 91_000, TEN_K), (AFS, K_END, 85_000, TEN_K),
                         (NONMKT, K_END, 417, TEN_K),
                         (MKT, Q_END, 80_000, TEN_Q), (NONMKT, Q_END, 450, TEN_Q)])
    check(got == 80_450, "the 10-K's AFS debt leg is inside MarketableSecuritiesNoncurrent (not "
          "in the reading), so the 10-Q's 80,000 + 450 is read, not the 10-K's 91,417", f"{got} [{src}]")
    check("at " + Q_END in src and "carried" not in src and "skipped" not in src,
          "the provenance reads the 10-Q's date and carries nothing", src)
    got, src, _ = _read([("LongTermInvestments", K_END, 3_000, TEN_K), (EQM, K_END, 4_000, TEN_K),
                         (NONMKT, K_END, 2_000, TEN_K),
                         (EQM, Q_END, 3_500, TEN_Q), (NONMKT, Q_END, 1_900, TEN_Q)])
    check(got == 5_400, "an aggregate the 10-K filed below its components (not in the reading) "
          "does not hold the 10-Q's 3,500 + 1,900 back", f"{got} [{src}]")


def test_sale_tagged_in_the_comparative_column_is_zero():
    got, src, carried = _read(TENK_STAKE + [(EQM, K_END, 10_000, TEN_Q), (NONMKT, Q_END, 450, TEN_Q)])
    check(got == 450, "the 10-Q shows the stake for 2025-05-31 but not for 2026-02-28: sold, "
          "so only the non-marketable 450 is read (was the 10-K's 10,417)", f"{got} [{src}]")
    check("counted as 0 (sold or written off)" in src and not carried,
          "the provenance says the line ended; nothing is carried", f"{src} {carried}")


def test_impairment_lowers_the_reading():
    got, src, carried = _read(TENK_STAKE + [(EQM, K_END, 10_000, TEN_Q), (EQM, Q_END, 2_000, TEN_Q)])
    check(got == 2_417, "equity-method impaired to 2,000; the non-marketable line the 10-Q does not "
          "tag is carried from the 10-K: 2,000 + 417 (was 10,417)", f"{got} [{src}]")
    check(carried == ["non-operating investments: %s 417 is carried from the %s balance sheet - "
                      "the %s filing does not tag that line, so this part may be out of date"
                      % (NONMKT, K_END, Q_END)],
          "the card gets a flag with the carried line, its amount and both dates", str(carried))


def test_line_left_out_of_the_10q_is_carried_alone():
    got, src, carried = _read(TENK_STAKE + [(NONMKT, Q_END, 450, TEN_Q)])
    check(got == 10_450, "a 10-Q that does not tag the stake at all (no comparative either): the "
          "stake is carried from the 10-K, the non-marketable line read at its new 450", f"{got} [{src}]")
    check("+ %s 10000 carried from %s (not tagged at %s)" % (EQM, K_END, Q_END) in src
          and len(carried) == 1 and carried[0].startswith("non-operating investments: %s 10000 " % EQM),
          "the provenance and the card's list name the carried line and its date", f"{src} {carried}")
    # review N1 (round 3) still holds: a 10-Q that re-tags one line never reads that line alone
    got, src, _ = _read(TENK_STAKE + [(EQM, Q_END, 3_100, TEN_Q)])
    check(got == 3_517, "a 10-Q that re-tags only the equity-method line: 3,100 + the 417 carried, "
          "never 3,100 alone", f"{got} [{src}]")


def _populated(rows):
    cf = {"facts": _facts(rows + [("Revenues", Q_END, 50, TEN_Q)])}
    cf["facts"]["us-gaap"]["Revenues"]["units"]["USD"][0]["start"] = "2025-12-01"
    ff = FinancialFacts("CARRY")
    with contextlib.redirect_stdout(io.StringIO()):
        sec_edgar.populate(ff, cf)
    return ff


def test_card_flag_names_the_carried_line_and_date():
    ff = _populated(TENK_STAKE + [(EQM, K_END, 10_000, TEN_Q), (EQM, Q_END, 2_000, TEN_Q)])
    notes = [f for f in ff.flags if "is carried from the" in f]
    check(len(notes) == 1 and NONMKT in notes[0] and "the %s balance sheet" % K_END in notes[0]
          and "the %s filing does not tag that line" % Q_END in notes[0],
          "the facts' flags (the card's data notes) say which part is carried and from which "
          "date, not only the provenance", str(ff.flags))
    check("carried from %s" % K_END in (ff.provenance.get(FIELD) or ""),
          "the provenance says it too", str(ff.provenance.get(FIELD)))
    ff = _populated([(EQM, Q_END, 2_000, TEN_Q), (NONMKT, Q_END, 450, TEN_Q)])
    check(not any("carried" in f for f in ff.flags), "nothing carried: no such flag", str(ff.flags))
    ff.flags = []
    E._nonop_note(ff, None)
    check(any(f.startswith("non-operating investments $") for f in ff.flags),
          "the engine's 'added' flag reads as before", str(ff.flags))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX4 E P1+P2 CROSS HOLDINGS LINES OK")
