"""The equity bridge (review 2026-12-24, round 2): what is deducted before the common
shares, and the share count the rest is divided by.

Filed figures used: ORCL fixture (preferred 4,954M on 2026-02-28), CELH 10-Q of 2026-09-30
(Series A 852.4M / 550M and Series B 907.6M / 585M, carrying / liquidation), HCA 10-Q of
2026-09-30 (diluted 217.212M for the quarter, 222.197M for nine months, basic 214.592M),
TSLA covers (3,325.8M on 2025-10-16, 3,952.8M on 2026-10-15), MELI 2026-09-30 (17,400M owed
to customers in srt:PayablesToCustomers, 14,559M restricted cash)."""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                             # noqa: E402
from domain import relative                               # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from domain.facts import FinancialFacts, claims_before_common, share_count   # noqa: E402
from sources import sec_edgar as S                        # noqa: E402
from sources import sec_gap                               # noqa: E402
from tests._harness import check, run_suite               # noqa: E402

CF = json.load(open(os.path.join(config.FIXTURE_DIR, "MSFT", "sec_companyfacts.json")))
ORCL = json.load(open(os.path.join(config.FIXTURE_DIR, "ORCL", "sec_companyfacts.json")))
DAY = S._Xbrl(CF["facts"]).latest("Assets")["end"]
QUARTER = next(e for e in S._Xbrl(CF["facts"]).entries(S.SHARES_DILUTED, S.SHARES)
               if e["end"] == DAY and S._span(e) < 100)


def _entry(val, end=DAY, start=None, unit="USD"):
    e = {"end": end, "val": val, "accn": QUARTER["accn"], "fy": 2026, "fp": "Q3",
         "form": "10-Q", "filed": QUARTER["filed"]}
    return dict(e, start=start) if start else e


def _with(rows, base=CF):
    """MSFT's companyfacts with concepts replaced: {tag or ns:tag: [entries]}."""
    cf = copy.deepcopy(base)
    for name, entries in rows.items():
        ns, tag = name.split(":") if ":" in name else ("us-gaap", name)
        unit = "shares" if "Shares" in tag and "Dividends" not in tag else "USD"
        cf["facts"].setdefault(ns, {})[tag] = {"units": {unit: entries}}
    return cf


COVER = "dei:EntityCommonStockSharesOutstanding"
BEFORE, AFTER = "2026-01-23", "2026-04-23"          # the covers around the quarter that ends on DAY


def _shares(diluted, basic, before, after, **more):
    """extract() of MSFT with one quarter's averages and the covers filed before and after it."""
    q = QUARTER["start"]
    return S.extract(_with({S.SHARES_DILUTED: [_entry(diluted, start=q)], S.SHARES_BASIC: [_entry(basic, start=q)],
                            COVER: [_entry(before, end=BEFORE), _entry(after, end=AFTER)],
                            **{k: [_entry(v, start=q)] for k, v in more.items()}}))


def test_the_quarter_average_beats_the_year_to_date_average():
    ytd = _entry(222.197e6, start="2025-07-01")
    out = S.extract(_with({S.SHARES_DILUTED: [ytd, _entry(217.212e6, start=QUARTER["start"])],
                           "dei:EntityCommonStockSharesOutstanding": [_entry(208.9e6, end="2026-04-23")]}))
    check(out["shares_diluted"] == 217.212e6, "HCA: 217.2M, not the nine-month 222.2M", str(out["shares_diluted"]))


def _now(basic, before, after):
    """The average moved by what the cover did from the quarter's middle day (2026-02-15, 23 of
    the 90 days between the two covers) to the second cover."""
    return basic + (after - before) * 67 / 90


def test_current_count_is_the_average_moved_by_the_cover_plus_dilution():
    out = _shares(217.212e6, 214.592e6, 216.5e6, 208.9e6)
    want = _now(214.592e6, 216.5e6, 208.9e6) + 2.62e6
    check(abs(out["shares_current"] - want) < .05e6 and abs(want - 211.55e6) < .05e6,
          "HCA: 214.6M on average, 5.7M bought back since, 2.62M dilution", f"{out['shares_current']} {want}")


def test_shares_only_one_of_the_two_counts():
    # LLY 2026-09-30: an employee trust of 50M is on every cover and in no average
    out = _shares(893.4e6, 891.9e6, 941.4e6, 940.7e6)
    check(abs(out["shares_current"] - 892.9e6) < .1e6, "LLY: 892.9M, not 5% more", str(out["shares_current"]))
    # TSLA 2026-09-30: restricted award shares on both covers; 301M of dilution
    out = _shares(3541e6, 3240e6, 3949.5e6, 3952.8e6)
    check(abs(out["shares_current"] - 3543.5e6) < 1e6, "TSLA: the award is not counted", str(out["shares_current"]))
    check(not any("cover-page" in f for f in out["xbrl_flags"]), "and nothing is held")
    # RKLB 2026-09-30: 41M of participating preferred in the average, on no cover
    out = _shares(652.3e6, 652.3e6, 598.4e6, 632.0e6)
    check(abs(out["shares_current"] - _now(652.3e6, 598.4e6, 632.0e6)) < .5e6 and out["shares_current"] > 670e6,
          "RKLB: they stay in, beside what was issued since", str(out["shares_current"]))


def test_convertible_preferred_is_one_claim_not_two():
    q = QUARTER["start"]
    rows = {S.SHARES_DILUTED: [_entry(100e6, start=q)], S.SHARES_BASIC: [_entry(90e6, start=q)],
            S.SHARES_FROM_PREFERRED: [_entry(6e6, start=q)],
            COVER: [_entry(91e6, end=BEFORE), _entry(91e6, end=AFTER)]}
    out = S.extract(_with({**rows, "PreferredStockValue": [_entry(500e6)]}))
    check(abs(out["shares_current"] - 94e6) < 1, "deducted: its 6M shares are not added", str(out["shares_current"]))
    out = S.extract(_with(rows))
    check(out["shares_current"] is None and out["shares_diluted"] == 100e6,
          "no balance deducted: the filed diluted average, all 10M in it", str(out["shares_current"]))
    out = S.extract(_with({**rows, "PreferredStockValue": [_entry(4000)]}))
    check(out["shares_current"] is None, "$4,000 of par deducted (RKLB): the shares stay, they are the claim",
          str(out["shares_current"]))


def _count(rows, splits=None, eps=None):
    """[(tag, value, start, end)] -> extract() of MSFT with those share facts and covers.
    `eps`: diluted EPS of the newest quarter (a loss files no dilution)."""
    cf = _with({COVER: []})
    for tag in {r[0] for r in rows}:
        ns, name = tag.split(":") if ":" in tag else ("us-gaap", tag)
        cf["facts"][ns][name] = {"units": {"shares": [_entry(v, end=e, start=s) for t, v, s, e in rows if t == tag]}}
    if eps is not None:
        for e in cf["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]:
            if (e.get("start"), e["end"]) == (QUARTER["start"], DAY):
                e["val"] = eps
    return S.extract(cf, splits)


def test_a_loss_quarter_still_owes_its_options():
    # HIMS: a loss in each quarter of 2026, 9.9% of dilution in Q3 2025, 14.8% in fiscal 2025
    q = QUARTER["start"]
    now = [(S.SHARES_DILUTED, 100e6, q, DAY), (S.SHARES_BASIC, 100e6, q, DAY)]
    year = [(S.SHARES_DILUTED, 114.8e6, "2025-01-01", "2025-12-31"), (S.SHARES_BASIC, 100e6, "2025-01-01", "2025-12-31")]
    quarter = [(S.SHARES_DILUTED, 219.8e6, "2025-07-01", "2025-09-30"), (S.SHARES_BASIC, 200e6, "2025-07-01", "2025-09-30")]
    old = [(S.SHARES_DILUTED, 120e6, "2024-10-01", "2024-12-31"), (S.SHARES_BASIC, 100e6, "2024-10-01", "2024-12-31")]
    out = _count(now + year + quarter, eps=-1.0)
    check(abs(out["shares_current"] - 109.9e6) < 1, "a quarter's rate for a quarter, not the year's", str(out["shares_current"]))
    check(any("9.9% of the period to 2025-09-30" in f for f in out["xbrl_flags"]), "and the card says whose rate it is")
    out = _count(now + year, eps=-1.0)
    check(abs(out["shares_current"] - 114.8e6) < 1, "only a year shows any: the year's", str(out["shares_current"]))
    out = _count(now + old, eps=-1.0)
    check(out["shares_current"] is None and any("nor does any period in the year before" in f for f in out["xbrl_flags"]),
          "dilution of more than a year ago is not today's, and the card says none is counted", str(out["shares_current"]))
    out = _count(now + quarter, eps=1.0)
    check(out["shares_current"] is None and not any("dilution" in f for f in out["xbrl_flags"]),
          "a profit with no dilution has none (MELI, fiscal 2024)", str(out["shares_current"]))
    out = _count(now + [(t, v * 10, a, b) for t, v, a, b in quarter], eps=-1.0)
    check(abs(out["shares_current"] - 109.9e6) < 1, "1:20 reverse split since: 9.9% of 100M, not 198M", str(out["shares_current"]))


def test_an_annual_report_reads_the_last_quarter():
    # a 10-K files no fourth-quarter average; HCA buys back 8% a year
    y, q3 = ("2025-04-01", DAY), ("2025-10-01", "2025-12-31")
    rows = [(S.SHARES_DILUTED, 104e6, *y), (S.SHARES_BASIC, 103e6, *y), (S.SHARES_DILUTED, 101e6, *q3), (S.SHARES_BASIC, 100e6, *q3),
            (COVER, 101e6, None, "2025-10-23"), (COVER, 99e6, None, BEFORE), (COVER, 97e6, None, AFTER)]
    out = _count(rows)
    then = 101e6 - 2e6 * 24 / 92                                          # 2025-11-16, from 2025-10-23 to 2026-01-23
    check(abs(out["shares_current"] - (100e6 + (97e6 - then) + 1e6)) < 2e4, "100M in the last quarter, less 3.5M since",
          f"{out['shares_current']} {then}")
    out = _count(rows[:2] + rows[4:] + [(COVER, 103.5e6, None, "2025-07-24")])
    then = 103.5e6 - 2.5e6 * 68 / 91                                      # 2025-09-30, half way through the year
    check(abs(out["shares_current"] - (103e6 + (97e6 - then) + 1e6)) < 2e4, "no quarter filed: the year's average, less 4.6M",
          str(out["shares_current"]))


def test_convertible_notes_are_debt_not_shares_too():
    # TMDX: 455M of notes in total debt, 4.9M shares of them in the diluted count
    q = QUARTER["start"]
    now = [(S.SHARES_DILUTED, 117.7e6, q, DAY), (S.SHARES_BASIC, 100e6, q, DAY)]
    old = ("2025-07-01", "2025-09-30")
    left_out = [(S.SHARES_DILUTED, 105.3e6, *old), (S.SHARES_BASIC, 100e6, *old)]

    def count(rows, interest=(), eps=None):
        cf = _with({COVER: []})
        for e in cf["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]:
            if eps is not None and (e.get("start"), e["end"]) == (q, DAY):
                e["val"] = eps
        for tag in {r[0] for r in rows}:
            cf["facts"]["us-gaap"][tag] = {"units": {"shares": [_entry(v, end=e, start=s) for t, v, s, e in rows if t == tag]}}
        cf["facts"]["us-gaap"][S.CONVERT_INTEREST[1]] = {"units": {"USD": [_entry(v, end=e, start=s) for v, s, e in interest]}}
        return S.extract(cf)

    out = count(now + left_out, [(1.8e6, q, DAY), (0, *old)])
    check(abs(out["shares_current"] - 105.3e6) < 1, "the rate of the quarter that left them out", str(out["shares_current"]))
    check(any("convertible notes are deducted as debt" in f for f in out["xbrl_flags"]), "and the card says so")
    out = count(now + [(S.SHARES_FROM_DEBT, 12e6, q, DAY)])
    check(abs(out["shares_current"] - 105.7e6) < 1, "the filed count of their shares first", str(out["shares_current"]))
    cf_loss = [(S.SHARES_DILUTED, 100e6, q, DAY), (S.SHARES_BASIC, 100e6, q, DAY)]
    last = ("2025-10-01", "2025-12-31")
    held = [(S.SHARES_DILUTED, 117.7e6, *last), (S.SHARES_BASIC, 100e6, *last)]
    out = count(cf_loss + held + left_out, [(1.8e6, *last), (0, *old)], eps=-1.0)
    check(abs(out["shares_current"] - 105.3e6) < 1, "a loss looks back to a rate without the notes too", str(out["shares_current"]))
    out = count(now + [(t, v, "2024-07-01", "2024-09-30") for t, v, *_ in left_out], [(1.8e6, q, DAY), (0, "2024-07-01", "2024-09-30")])
    check(abs(out["shares_current"] - 105.3e6) < 1, "18 months back still tells", str(out["shares_current"]))
    for note, rows, interest in (
            ("no interest added back: no notes in the count", now + left_out, [(0, q, DAY), (0, *old)]),
            ("no quarter left them out: nothing to go by", now + left_out, [(1.8e6, q, DAY), (1.8e6, *old)])):
        out = count(rows, interest)
        check(out["shares_current"] is None and out["shares_diluted"] == 117.7e6, note, str(out["shares_current"]))


def test_contingent_consideration_is_owed_ahead_of_common():
    cur, non = S.CONTINGENT_PARTS
    k = "2025-12-31"
    plain = S.extract(copy.deepcopy(CF))
    check(plain["contingent_consideration"] is None, "none filed")
    # ABBV: 3,455M + 21,919M, in the 10-K only
    out = S.extract(_with({cur: [_entry(3455e6, end=k)], non: [_entry(21919e6, end=k)]}))
    check(out["contingent_consideration"] == 25374e6, "current + noncurrent", str(out["contingent_consideration"]))
    check(out["capital_beside_equity"] - plain["capital_beside_equity"] == 25374e6, "and part of the capital that earns")
    check(any("contingent consideration 25,374M at 2025-12-31" in f for f in out["xbrl_flags"]), "and on the card")
    out = S.extract(_with({S.CONTINGENT_TOTAL: [_entry(1800e6, end=k)], cur: [_entry(95e6, end=k), _entry(73e6)],
                           non: [_entry(1695e6, end=k), _entry(2308e6)]}))
    check(out["contingent_consideration"] == 2381e6, "PFE: the newest balance sheet", str(out["contingent_consideration"]))
    out = S.extract(_with({S.CONTINGENT_TOTAL: [_entry(1800e6, end=k), _entry(0)]}))
    check(out["contingent_consideration"] is None, "settled since: nothing owed", str(out["contingent_consideration"]))
    out = S.extract(_with({S.CONTINGENT_TOTAL: [_entry(1800e6, end="2023-12-31")]}))
    check(out["contingent_consideration"] is None, "last filed over two years ago")
    f = _facts(minority_interest=1e9, preferred_stock=2e9, contingent_consideration=4e9)
    check(claims_before_common(f) == 7e9, "deducted beside the other claims")


def test_a_split_around_the_filing():
    q, filed = QUARTER["start"], QUARTER["filed"]
    assert DAY < "2026-04-10" < AFTER < "2026-04-26" < filed < "2026-06-01", filed
    for note, split, avg, before, after, want in (
            ("2:1 before the quarter", ("2025-12-15", 2.0), 200e6, 200e6, 200e6, 204e6),
            ("3:2 before the cover: the filing restated its averages", ("2026-04-10", 1.5), 150e6, 100e6, 150e6, 153e6),
            ("1:10 before the cover", ("2026-04-10", 0.1), 10e6, 100e6, 10e6, 10.2e6),
            ("3:2 between the cover and the filing: the averages are restated, the cover is not",
             ("2026-04-26", 1.5), 150e6, 100e6, 100e6, 153e6),
            ("2:1 after the filing: the price is on the new shares", ("2026-06-01", 2.0), 100e6, 100e6, 100e6, 204e6)):
        out = _count([(S.SHARES_DILUTED, avg * 1.02, q, DAY), (S.SHARES_BASIC, avg, q, DAY),
                      (COVER, before, None, BEFORE), (COVER, after, None, AFTER)], splits=[split])
        check(abs((out["shares_current"] or out["shares_diluted"]) - want) < 1, note, str(out["shares_current"]))
    out = _count([(S.SHARES_DILUTED, 102e6, q, DAY), (S.SHARES_BASIC, 100e6, q, DAY),
                  (COVER, 100e6, None, BEFORE), (COVER, 200e6, None, AFTER)])
    check(out["shares_current"] is None, "not named: a cover that doubles is not a change to read", str(out["shares_current"]))


def test_a_two_class_filer():
    q = QUARTER["start"]
    rows = [(S.SHARES_DILUTED, 125e6, q, DAY), (S.SHARES_BASIC, 100e6, q, DAY)]
    cover = lambda a, b, day: [(COVER, a, None, day), (COVER, b, None, day)]           # noqa: E731
    out = _count(rows + cover(100e6, 25e6, BEFORE) + cover(100e6, 25e6, AFTER))
    check(out["shares_current"] is None and out["shares_diluted"] == 125e6,
          "basic is class A alone, the cover both: 125M, not 150M", str(out["shares_current"]))
    out = _count(rows + cover(100e6, 25e6, BEFORE) + cover(98e6, 25e6, AFTER))
    check(abs(out["shares_current"] - _now(125e6, 125e6, 123e6)) < 1e4, "2M bought back leave it", str(out["shares_current"]))


def test_par_and_paid_in_capital_are_different_lines():
    k = "2025-06-30"
    out = S.extract(_with({"PreferredStockValue": [_entry(1000, end=k)],
                           "PreferredStockIncludingAdditionalPaidInCapital": [_entry(780e6)],
                           "PreferredStockLiquidationPreferenceValue": [_entry(800e6, end=k)]}))
    check(out["preferred_stock"] == 780e6, "liquidation / par of the 10-K is not a rate for the 10-Q's line",
          str(out["preferred_stock"]))


def test_counts_that_cannot_be_compared_are_left_alone():
    q = QUARTER["start"]
    rows = {S.SHARES_DILUTED: [_entry(100e6, start=q)], S.SHARES_BASIC: [_entry(99e6, start=q)],
            "dei:EntityCommonStockSharesOutstanding": [_entry(98e6, end="2026-04-23")]}
    foreign = _with(rows)
    for node in foreign["facts"]["us-gaap"].values():
        for arr in node["units"].values():
            for e in arr:
                e["form"] = {"10-K": "20-F", "10-Q": "6-K"}.get(e.get("form"), e.get("form"))
    x = S._Xbrl(foreign["facts"])
    x.dei = foreign["facts"]["dei"]
    check(x.foreign and S._current_shares(x, {"shares_diluted": 100e6}) == (None, []),
          "a 20-F filer: ordinary shares, the price is per depositary share")
    x = S._Xbrl(_with(rows)["facts"])
    check(S._current_shares(x, {"shares_diluted": 1e8, "shares_scale_restated": 1000}) == (None, []),
          "a count restated from thousands")
    from pipeline import normalize
    ff = _facts(shares_diluted=5000e6, shares_current=5000e6, market_cap=100e9, price=100.0)
    getattr(normalize, "_resolve_shares")(ff)
    check(ff.shares_current is None and ff.shares_diluted == 1000e6,
          "an ADR's ordinary shares are dropped in both fields", f"{ff.shares_current} {ff.shares_diluted}")


def test_a_jump_in_the_cover_is_held_at_five_percent():
    # TSLA, the quarter its award was issued: 3,325.8M to 3,752.4M on the cover
    out = _shares(3526e6, 3227e6, 3325.8e6, 3752.4e6)
    check(abs(out["shares_current"] - (3227e6 * 1.05 + 299e6)) < 1, "5%, not 10%", str(out["shares_current"]))
    check(any("cover-page shares moved +9.8%" in f and "held at +5%" in f for f in out["xbrl_flags"]),
          "and the card says so", str([f for f in out["xbrl_flags"] if "cover" in f]))
    low = _shares(100e6, 99e6, 99e6, 85e6)["shares_current"]
    check(abs(low - (99e6 * .95 + 1e6)) < 1, "a large buyback moves it 5% too", str(low))


def test_no_cover_to_read_a_change_from():
    q = QUARTER["start"]
    rows = [(S.SHARES_DILUTED, 102e6, q, DAY), (S.SHARES_BASIC, 100e6, q, DAY)]
    for note, covers in (("none", []), ("only today's", [(COVER, 104e6, None, AFTER)]),
                         ("the one before is a year old", [(COVER, 99e6, None, "2025-04-23"), (COVER, 104e6, None, AFTER)]),
                         ("unchanged, and one eight months on is another period's",
                          [(COVER, 99e6, None, BEFORE), (COVER, 99e6, None, AFTER), (COVER, 103e6, None, "2026-12-01")])):
        out = _count(rows + covers)
        check(out["shares_current"] is None and out["shares_diluted"] == 102e6, note + ": the filed diluted average",
              str(out["shares_current"]))
    out = _count(rows + [(COVER, 130e6, None, AFTER)])
    check(out["shares_current"] is None and any("no earlier cover tells why" in f for f in out["xbrl_flags"]),
          "a new listing's cover 30% above its average: the average, and the card says so")


def test_real_filings_msft_and_orcl():
    m = S.extract(copy.deepcopy(CF))
    check(abs(m["shares_current"] - (7426e6 + (7428434704 - 7425629076) * 67 / 91 + 19e6)) < 1,
          "MSFT: 7,426M on average, 2.1M issued since, 19M of dilution", str(m["shares_current"]))
    check(m["preferred_stock"] is None and not any("preferred stock" in f for f in m["xbrl_flags"]),
          "MSFT has no preferred: nothing deducted, nothing said")
    o = S.extract(copy.deepcopy(ORCL))
    check(o["preferred_stock"] == 4954e6, "ORCL: 4,954M of preferred read from its balance sheet",
          str(o["preferred_stock"]))


def test_the_higher_of_carrying_and_liquidation():
    div = {"PreferredStockDividendsIncomeStatementImpact": [_entry(14.3e6, start=QUARTER["start"])]}
    book, liq = S.MEZZANINE_BOOK[0], S.MEZZANINE_LIQUIDATION[0]
    out = S.extract(_with({book: [_entry(1760e6)], liq: [_entry(1135e6)]}))
    check(out["preferred_stock"] == 1760e6, "CELH: carrying 1,760M is above liquidation 1,135M")
    out = S.extract(_with({"ConvertiblePreferredStockNonredeemableOrRedeemableIssuerOptionValue": [_entry(18023e6)]}))
    check(out["preferred_stock"] == 18023e6, "GOOGL: 18,023M of mandatory convertible, under its own tag", str(out["preferred_stock"]))
    out = S.extract(_with({"PreferredStockValue": [_entry(1e6)],
                           "PreferredStockLiquidationPreferenceValue": [_entry(500e6)]}))
    check(out["preferred_stock"] == 500e6, "preferred carried at par: its liquidation preference")
    old = "2025-06-30"
    out = S.extract(_with({"PreferredStockValue": [_entry(2e6, end=old), _entry(1e6)],
                           "PreferredStockLiquidationPreferenceValue": [_entry(500e6, end=old)]}))
    check(out["preferred_stock"] == 250e6, "half redeemed since the 10-K: half its liquidation preference",
          str(out["preferred_stock"]))
    out = S.extract(_with({book: [_entry(900e6)]}))
    check(out["preferred_stock"] is None, "temporary equity with no sign of preferred is not deducted")
    out = S.extract(_with({book: [_entry(900e6)], liq: [_entry(700e6, end="2019-06-30")]}))
    check(out["preferred_stock"] is None, "nor with a liquidation preference last filed in 2019", str(out["preferred_stock"]))
    out = S.extract(_with({book: [_entry(900e6)], **div}))
    check(out["preferred_stock"] == 900e6, "with a preferred dividend it is")
    out = S.extract(_with({book: [_entry(900e6)], "PreferredStockValue": [_entry(100e6)], **div}))
    check(out["preferred_stock"] == 100e6, "unless permanent preferred explains the dividend", str(out["preferred_stock"]))
    out = S.extract(_with({book: [_entry(900e6)], "PreferredStockDividendsAndOtherAdjustments":
                           [_entry(14.3e6, start=QUARTER["start"])]}))
    check(out["preferred_stock"] is None, "accretion booked with 'other adjustments' is no evidence")
    out = S.extract(_with({"PreferredStockValue": [_entry(1000)],
                           "PreferredStockIncludingAdditionalPaidInCapital": [_entry(800e6)]}))
    check(out["preferred_stock"] == 800e6, "par beside paid-in capital: the 800M", str(out["preferred_stock"]))


def test_an_old_balance_is_never_used_and_the_gap_is_said():
    out = S.extract(_with({S.MEZZANINE_BOOK[0]: [_entry(824.488e6, end="2025-06-30")],
                           "PreferredStockDividendsIncomeStatementImpact":
                               [_entry(14.3e6, start=QUARTER["start"])]}))
    check(out["preferred_stock"] is None, "CELH before the class read: the 2025-06-30 balance is not today's")
    check(any(f.startswith("DATA[warn] preferred stock") for f in out["xbrl_flags"]),
          "a booked preferred dividend with no balance is a warning", str(out["xbrl_flags"]))


def test_a_filed_zero_is_checked_before_it_is_believed():
    zero = _with({"PreferredStockValue": [_entry(0)],
                  "PreferredStockDividendsIncomeStatementImpact": [_entry(14.3e6, start=QUARTER["start"])]})
    filing = {"accn": "0001-26-1", "primary": "x-20260331.htm", "form": "10-Q", "filed": "2026-05-05"}
    said = lambda o: any(f.startswith("DATA[warn] preferred stock") for f in o["xbrl_flags"])     # noqa: E731
    out = S.extract(sec_gap._fill_preferred("1", zero, filing, {}, None, _Fetch(_instance(ROWS)), 5, None))
    check(out["preferred_stock"] == 1760e6, "none of the permanent kind, 1,760M redeemable per series: read",
          str(out["preferred_stock"]))
    out = S.extract(sec_gap._fill_preferred("1", zero, filing, {}, None, _Fetch(_instance([])), 5, None))
    check(out["preferred_stock"] is None and not said(out), "nothing in the filing either: redeemed, no warning")
    check(said(S.extract(zero)), "the filing not read: the warning stays")


CELH_XML = '''<?xml version="1.0" encoding="utf-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:us-gaap="http://fasb.org/us-gaap/2026"
 xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:celh="http://celsius.com/20260930">
%s<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>%s</xbrli:xbrl>'''


def _instance(rows):
    """rows: [(tag, value, day, [(axis, member)])]."""
    ctx, facts = "", ""
    for i, (tag, val, day, dims) in enumerate(rows):
        seg = "".join(f'<xbrldi:explicitMember dimension="{a}">{m}</xbrldi:explicitMember>' for a, m in dims)
        ctx += (f'<xbrli:context id="c{i}"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>'
                f'<xbrli:segment>{seg}</xbrli:segment></xbrli:entity><xbrli:period><xbrli:instant>{day}'
                f'</xbrli:instant></xbrli:period></xbrli:context>')
        facts += f'<us-gaap:{tag} contextRef="c{i}" unitRef="usd" decimals="-3">{val:.0f}</us-gaap:{tag}>'
    return (CELH_XML % (ctx, facts)).encode()


A = ("us-gaap:StatementClassOfStockAxis", "us-gaap:SeriesAPreferredStockMember")
B = ("us-gaap:StatementClassOfStockAxis", "us-gaap:SeriesBPreferredStockMember")
ROWS = [(S.MEZZANINE_BOOK[0], 852.4e6, DAY, [A]), (S.MEZZANINE_BOOK[0], 907.6e6, DAY, [B]),
        (S.MEZZANINE_LIQUIDATION[0], 550e6, DAY, [A]), (S.MEZZANINE_LIQUIDATION[0], 585e6, DAY, [B]),
        (S.MEZZANINE_BOOK[0], 824.5e6, "2025-12-31", [A]),
        (S.MEZZANINE_BOOK[0], 852.4e6, DAY, [A, ("us-gaap:StatementEquityComponentsAxis", "x:y")])]


def test_a_balance_filed_per_series_is_summed():
    def sums(rows, tag=S.MEZZANINE_BOOK[0]):
        out = sec_gap.class_sums(_instance(rows), S.PREFERRED_TAGS, "a", "10-Q", "2026-11-05")["us-gaap"]
        return {e["end"]: e["val"] for e in out[tag]["units"]["USD"]}

    check(sums(ROWS) == {DAY: 1760e6, "2025-12-31": 824.5e6}, "CELH: 852.4 + 907.6, and last year's, one axis only",
          str(sums(ROWS)))
    check(sums(ROWS, S.MEZZANINE_LIQUIDATION[0]) == {DAY: 1135e6}, "550 + 585")
    axis = "us-gaap:StatementClassOfStockAxis"
    for note, member, val in (("a total under the general member", "us-gaap:PreferredStockMember", 1760e6),
                              ("a rounded total under the filer's own", "celh:AllSeriesMember", 1760.013e6)):
        got = sums(ROWS[:2] + [(S.MEZZANINE_BOOK[0], val, DAY, [(axis, member)])])
        check(got == {DAY: 1760e6}, note + " is not one more series", str(got))
    for note, rows, want in (
            ("one series, tagged twice, counts once", [("us-gaap:PreferredStockMember", 852.4e6)], 852.4e6),
            ("a total beside one of its series is the total", [("us-gaap:PreferredStockMember", 1760e6)], 1760e6),
            ("a series called convertible is a series", [("us-gaap:ConvertiblePreferredStockMember", 907.6e6)], 1760e6),
            ("redeemable common is not preferred", [("us-gaap:CommonClassAMember", 300e6)], 852.4e6),
            ("preferred that converts into common is", [("x:PreferredStockConvertibleIntoCommonStockMember", 300e6)],
             1152.4e6),
            ("two series of one size are two", [("us-gaap:SeriesBPreferredStockMember", 852.4e6)], 1704.8e6),
            ("a series the size of the others together is one more",
             [("us-gaap:SeriesBPreferredStockMember", 500e6), ("us-gaap:SeriesCPreferredStockMember", 352.4e6)],
             1704.8e6),
            ("two series named in one member are their total",
             [("us-gaap:SeriesBPreferredStockMember", 600e6), ("x:SeriesAAndSeriesBPreferredStockMember", 1452.4e6)],
             1452.4e6),
            ("fixed-to-floating is one series",
             [("x:SeriesEFixedToFloatingRateNonCumulativePreferredStockMember", 852.4e6)], 1704.8e6),
            ("redeemable and convertible is one series",
             [("x:SeriesBRedeemableAndConvertiblePreferredStockMember", 852.4e6)], 1704.8e6),
            ("series A to C is a total", [("us-gaap:SeriesBPreferredStockMember", 600e6),
                                          ("x:SeriesAThroughCPreferredStockMember", 1452.4e6)], 1452.4e6),
            ("a series named by its rate is a series", [("x:Series800PercentPreferredStockMember", 852.4e6)], 1704.8e6)):
        got = sums([ROWS[0]] + [(S.MEZZANINE_BOOK[0], v, DAY, [(axis, m)]) for m, v in rows])
        check(got == {DAY: want}, note, str(got))


class _Fetch:
    def __init__(self, xml):
        self.xml, self.urls = xml, []

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        if self.xml is None:
            raise OSError("503")
        return type("R", (), {"status_code": 200, "content": self.xml, "raise_for_status": lambda s: None})()


def test_the_filing_is_read_only_when_the_balance_is_missing():
    filing = {"accn": "0001-26-1", "primary": "celh-20260930.htm", "form": "10-Q", "filed": "2026-11-05"}
    args = ({}, None)
    need = _with({"PreferredStockDividendsIncomeStatementImpact": [_entry(14.3e6, start=QUARTER["start"])]})
    web = _Fetch(_instance(ROWS))
    out = S.extract(sec_gap._fill_preferred("0001341766", need, filing, *args, web, 5, None))
    check(out["preferred_stock"] == 1760e6 and len(web.urls) == 1, "one read, 1,760M deducted",
          f"{out['preferred_stock']} {web.urls}")
    web = _Fetch(_instance(ROWS))
    check(sec_gap._fill_preferred("0000789019", CF, filing, *args, web, 5, None) is CF and not web.urls,
          "MSFT: no preferred dividend, no read")
    out = S.extract(sec_gap._fill_preferred("0001341766", need, filing, *args, _Fetch(None), 5, None))
    check(out["preferred_stock"] is None and any("DATA[warn] preferred stock" in f for f in out["xbrl_flags"]),
          "a failed read deducts nothing and says so")


def test_the_refresh_reads_it_on_its_way_in():
    need = _with({"PreferredStockDividendsIncomeStatementImpact": [_entry(14.3e6, start=QUARTER["start"])]})
    feed = {"sic": "2086", "sicDescription": "BEVERAGES", "filings": {"recent": {
        "form": ["10-Q"], "filingDate": [QUARTER["filed"]], "reportDate": [DAY],
        "accessionNumber": [QUARTER["accn"]], "primaryDocument": ["celh-20260930.htm"]}}}
    web = _Fetch(_instance(ROWS))
    read = web.get
    web.get = lambda url, headers=None, timeout=None: (
        type("R", (), {"json": lambda s: feed, "raise_for_status": lambda s: None})()
        if "submissions" in url else read(url))
    out = S.extract(sec_gap.complete("1341766", need, "ua", requests_mod=web))
    check(out["preferred_stock"] == 1760e6, "sec_gap.complete, the call every refresh makes", str(out["preferred_stock"]))


def _facts(**kw):
    ff = FinancialFacts(ticker="TEST", company="T")
    ff.price, ff.beta, ff.market_cap = 100.0, 1.0, 100e9
    ff.revenue, ff.operating_income, ff.net_income = 50e9, 10e9, 8e9
    ff.eps_gaap, ff.shares_diluted = 8.0, 1000e6
    ff.total_debt, ff.cash, ff.equity = 10e9, 5e9, 40e9
    ff.capex, ff.dep_amort, ff.tax_expense, ff.income_before_tax = 3e9, 2e9, 2e9, 10e9
    ff.revenue_annuals = [46e9, 43e9, 40e9, 38e9]
    ff.growth_lt = 0.08
    for k, v in kw.items():
        setattr(ff, k, v)
    return ff


def _value(**kw):
    return E.DeepV82Engine().evaluate(_facts(**kw), rf=0.045)


def test_every_dollar_of_preferred_leaves_the_common_equity():
    base, pref = _value(), _value(preferred_stock=10e9)
    check(base.anchor_method == "FCFF DCF", "fixture: valued on the DCF", base.anchor_method)
    check(abs((base.fv_dcf - pref.fv_dcf) - 10.0) < 0.02, "$10B over 1,000M shares is $10 a share",
          f"{base.fv_dcf} {pref.fv_dcf}")
    both = _value(preferred_stock=10e9, minority_interest=5e9)
    check(abs((base.fv_dcf - both.fv_dcf) - 15.0) < 0.02, "beside noncontrolling interest, not instead of it")
    check(claims_before_common(_facts(preferred_stock=10e9, minority_interest=5e9)) == 15e9
          and claims_before_common(_facts()) == 0, "one accessor for both claims")


def test_value_per_share_uses_todays_count_and_eps_the_average():
    base, fewer = _value(), _value(shares_current=960e6)
    check(abs(fewer.fv_dcf - base.fv_dcf / 0.96) < 0.02, "960M shares: value per share / 0.96",
          f"{base.fv_dcf} {fewer.fv_dcf}")
    check(fewer.fv_peg == base.fv_peg, "PEG runs on earnings per average share", f"{base.fv_peg} {fewer.fv_peg}")
    check(share_count(_facts(shares_current=960e6)) == 960e6 and share_count(_facts()) == 1000e6,
          "no current count: the diluted average")


def test_peer_ev_carries_the_same_claims():
    x = {"currency": "USD", "revenue": 50e9, "operating_income": 10e9, "shares_diluted": 1000e6,
         "latest_period_end": "2026-09-30", "revenue_annuals_dated": [["2025-12-31", 46e9], ["2024-12-31", 43e9]]}
    kw = dict(price=100.0, price_date="2026-12-23", today="2026-12-24")
    ev = lambda **m: relative.point("T", dict(x, **m), **kw)[0]["ev"]        # noqa: E731
    check(ev(preferred_stock=4e9) - ev() == 4e9, "a peer's EV includes its preferred")
    check(ev(shares_current=900e6) == 90e9, "and its market cap runs on today's count", str(ev(shares_current=900e6)))


def test_meli_client_funds_are_read_from_the_srt_namespace():
    base = S.extract(copy.deepcopy(CF))
    out = S.extract(_with({"srt:PayablesToCustomers": [_entry(17_400e6)],
                           "RestrictedCashAndCashEquivalentsAtCarryingValue": [_entry(14_559e6)]}))
    check(abs(base["cash"] - out["cash"] - 2_841e6) < 1, "2,841M of customer money leaves cash",
          str(base["cash"] - out["cash"]))


def test_capital_holds_every_claim_the_bridge_deducts():
    day, prior = DAY, "2025-06-30"
    div = {"PreferredStockDividendsIncomeStatementImpact": [_entry(14.3e6, start=QUARTER["start"])]}
    out = S.extract(_with({S.MEZZANINE_BOOK[0]: [_entry(824e6, end="2024-06-30"), _entry(1760e6)],
                           S.MEZZANINE_LIQUIDATION[0]: [_entry(550e6, end="2024-06-30"), _entry(1135e6)],
                           "MinorityInterest": [_entry(300e6, end=prior), _entry(400e6)], **div}))
    check(out["capital_beside_equity"] == 2160e6, "1,760M preferred + 400M noncontrolling interest",
          str(out["capital_beside_equity"]))
    ic = out["ic_components_dated"]
    check(ic[prior].get("beside_equity") == 2060e6, "a year between two readings takes the nearer one",
          str(ic[prior]))
    check("beside_equity" not in ic["2023-06-30"], "nothing before the preferred was issued")
    check(ic[prior]["equity"] == S.extract(copy.deepcopy(CF))["ic_components_dated"][prior]["equity"],
          "equity itself stays as filed (the Bigdata.com cross-check compares it)")
    total = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
    cf = _with({"MinorityInterest": [_entry(300e6, end=prior), _entry(400e6)]})
    cf["facts"]["us-gaap"][total] = cf["facts"]["us-gaap"].pop("StockholdersEquity")
    out = S.extract(cf)
    check(out["equity"] and out["capital_beside_equity"] == 0.0 and out["capital_beside_equity_prior"] == 0.0
          and "beside_equity" not in out["ic_components_dated"][prior],
          "UNH files total equity: the interest is in it already", str(out["capital_beside_equity"]))


def test_the_interest_beside_equity_is_the_one_the_bridge_deducts():
    def bank_book(rows):
        out = S.extract(_with(rows))
        f = _facts(equity=out["equity"], minority_interest=out["minority_interest"],
                   preferred_stock=out["preferred_stock"], capital_beside_equity=out["capital_beside_equity"])
        return out["equity"] - max(0.0, claims_before_common(f) - f.capital_beside_equity) - out["equity"], out

    k = "2025-12-31"
    for note, rows in (("filed in the last 10-K only", {"MinorityInterest": [_entry(40e9, end=k)]}),
                       ("filed under the other tag", {"MinorityInterestInConsolidatedSubsidiaries": [_entry(40e9)]})):
        taken, out = bank_book(rows)
        check(out["minority_interest"] == 40e9 == out["capital_beside_equity"] and taken == 0,
              note + ": beside the common book, not inside it", f"{taken} {out['capital_beside_equity']}")
    eq = S.extract(copy.deepcopy(CF))["equity"]
    taken, out = bank_book({"MinorityInterest": [_entry(40e9, end=k)], S.TOTAL_EQUITY: [_entry(eq)]})
    check(out["capital_beside_equity"] == 0 and taken == -40e9, "and when that interest is in the last 10-K only",
          f"{taken} {out['capital_beside_equity']}")
    taken, out = bank_book({"MinorityInterest": [_entry(40e9)], S.TOTAL_EQUITY: [_entry(eq)]})
    check(out["capital_beside_equity"] == 0 and taken == -40e9,
          "a StockholdersEquity equal to total equity holds the interest: out of the common book, not into capital again",
          f"{taken} {out['capital_beside_equity']}")


def test_a_year_series_on_total_equity_adds_no_interest():
    avgo = S.extract(json.load(open(os.path.join(config.FIXTURE_DIR, "AVGO", "sec_companyfacts.json"))))
    orcl = S.extract(copy.deepcopy(ORCL), fy_years=40)
    held = [d for x in (avgo, orcl) for d, c in x["ic_components_dated"].items() if c.get("beside_equity")]
    check(not held, "AVGO's and ORCL's yearly equity is the total one, whatever else a year files", str(held))


def test_a_balance_is_read_not_invented():
    line = {"2022-12-31": 500.0, "2023-12-31": 0, "2024-12-31": 300.0}
    check(S._on_or_nearest(line, "2023-12-31") == 0, "a filed zero is zero")
    celh = {"2025-06-30": 824.0, "2025-12-31": 1760.0}
    check(S._on_or_nearest(celh, "2025-09-30") == 1760.0, "between two, as near to both: the later")
    check(S._on_or_nearest(celh, "2025-08-15") == 824.0, "nearer the first")
    check(S._on_or_nearest(celh, "2026-06-30") == 0.0 and S._on_or_nearest(celh, "2024-12-31") == 0.0,
          "never carried past the last reading or before the first")


def test_temporary_equity_enters_capital_only_as_preferred():
    div = [_entry(14.3e6, start="2010-07-01", end="2011-06-30")]
    out = S.extract(_with({S.MEZZANINE_BOOK[0]: [_entry(900e6)], "PreferredStockDividendsIncomeStatementImpact": div}))
    check(out["preferred_stock"] is None and out["capital_beside_equity"] == 0.0,
          "a dividend of 2011 says nothing of today's line, in the bridge or in capital", str(out["capital_beside_equity"]))


def test_the_prior_year_capital_moves_the_trend():
    kw = dict(preferred_stock=10e9, capital_beside_equity=10e9, equity_prior=38e9, cash_prior=5e9, total_debt_prior=10e9,
              operating_income_annuals=[10e9, 9.5e9], operating_income_annuals_dated=[["2025-12-31", 10e9], ["2024-12-31", 9.5e9]])

    def delta(**more):
        ff = _facts(**kw, **more)
        return E._roic_delta(ff, E._capital(ff, 0.045, [], E._company_type(ff)))
    without, with_it = delta(), delta(capital_beside_equity_prior=10e9)
    check(without is not None and with_it > without + 0.02, "issued before last year: no fall in return this year",
          f"{without} {with_it}")
    from pipeline import validate
    flags = []
    for beside in (None, 40e9):
        g = _facts(total_debt=1e9, equity=8e9, cash=7e9, capital_beside_equity=beside)
        validate._sanity_bands(g, 0.045)
        flags.append(any("ROIC" in x and "out of band" in x for x in g.flags))
    check(flags == [True, False], "the range check reads the same capital", str(flags))


def test_return_on_capital_counts_the_preferred_that_paid_for_it():
    base, more = _value(preferred_stock=10e9), _value(preferred_stock=10e9, capital_beside_equity=10e9)
    kb, km = base.key_metrics, more.key_metrics
    check(abs(km["roic_pct"] / kb["roic_pct"] - 45 / 55) < 0.01, "45B of capital becomes 55B", f"{kb['roic_pct']} {km['roic_pct']}")
    check(more.dcf["inputs"]["sales_to_capital"] < base.dcf["inputs"]["sales_to_capital"]
          and more.fv_dcf < base.fv_dcf, "growth costs more capital", f"{base.fv_dcf} {more.fv_dcf}")
    from domain import trend
    oi, legs = [["2025-12-31", 10.0]], {"equity": 20.0, "cash": 30.0, "debt": 5.0}
    check(trend.asset_light_years(oi, {"2025-12-31": legs}) == {"2025-12-31": True}
          and not trend.asset_light_years(oi, {"2025-12-31": dict(legs, beside_equity=40.0)}),
          "CELH FY2023: cash the preferred brought in is not a business that needs no capital")
    check(abs(trend.roic_series(oi, {"2025-12-31": dict(legs, beside_equity=40.0)}, 0.0)["2025-12-31"]["roic"]
              - 10 / 35 * 100) < 1e-9, "the yearly return is on all of it")


def test_every_reader_of_the_bridge_sees_the_claims():
    f = _facts(preferred_stock=10e9, minority_interest=2e9, shares_current=960e6)
    cap = E._capital(f, 0.045, [], E._company_type(f))
    plain = _facts()
    check(E._enterprise_value(f, cap) - E._enterprise_value(plain, cap) == 12e9, "EV (FCF yield, reverse DCF)")
    implied = [_value(**k).reverse_dcf.get("implied_cagr_pct") for k in ({}, {"preferred_stock": 10e9})]
    check(None not in implied and implied[1] > implied[0], "a bigger claim to earn: the price implies more growth",
          str(implied))
    from pipeline import dataquality, peers
    import datetime as dt
    kw = dict(currency="USD", revenue_annuals_dated=[["2025-12-31", 46e9], ["2024-12-31", 43e9]])
    t0, n0, _ = peers._target(_facts(**kw, provenance={"price": "yahoo close 2026-12-23 (T-1)"}), dt.date(2026, 12, 24))
    t1, n1, _ = peers._target(_facts(**kw, preferred_stock=10e9, minority_interest=2e9, shares_current=960e6,
                                     provenance={"price": "yahoo close 2026-12-23 (T-1)"}), dt.date(2026, 12, 24))
    check(n1 - n0 == 12e9, "the peer method's net debt")
    check(t0 and t1 and t1["market_cap"] == 96e9 and t1["ev"] - t0["ev"] == 12e9 - 4e9, "the target's own EV", f"{t0} {t1}")
    for n in ("preferred_stock", "shares_current", "capital_beside_equity", "capital_beside_equity_prior"):
        check(n in dataquality.FALLBACK_CLEARS, f"{n} never outlives the SEC year it came from")


def test_the_young_company_model_uses_both():
    young = dict(operating_income=-2e9, net_income=-2e9, eps_gaap=-2.0, income_before_tax=-2e9, tax_expense=0.0,
                 cash=30e9, total_debt=1e9, cfo=-1e9, operating_income_annuals=[-2e9, -2e9, -2e9],
                 operating_income_annuals_dated=[["2025-12-31", -2e9], ["2024-12-31", -2e9]])
    base, pref, fewer = _value(**young), _value(**young, preferred_stock=10e9), _value(**young, shares_current=800e6)
    check(base.anchor_method.startswith("Young-Company"), "fixture: the young model", base.anchor_method)
    d = lambda v: v.young_dcf["distress_per_share"]        # noqa: E731
    check(abs(d(base) - 29.0) < 0.01 and abs(d(pref) - 19.0) < 0.01 and abs(d(fewer) - 36.25) < 0.01,
          "liquidation value: cash - debt - preferred, over today's shares", f"{d(base)} {d(pref)} {d(fewer)}")
    check(pref.anchor_value < base.anchor_value < fewer.anchor_value, "and the value follows",
          f"{pref.anchor_value} {base.anchor_value} {fewer.anchor_value}")


def test_a_bank_is_valued_on_the_common_book():
    bank = dict(damodaran_industry="Bank (Money Center)", industry="Banks - Diversified", equity=100e9, equity_prior=95e9)
    base, pref = _value(**bank), _value(**bank, preferred_stock=20e9)
    check(base.anchor_method == "Excess Return Model", "fixture: the bank model", base.anchor_method)
    check(abs(pref.anchor_value / base.anchor_value - 0.8) < 0.01, "20 of 100 of book is the preferred holders'",
          f"{base.anchor_value} {pref.anchor_value}")
    nci = _value(**bank, minority_interest=20e9)
    check(nci.anchor_value == base.anchor_value, "noncontrolling interest was never in stockholders' equity")


def test_a_value_under_a_tenth_of_the_price_is_not_rated():
    low = _value(price=2000.0, market_cap=2000e9)
    fv = low.anchor_value
    check(fv and fv < 200 and low.recommendation == E.NOT_RATED, "under 10%: NOT RATED, the value still shown",
          f"{fv} {low.recommendation}")
    check(any(f.startswith("NOT RATED: fair value $") for f in low.flags), "with the reason", str(low.flags))
    above = _value(price=round(fv / 0.12, 2), market_cap=fv / 0.12 * 1e9)
    check(above.recommendation == "SELL / AVOID", "12% of the price is still a rating",
          f"{above.anchor_value} {above.recommendation}")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_equity_bridge PASSED")
