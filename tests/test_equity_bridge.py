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


def _shares(diluted, basic, cover, cover_day="2026-04-23", **more):
    q = QUARTER["start"]
    return S.extract(_with({S.SHARES_DILUTED: [_entry(diluted, start=q)],
                            S.SHARES_BASIC: [_entry(basic, start=q)],
                            "dei:EntityCommonStockSharesOutstanding": [_entry(cover, end=cover_day)],
                            **{k: [_entry(v, start=q)] for k, v in more.items()}}))


def test_the_quarter_average_beats_the_year_to_date_average():
    ytd = _entry(222.197e6, start="2025-07-01")
    out = S.extract(_with({S.SHARES_DILUTED: [ytd, _entry(217.212e6, start=QUARTER["start"])],
                           "dei:EntityCommonStockSharesOutstanding": [_entry(208.9e6, end="2026-04-23")]}))
    check(out["shares_diluted"] == 217.212e6, "HCA: 217.2M, not the nine-month 222.2M", str(out["shares_diluted"]))


def test_current_count_is_the_cover_plus_dilution():
    out = _shares(217.212e6, 214.592e6, 208.9e6)
    check(abs(out["shares_current"] - (208.9e6 + 2.62e6)) < 1, "HCA: 208.9M on the cover + 2.62M dilution",
          str(out["shares_current"]))


def test_convertible_preferred_is_one_claim_not_two():
    q = QUARTER["start"]
    rows = {S.SHARES_DILUTED: [_entry(100e6, start=q)], S.SHARES_BASIC: [_entry(90e6, start=q)],
            S.SHARES_FROM_PREFERRED: [_entry(6e6, start=q)],
            "dei:EntityCommonStockSharesOutstanding": [_entry(91e6, end="2026-04-23")]}
    pref = {"PreferredStockValue": [_entry(500e6)]}
    out = S.extract(_with({**rows, **pref}))
    check(abs(out["shares_current"] - (91e6 + 4e6)) < 1, "deducted: its 6M shares are not added",
          str(out["shares_current"]))
    out = S.extract(_with({**rows, **pref, "dei:EntityCommonStockSharesOutstanding": [_entry(91e6, end="2025-01-01")]}))
    check(abs(out["shares_current"] - 94e6) < 1, "no usable cover: out of the average too", str(out["shares_current"]))
    out = S.extract(_with(rows))
    check(abs(out["shares_current"] - (91e6 + 10e6)) < 1, "no balance deducted: the shares stay in the count",
          str(out["shares_current"]))


def test_a_cover_count_far_from_the_average_is_held_at_five_percent():
    out = _shares(3539e6, 3326e6, 3952.8e6)
    check(abs(out["shares_current"] - (3326e6 * 1.05 + 213e6)) < 1,
          "TSLA: the cover holds restricted award shares, so it moves the count 5%, not 19%",
          str(out["shares_current"]))
    check(any("cover-page shares 3,952.8M" in f and "+18.8%" in f for f in out["xbrl_flags"]),
          "and the card says so", str([f for f in out["xbrl_flags"] if "cover" in f]))
    near, far = (_shares(700e6, 630e6, 630e6 * g)["shares_current"] for g in (1.0499, 1.0501))
    check(abs(near / far - 1) < 0.001, "RKLB: no jump as an issue crosses 5%", f"{near} {far}")
    low = _shares(100e6, 99e6, 80e6)["shares_current"]
    check(abs(low - (99e6 * .95 + 1e6)) < 1, "a large buyback moves it 5% too", str(low))
    check(_shares(100e6, 99e6, 100e6, cover_day="2026-12-01")["shares_current"] is None,
          "a cover more than 120 days after the balance sheet is another period's")


def test_real_filings_msft_and_orcl():
    m = S.extract(copy.deepcopy(CF))
    check(m["shares_current"] == 7428434704 + (7445e6 - 7426e6), "MSFT: cover 7,428.4M + 19M", str(m["shares_current"]))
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
    out = S.extract(_with({book: [_entry(900e6)], **div}))
    check(out["preferred_stock"] == 900e6, "with a preferred dividend it is")


def test_an_old_balance_is_never_used_and_the_gap_is_said():
    out = S.extract(_with({S.MEZZANINE_BOOK[0]: [_entry(824.488e6, end="2025-06-30")],
                           "PreferredStockDividendsIncomeStatementImpact":
                               [_entry(14.3e6, start=QUARTER["start"])]}))
    check(out["preferred_stock"] is None, "CELH before the class read: the 2025-06-30 balance is not today's")
    check(any(f.startswith("DATA[warn] preferred stock") for f in out["xbrl_flags"]),
          "a booked preferred dividend with no balance is a warning", str(out["xbrl_flags"]))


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
    out = sec_gap.class_sums(_instance(ROWS), S.PREFERRED_TAGS, DAY, "a", "10-Q", "2026-11-05")["us-gaap"]
    got = {k: v["units"]["USD"][0]["val"] for k, v in out.items()}
    check(got == {S.MEZZANINE_BOOK[0]: 1760e6, S.MEZZANINE_LIQUIDATION[0]: 1135e6},
          "CELH: 852.4 + 907.6 and 550 + 585, this date only, one axis only", str(got))
    total = ROWS[:2] + [(S.MEZZANINE_BOOK[0], 1760e6, DAY,
                         [("us-gaap:StatementClassOfStockAxis", "us-gaap:PreferredStockMember")])]
    out = sec_gap.class_sums(_instance(total), S.PREFERRED_TAGS, DAY, "a", "10-Q", "2026-11-05")["us-gaap"]
    check(out[S.MEZZANINE_BOOK[0]]["units"]["USD"][0]["val"] == 1760e6, "a filer's own subtotal is not added again")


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
