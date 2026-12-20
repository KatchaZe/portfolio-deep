"""Round 6, review R2 (+ R4, R5, R6 in the same carry/ended logic): cross holdings (E4).

R2: a stake sold in fiscal Q2 read 0 through Q2, Q3 and the 10-K, then came back at its old
value in the next fiscal year's Q1. The "ended" test looked only at the newest balance sheet
and at the filing of the date read; the new Q1's comparative column is the new 10-K date,
where the stake is already gone, so nothing said it ended and the line was carried from its
last reading (up to a year back). The sale proceeds sat in cash: counted twice.

Now (sources/sec_edgar.py, _share_of_assets / _nonop_end_evidence): before a line is carried
from its last reading, every filing whose own balance-sheet date lies after that reading, up
to the newest balance sheet, is checked. One that tags the line only for an earlier date (or
at 0) shows it ended: 0, and the card flag names that filing (R5: it named the newest filing
and dated the old reading as if it were that filing's comparative column).
R4: an older aggregate carried in part still held a component a later filing marks as ended.
R6: on a stale date, an aggregate the newest filing tags only for its comparative date zeroed
every cross holding (and the provenance said "the lines filed at <date> are used" when none
were): the older date's own parts of it that did not end are carried instead."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sources import sec_edgar                     # noqa: E402
from tests._harness import check, cut_network     # noqa: E402

cut_network()
FIELD = "nonop_investments_to_assets"
EQM = "EquityMethodInvestments"
NM = "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount"
LTI = "LongTermInvestments"
PREFIX = "เงินลงทุนนอกธุรกิจหลัก: "

# The reviewer's filer (scripts/e5_resurrect.py): fiscal year ends in May.
F = {"K24": ("2024-05-31", "10-K"), "Q1a": ("2024-08-31", "10-Q"), "Q2a": ("2024-11-30", "10-Q"),
     "Q3a": ("2025-02-28", "10-Q"), "K25": ("2025-05-31", "10-K"), "Q1b": ("2025-08-31", "10-Q")}


def _read(rows, filings, newest):
    """(reading x 100,000, provenance, card notes). rows: (tag, end, value, accn); every
    filing in `filings` up to `newest` files Assets 100,000 at its own date."""
    keep = list(filings)[:list(filings).index(newest) + 1]
    body = {}
    for tag, end, val, acc in rows:
        if acc in keep:
            body.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
                dict(end=end, val=val, accn=acc, form=filings[acc][1], filed=filings[acc][0]))
    for acc in keep:
        body.setdefault("Assets", {"units": {"USD": []}})["units"]["USD"].append(
            dict(end=filings[acc][0], val=100_000, accn=acc, form=filings[acc][1], filed=filings[acc][0]))
    x = sec_edgar._Xbrl({"us-gaap": body})
    at = sec_edgar._Anchor(filings[newest][0], [])
    fn, ladder = sec_edgar.FIELD_LADDERS[FIELD]
    r = fn(x, ladder, at)
    return (None if r is None else round(r * 100_000, 1)), at.nonop_source or "", list(at.notes)


def _sold_in_q2():
    rows = [(EQM, end, 10_000, acc) for acc, (end, _) in F.items()]       # an ongoing stake
    rows += [(NM, "2024-05-31", 700, "K24"), (NM, "2023-05-31", 650, "K24"),
             (NM, "2024-08-31", 700, "Q1a"), (NM, "2024-05-31", 700, "Q1a"),    # held at Q1
             (NM, "2024-05-31", 700, "Q2a"), (NM, "2024-05-31", 700, "Q3a"),    # sold in Q2
             (NM, "2024-05-31", 700, "K25")]                    # 10-K: prior-year column only
    return rows


def test_stake_sold_in_q2_stays_zero_in_the_next_q1():
    rows = _sold_in_q2()
    for newest in ("Q2a", "Q3a", "K25"):
        got, src, _ = _read(rows, F, newest)
        check(got == 10_000 and "counted as 0" in src, "%s: the sold stake reads 0" % newest, f"{got} [{src}]")
    # before this fix: 10700 [... + EquitySecuritiesWith... 700 carried from 2024-08-31 ...]
    got, src, notes = _read(rows, F, "Q1b")
    check(got == 10_000, "next fiscal year's Q1 (its comparative column is the new 10-K date, "
          "which no longer names the stake): still 0, not the 700 carried from 2024-08-31",
          f"{got} [{src}]")
    check("carried" not in src and "tagged for an earlier date but not at 2024-11-30" in src
          and "sold or written off" in src,
          "the provenance names the filing that showed the sale (2024-11-30), nothing is carried", src)
    check(notes == [PREFIX + "หุ้นที่ไม่มีราคาตลาด นับเป็น 0 — งบ 30 พ.ย. 2024 แสดงบรรทัดนี้เฉพาะ"
                    "งวดเปรียบเทียบ (งบ 31 พ.ค. 2024; ค่าล่าสุดคืองบ 31 ส.ค. 2024: 700 USD) "
                    "ไม่มีในงวดนั้น จึงถือว่าขายหรือตัดออกแล้ว"],
          "the card says the line was sold or written off and names the filing that showed it "
          "(was: 'ยกมาจากงบ 31 ส.ค. 2024 ... อาจไม่เป็นปัจจุบัน')", str(notes))


def test_a_stake_bought_back_after_the_sale_is_carried():
    rows = _sold_in_q2() + [(NM, "2025-02-28", 500, "Q3a"),            # bought again in Q3
                            (NM, "2025-05-31", 500, "K25")]
    got, src, _ = _read(rows, F, "Q1b")
    check(got == 10_500 and "carried from 2025-05-31" in src,
          "only filings after the line's LAST reading count: a new stake the 10-K tags, which "
          "the next Q1 leaves out, is carried (10,000 + 500)", f"{got} [{src}]")


G = {"K": ("2025-05-31", "10-K"), "P3": ("2025-02-28", "10-Q"), "Q": ("2026-02-28", "10-Q")}
G_ORDER = {"P3": G["P3"], "K": G["K"], "Q": G["Q"]}


def test_sale_in_q4_is_not_carried_and_the_flag_names_the_10k():
    # scripts/e5_flagdate.py: the 10-K shows the non-marketable line only for 2024-05-31
    rows = [(EQM, "2025-05-31", 10_000, "K"), (NM, "2025-02-28", 700, "P3"),
            (NM, "2024-05-31", 450, "P3"), (NM, "2024-05-31", 450, "K")]
    flag = (PREFIX + "หุ้นที่ไม่มีราคาตลาด นับเป็น 0 — งบ 31 พ.ค. 2025 แสดงบรรทัดนี้เฉพาะงวดเปรียบเทียบ "
            "(งบ 31 พ.ค. 2024; ค่าล่าสุดคืองบ 28 ก.พ. 2025: 700 USD) ไม่มีในงวดนั้น "
            "จึงถือว่าขายหรือตัดออกแล้ว")
    got, src, notes = _read(rows + [(EQM, "2026-02-28", 9_000, "Q")], G_ORDER, "Q")
    check(got == 9_000, "non-stale: 9,000, not 9,700 (the 700 carried from 2025-02-28 although "
          "the 10-K after it showed the line only for its prior year)", f"{got} [{src}]")
    check(notes == [flag], "the flag names the 10-K that showed it ended", str(notes))
    # R5, stale (the newest 10-Q tags no investment line): the value was right (0) but the flag
    # said the Feb-2026 10-Q showed the line for 28 Feb 2025; the 10-K of 31 May 2025 did,
    # for 31 May 2024
    got, src, notes = _read(rows, G_ORDER, "Q")
    check(got == 10_000 and flag in notes and "not at 2025-05-31 in the same filing" in src,
          "stale: 10,000 carried, the non-marketable line 0, and the flag and provenance name "
          "the 10-K of 31 May 2025 (was: 'งบ 28 ก.พ. 2026 ... (งบ 28 ก.พ. 2025: 700 USD)')",
          f"{got} [{src}] {notes}")


H = {"K": ("2025-05-31", "10-K"), "Q": ("2026-02-28", "10-Q")}
AGG_10K = [(LTI, "2025-05-31", 33_000, "K"), (EQM, "2025-05-31", 6_000, "K"), (NM, "2025-05-31", 2_900, "K")]


def test_older_aggregate_remainder_leaves_out_an_ended_component():
    # R4 (scripts/e5_edges.py A'): the 10-Q ends the equity-method line, tags the
    # non-marketable line at its own date and leaves the aggregate out
    got, src, notes = _read(AGG_10K + [(EQM, "2025-05-31", 6_000, "Q"), (NM, "2026-02-28", 3_000, "Q")],
                            H, "Q")
    check(got == 27_100, "non-stale: 3,000 + (33,000 - 2,900 - the ended 6,000), not 33,100", f"{got} [{src}]")
    check(any("เงินลงทุนในบริษัทร่วม นับเป็น 0" in n for n in notes)
          and any("หักบรรทัดที่นับเป็น 0 แล้ว" in n for n in notes),
          "a flag for the ended line, and the carried remainder says it is net of it", str(notes))
    # case A, stale: nothing at the 10-Q's own date
    got, src, notes = _read(AGG_10K + [(EQM, "2025-05-31", 6_000, "Q")], H, "Q")
    check(got == 27_000, "stale: 33,000 less the ended 6,000, not 33,000", f"{got} [{src}]")
    check(any("เงินลงทุนในบริษัทร่วม นับเป็น 0" in n for n in notes)
          and any(n.startswith(PREFIX + "ส่วนอื่นของยอดรวมเงินลงทุนระยะยาว (หักบรรทัดที่นับเป็น 0 แล้ว) 27000 USD")
                  for n in notes), "both flags", str(notes))


def test_stale_ended_aggregate_carries_its_parts():
    # R6 (scripts/e5_edges.py B): the 10-Q tags only the aggregate, at the 10-K date
    got, src, notes = _read(AGG_10K + [(LTI, "2025-05-31", 33_000, "Q")], H, "Q")
    check(got == 8_900, "the 10-K's own parts that did not end are carried (6,000 + 2,900), not "
          "0 from one omitted total", f"{got} [{src}]")
    check("lines filed at 2026-02-28 are used" not in src and "its parts filed at 2025-05-31 are carried" in src,
          "the provenance says what was done (was: 'the lines filed at 2026-02-28 are used', none were)", src)
    check(notes[0] == PREFIX + "งบ 28 ก.พ. 2026 ไม่รายงานยอดรวมเงินลงทุนระยะยาวแล้ว (มีเฉพาะงวดเปรียบเทียบ "
          "งบ 31 พ.ค. 2025: 33000 USD) — ยกบรรทัดย่อยจากงบ 31 พ.ค. 2025 แทน (เงินลงทุนในบริษัทร่วม + "
          "หุ้นที่ไม่มีราคาตลาด รวม 8900 USD) ส่วนอื่นของยอดรวมเดิมนับเป็น 0"
          and len(notes) == 3, "the aggregate flag names the parts used; each carried part has its flag",
          str(notes))
    # with no parts filed the total still reads 0, and the provenance agrees with the flag
    got, src, notes = _read([(LTI, "2025-05-31", 33_000, "K"), (LTI, "2025-05-31", 33_000, "Q")], H, "Q")
    check(got == 0 and "no other line is filed" in src and "จึงนับเป็น 0" in notes[0],
          "no parts: 0, and provenance and flag both say nothing stands in", f"{got} [{src}] {notes}")


def test_a_line_tagged_zero_in_a_later_filing_reads_zero():
    rows = [(EQM, e, 10_000, a) for a, (e, _) in F.items()]
    rows += [(NM, "2024-08-31", 700, "Q1a"), (NM, "2024-11-30", 0, "Q2a"), (NM, "2024-08-31", 700, "Q2a")]
    got, src, _ = _read(rows, F, "Q1b")
    check(got == 10_000, "a line a later filing tags at 0 is not carried", f"{got} [{src}]")


def test_earlier_round_cases_hold():
    got, _, _ = _read([(EQM, "2025-05-31", 10_000, "K"), (EQM, "2025-05-31", 10_000, "Q")], H, "Q")
    check(got == 0, "only stake sold (round 5): 0", str(got))
    stake = [(EQM, "2025-05-31", 10_000, "K"), (NM, "2025-05-31", 417, "K")]
    got, _, _ = _read(stake + [(EQM, "2025-05-31", 10_000, "Q"), (EQM, "2026-02-28", 2_000, "Q")], H, "Q")
    check(got == 2_417, "impairment: 2,000 + the 417 carried", str(got))
    got, _, _ = _read(stake + [(EQM, "2025-05-31", 10_000, "Q"), (NM, "2026-02-28", 450, "Q")], H, "Q")
    check(got == 450, "sale with another line: 450", str(got))
    got, _, _ = _read(stake + [(EQM, "2026-02-28", 3_100, "Q")], H, "Q")
    check(got == 3_517, "N1: 3,100 + the 417 carried", str(got))
    got, src, _ = _read(stake, H, "Q")
    check(got == 10_417 and src.count("carried from 2025-05-31") == 2,
          "ORCL shape (the 10-Q tags no investment line at all): both lines carried", f"{got} [{src}]")


def test_aggregate_dropped_by_an_earlier_10q_names_both_filings():
    filings = {"K": ("2025-05-31", "10-K"), "Q1": ("2025-08-31", "10-Q"), "Q2": ("2025-11-30", "10-Q")}
    rows = AGG_10K + [(LTI, "2025-05-31", 33_000, "Q1"), (EQM, "2025-08-31", 6_100, "Q1"),
                      (NM, "2025-08-31", 3_000, "Q1"), (EQM, "2025-11-30", 6_200, "Q2"),
                      (NM, "2025-11-30", 3_100, "Q2")]
    got, src, notes = _read(rows, filings, "Q2")
    check(got == 9_300, "Q1 stopped reporting the total (comparative only): the newest lines stand "
          "in and the rest of the 10-K total is 0, as when the newest filing drops it (was 33,400: "
          "the remainder carried from the 10-K)", f"{got} [{src}]")
    check(notes == [PREFIX + "งบ 31 ส.ค. 2025 ไม่รายงานยอดรวมเงินลงทุนระยะยาวแล้ว (มีเฉพาะงวดเปรียบเทียบ "
                    "งบ 31 พ.ค. 2025: 33000 USD) — ใช้บรรทัดที่งบ 30 พ.ย. 2025 แท็กแทน (เงินลงทุนในบริษัทร่วม "
                    "+ หุ้นที่ไม่มีราคาตลาด รวม 9300 USD) ส่วนอื่นของยอดรวมเดิมนับเป็น 0"],
          "the flag names the filing that dropped the total and the filing whose lines are used", str(notes))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX6 E R2+R4+R5+R6 CROSS HOLDINGS SOLD STAKE OK")
