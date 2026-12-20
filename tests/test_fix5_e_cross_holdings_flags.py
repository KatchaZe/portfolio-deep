"""Round 5, review Q6 + Q7 (= UI X5): the card flags about cross-holdings lines.

Q6: a line counted as 0 (tagged by the newest filing only for its comparative date) was
named only in the provenance; the card was silent. For the aggregate (LongTermInvestments)
the provenance said "sold or written off", which is not what happened: the filing stopped
reporting the total.
Q7/X5: the carried-line flag was English, named the raw XBRL tag (57 characters that break
mid-word on the card) and gave the amount in the filer's currency with no code (DKK read
as dollars), with ISO dates naming a period end as "the ... filing".

Now (sources/sec_edgar.py, _share_of_assets): each carried or ended line raises a Thai flag
in the card's Data tab with a short name for the line, the amount with its currency code and
dates in the dashboard's style (31 พ.ค. 2025). An ended aggregate says the newest filing no
longer reports the total and which lines stand in for it."""
import contextlib
import copy
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from sources import sec_edgar                     # noqa: E402
from domain.facts import FinancialFacts           # noqa: E402
from tests._harness import check, cut_network     # noqa: E402

cut_network()
FIELD = "nonop_investments_to_assets"
EQM = "EquityMethodInvestments"
NONMKT = "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount"
K_END, Q_END = "2025-05-31", "2026-02-28"
TEN_K = dict(form="10-K", filed="2025-06-20", accn="K")
TEN_Q = dict(form="10-Q", filed="2026-03-20", accn="Q")
PREFIX = "เงินลงทุนนอกธุรกิจหลัก: "
CAMEL_TAG = re.compile(r"[A-Z][a-z]+[A-Z][A-Za-z]+")      # a raw XBRL tag such as EquityMethodInvestments


def _cf(rows, unit="USD", revenue=True):
    body = {}
    for tag, end, val, filing in rows:
        body.setdefault(tag, {"units": {unit: []}})["units"][unit].append(dict(end=end, val=val, **filing))
    for end, filing in ((K_END, TEN_K), (Q_END, TEN_Q)):
        body.setdefault("Assets", {"units": {unit: []}})["units"][unit].append(
            dict(end=end, val=100_000_000_000, **filing))
    if revenue:
        body["Revenues"] = {"units": {unit: [dict(start="2025-12-01", end=Q_END, val=50, **TEN_Q)]}}
    return {"facts": {"us-gaap": body}}


def _flags(rows, unit="USD"):
    """The card's flags (FinancialFacts.flags) about cross holdings, and the provenance."""
    ff = FinancialFacts("FLAGS")
    with contextlib.redirect_stdout(io.StringIO()):
        sec_edgar.populate(ff, _cf(rows, unit))
    return [f for f in ff.flags if f.startswith(PREFIX)], ff.provenance.get(FIELD) or ""


def _clean(flag):
    return not CAMEL_TAG.search(flag) and "carried" not in flag and "filing" not in flag


def test_ended_line_raises_a_thai_card_flag():
    flags, src = _flags([(EQM, K_END, 10e9, TEN_K), (EQM, K_END, 10e9, TEN_Q), (NONMKT, Q_END, 450e6, TEN_Q)])
    check(flags == [PREFIX + "เงินลงทุนในบริษัทร่วม นับเป็น 0 — งบ 28 ก.พ. 2026 แสดงบรรทัดนี้เฉพาะ"
                    "งวดเปรียบเทียบ (งบ 31 พ.ค. 2025: 10.00B USD) ไม่มีในงวดนี้ จึงถือว่าขายหรือตัดออกแล้ว"],
          "a sold stake: the card says it counts as 0 and why, not only the provenance", str(flags))
    check("counted as 0 (sold or written off)" in src, "the provenance still says it", src)


def test_carried_line_flag_is_thai_with_currency():
    flags, _ = _flags([(EQM, K_END, 4.17e9, TEN_K), (NONMKT, K_END, 2e9, TEN_K), (EQM, Q_END, 3e9, TEN_Q)],
                      unit="DKK")
    check(flags == [PREFIX + "หุ้นที่ไม่มีราคาตลาด 2.00B DKK ยกมาจากงบ 31 พ.ค. 2025 — งบ 28 ก.พ. 2026 "
                    "ไม่ได้แท็กบรรทัดนี้ ส่วนนี้อาจไม่เป็นปัจจุบัน"],
          "DKK filer: Thai, a short line name, the amount with DKK, Thai dates (was: the raw tag, "
          "'2.00B' with no currency, English)", str(flags))
    check(all(_clean(f) for f in flags), "no raw XBRL tag or English in the flag", str(flags))


def test_rest_of_aggregate_flag():
    flags, _ = _flags([("LongTermInvestments", K_END, 33e9, TEN_K), (EQM, K_END, 6e9, TEN_K),
                       (NONMKT, K_END, 2.9e9, TEN_K), (EQM, Q_END, 11.1e9, TEN_Q), (NONMKT, Q_END, 9.3e9, TEN_Q)])
    check(len(flags) == 1 and flags[0].startswith(PREFIX + "ส่วนอื่นของยอดรวมเงินลงทุนระยะยาว")
          and "24.10B USD ยกมาจากงบ 31 พ.ค. 2025" in flags[0] and _clean(flags[0]),
          "the carried part of an aggregate: a Thai name, not 'rest of LongTermInvestments'", str(flags))


def _msft_without_the_total():
    with open(os.path.join(config.FIXTURE_DIR, "MSFT", "sec_companyfacts.json"), encoding="utf-8") as fh:
        cf = json.load(fh)
    cf = copy.deepcopy(cf)
    u = cf["facts"]["us-gaap"]["LongTermInvestments"]["units"]["USD"]
    cf["facts"]["us-gaap"]["LongTermInvestments"]["units"]["USD"] = [e for e in u if e.get("end") != "2026-03-31"]
    with contextlib.redirect_stdout(io.StringIO()):
        return sec_edgar.extract(cf)


def test_ended_aggregate_is_not_called_sold():
    d = _msft_without_the_total()
    flags = [f for f in d.get("xbrl_flags") or [] if f.startswith(PREFIX)]
    src = d.get("nonop_source") or ""
    check(len(flags) == 1 and "ไม่รายงานยอดรวมเงินลงทุนระยะยาวแล้ว" in flags[0]
          and "ขาย" not in flags[0] and _clean(flags[0]),
          "MSFT with the 2026-03-31 total removed: the card says the newest filing no longer "
          "reports the total, not that 13.3B of securities were sold", str(flags))
    check("เงินลงทุนในบริษัทร่วม + หุ้นที่ไม่มีราคาตลาด รวม 20.40B USD" in flags[0]
          and "งบ 31 มี.ค. 2026" in flags[0],
          "and what was used instead: the two lines filed now and their sum", str(flags))
    check("sold or written off" not in src and "the total is no longer reported" in src,
          "the provenance does not say 'sold' for the aggregate either", src)


def test_smaller_aggregate_note_has_currency():
    flags = []
    x = sec_edgar._Xbrl(_cf([("LongTermInvestments", Q_END, 3e9, TEN_Q), (EQM, Q_END, 4e9, TEN_Q),
                             (NONMKT, Q_END, 2e9, TEN_Q)], unit="DKK", revenue=False)["facts"])
    at = sec_edgar._Anchor(Q_END, [])
    fn, ladder = sec_edgar.FIELD_LADDERS[FIELD]
    fn(x, ladder, at)
    flags = [n for n in at.notes if "smaller than its components" in n]
    check(len(flags) == 1 and "3.00B DKK" in flags[0] and "6.00B DKK" in flags[0],
          "the aggregate-below-components note gives its amounts with the currency code", str(flags))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX5 E Q6+Q7 CROSS HOLDINGS FLAGS OK")
