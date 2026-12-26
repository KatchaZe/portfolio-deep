"""tools/moat_durability.py measures what the locked rule says, on companies whose answer
is known by hand, and config.MOAT_EXCESS_CAP holds the medians it measured."""
import contextlib
import io
import json
import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                         # noqa: E402
from domain.engine import deep_v82 as E               # noqa: E402
from tests._harness import check, run_suite           # noqa: E402
from tests.test_equity_bridge import _facts           # noqa: E402
from tools import moat_durability as M                # noqa: E402


def _company(cik, roic, new_return, first=2009, last=2025, growth=0.10, stop=None):
    """Capital 1,000 growing 10% a year, earning `roic` after tax; every dollar added after
    2020 earns `new_return`."""
    oi, ic, cap, nopat = [], {}, 1000.0, 1000.0 * roic
    for i, y in enumerate(range(first, (stop or last) + 1)):
        if i:
            add = cap * growth
            nopat += add * (roic if y <= 2020 else new_return)
            cap += add
        d = f"{y}-12-31"
        oi.append([d, nopat / (1 - M.TAX)])
        ic[d] = {"equity": cap, "cash": 0.0, "debt": 0.0}
    return {"cik": cik, "name": str(cik), "oi": oi, "ic": ic, "last": oi[-1][0]}


def test_the_market_cost_of_capital_is_damodarans():
    check(abs(M.market_wacc(2013) - (.85 * .08 + .15 * (.0304 + E.DEFAULT_KD_SPREAD) * (1 - M.TAX))) < 1e-9,
          "2013: 85% x (3.04% + 4.96%) + 15% x after-tax debt", str(M.market_wacc(2013)))
    now = M.market_wacc(2025)
    check(abs(M.wacc_in(2013, now + .02) - M.market_wacc(2013) - .02) < 1e-9,
          "an industry two points above the market today was two points above it then")
    check(M.wacc_in(2015) == M.market_wacc(2015), "no industry known: the market's")


def test_return_on_new_capital_in_years_8_to_10():
    row = _company(1, roic=.30, new_return=.12, last=2023)
    obs = M.observations(row, last_fy=2023)
    check([(o["class"], o["year"]) for o in obs] == [("wide", 2013)], "one class with ten later years", str(obs))
    hurdle = sum(M.wacc_in(y) for y in (2021, 2022, 2023)) / 3
    check(abs(obs[0]["excess"] - (.12 - hurdle)) < 1e-3, "12% on the capital added 2020-2023, less WACC of 2021-23",
          f"{obs[0]['excess']:.4f} vs {.12 - hurdle:.4f}")
    late = M.observations(_company(1, .30, .12, last=2025))
    check([o["year"] for o in late] == [2013, 2014, 2015], "classes of 2013-2015 by fiscal 2025", str(late))


def test_what_has_no_reading_is_counted_not_dropped():
    gone = M.observations(_company(2, .30, .12, stop=2018), last_fy=2023)
    check([o.get("why") for o in gone] == [M.GONE], "bought or failed in year five", str(gone))
    quiet = dict(_company(2, .30, .12, stop=2018), last="2025-12-31")
    check([o["why"] for o in M.observations(quiet, last_fy=2023)] == [M.UNTAGGED],
          "still filing, only the operating income tag is gone: not a failure")
    flat = M.observations(_company(3, .30, .12, last=2023, growth=0.001), last_fy=2023)
    check([o.get("why") for o in flat] == [M.FREE], "profit up without new capital", str(flat))
    shrunk = _company(3, .30, .12, last=2023, growth=0.001)
    shrunk["oi"] = [[d, v if d < "2023" else v * .8] for d, v in shrunk["oi"]]
    check([o.get("why") for o in M.observations(shrunk, last_fy=2023)] == [M.IDLE], "neither grew")
    loss = _company(4, .30, .12, last=2023)
    loss["oi"] = [[d, v if d < "2018" else -50.0] for d, v in loss["oi"]]
    check([o.get("why") for o in M.observations(loss, last_fy=2023)] == [M.LOSS], "a loss by year seven")
    loss["oi"][-1][1] = 50.0
    check([o.get("why") for o in M.observations(loss, last_fy=2023)] == [M.TURNED], "a recovery is not a return on new capital")


def test_why_there_is_no_reading():
    def why(change, **kw):
        row = _company(8, .30, .12, last=2023)
        change(row)
        o = M.observations(dict(row, **kw), last_fy=2023)[-1]
        return o.get("why") or round(o["excess"], 3)

    def negative(row, year, end=-10.0):
        row["ic"][f"{year}-12-31"].update(equity=end)

    def lossy(row):
        negative(row, 2020)
        negative(row, 2023)
        row["oi"][-1][1] = -50.0
    check(why(lossy) == M.IDLE, "profit lost and no capital added")
    got = why(lambda r: r["oi"][-1].__setitem__(1, -50.0))
    check(isinstance(got, float) and got < -.3, "profit that ends in a loss is read, as the bad return it is", str(got))
    ends = [why(lambda r, v=v: r["oi"][-1].__setitem__(1, v)) for v in (1.0, -1.0)]
    check(all(isinstance(e, float) for e in ends) and 0 < ends[0] - ends[1] < .02, "no jump as profit crosses zero", str(ends))
    check(M._spent(-1000.0, -999.0) is None and M._spent(-1000.0, -900.0) == 100.0, "5% of capital, below zero too")
    got = why(lambda r: negative(r, 2020))
    check(isinstance(got, float), "capital from -10 up: the return on what was added is a number", str(got))
    drop = lambda r: r["oi"].pop()                                       # noqa: E731
    check(why(drop, last="2023-06-30") == M.GONE, "bought in the middle of year ten")
    check(why(drop, last="2023-12-31") == M.UNTAGGED and why(drop, last="2024-03-31") == M.UNTAGGED,
          "still filing at its end")


def test_an_rnd_tag_that_stops_half_way_is_not_capital_handed_back():
    row = _company(9, .30, .12, last=2023)
    plain = M.observations(row, last_fy=2023)[0]["excess"]
    row["rnd"] = [[d, 60.0] for d, _ in row["oi"] if d < "2022"]
    check(abs(M.observations(row, last_fy=2023)[0]["excess"] - plain) < 1e-9, "no R&D in 2022-23: none in any year")
    row["rnd"] = [[d, 60.0 * 1.2 ** i] for i, (d, _) in enumerate(row["oi"]) if d > "2020"]
    check(abs(M.observations(row, last_fy=2023)[0]["excess"] - plain) < 1e-9, "nor one that starts in year seven")


def test_redeemable_preferred_is_capital_here_too():
    row = _company(10, .30, .12, last=2023)
    for i, y in enumerate((2020, 2021, 2022, 2023)):
        row["ic"][f"{y}-12-31"]["beside_equity"] = 500.0 * i
    more = M.observations(row, last_fy=2023)[0]
    less = M.observations(_company(10, .30, .12, last=2023), last_fy=2023)[0]
    check(abs(more["spent"] - less["spent"] - 1500.0) < 1e-6 and more["excess"] < less["excess"], "1,500 more raised")


def test_a_52_53_week_year_is_one_year():
    row = _company(5, .30, .12, last=2023)
    ends = {"2009": "2010-01-03", "2010": "2011-01-02", "2011": "2012-01-01", "2015": "2016-01-03",
            "2016": "2017-01-01", "2020": "2021-01-03", "2021": "2022-01-02", "2022": "2023-01-01"}
    move = lambda d: ends.get(d[:4], d)                                    # noqa: E731
    jnj = dict(row, oi=[[move(d), v] for d, v in row["oi"]], ic={move(d): c for d, c in row["ic"].items()})
    a, b = M.observations(row, last_fy=2023), M.observations(jnj, last_fy=2023)
    check(len(b) == 1 and a[0]["excess"] == b[0]["excess"], "JNJ's calendar reads like a December one", f"{a} {b}")
    check(M.fiscal_year("2026-01-25") == 2026 and M.fiscal_year("2023-01-01") == 2022, "NVDA's January year end stays")


def test_research_is_capital_as_in_the_terminal_roic():
    row = _company(6, .30, .30, last=2023)
    row["rnd"] = [[d, 60.0 * 1.10 ** i] for i, (d, _) in enumerate(row["oi"])]
    plain = M.observations(dict(row, rnd=[]), last_fy=2023)[0]["excess"]
    full = M.observations(row, last_fy=2023)[0]["excess"]
    check(full < plain, "a dollar of R&D is a dollar of capital: a lower return on it", f"{plain:.3f} {full:.3f}")


def test_the_side_readings():
    obs = M.observations(_company(7, .30, .12, last=2023), last_fy=2023)
    s = M.summarize(obs, draws=20)["wide"]
    check(abs(s["class_as_one_company"] - s["median"]) < 1e-3 and s["capital_grew_15pct"] == s["median"],
          "one company: every reading is its own", str(s))
    check(s["capital_a_year_earlier"] > s["median"], "capital a year earlier was smaller: the return reads higher")
    mix = [{"cik": i, "class": "wide", "year": 2013, "excess": e, "hurdle": .08, "gain": (e + .08) * g * 100,
            "spent": g * 100, "growth": g} for i, (e, g) in enumerate(((.02, .30), (.03, .40), (.90, .06)))]
    s = M.summarize(mix, draws=20)["wide"]
    check(s["median"] == .03 and s["capital_grew_15pct"] == .025, "the 98% return on almost no capital is set apart",
          str(s))


def test_the_cap_is_the_median_and_the_bounds_count_what_has_no_reading():
    obs = [{"cik": i, "class": "wide", "year": 2013, "excess": e} for i, e in enumerate((.01, .03, .08))]
    s = M.summarize(obs, draws=50)["wide"]
    check(s["median"] == .03 and s["cap"] == .03 and s["companies"] == 3, "median of three", str(s))
    obs += [{"cik": 10 + i, "class": "wide", "year": 2013, "why": w} for i, w in enumerate((M.GONE, M.LOSS))]
    turned = M.summarize(obs[:3] + [{"cik": 9, "class": "wide", "year": 2013, "why": M.TURNED}] * 4, draws=10)["wide"]
    check(turned["low_bound"] < -1e6 and turned["high_bound"] > 1e6, "a recovery could be either: in both bounds")
    s = M.summarize(obs, draws=50)["wide"]
    check(s["median"] == .03 and s["low_bound"] == .01 and s["high_bound"] == .03, "two failures below: 1%", str(s))
    s = M.summarize(obs[:3] + [{"cik": 20 + i, "class": "wide", "year": 2013, "why": M.FREE} for i in range(2)], draws=50)
    check(s["wide"]["high_bound"] == .08 and s["wide"]["cap"] == .03, "two that needed no capital above: 8%")
    s = M.summarize(obs[:3] + [{"cik": 30 + i, "class": "wide", "year": 2013, "why": M.UNTAGGED} for i in range(10)], draws=50)
    check(s["wide"]["low_bound"] < -1e6 and s["wide"]["high_bound"] > 1e6, "ten that cannot be read: the range is open")
    neg = M.summarize([{"cik": 1, "class": "narrow", "year": 2013, "excess": -.02}], draws=10)
    check(neg["narrow"]["cap"] == 0.0 and neg["wide"]["cap"] is None, "floor 0; no reading, no number")


def test_build_reads_companyfacts_zip():
    msft = os.path.join(config.FIXTURE_DIR, "MSFT", "sec_companyfacts.json")
    nvo = os.path.join(config.FIXTURE_DIR, "NVO", "sec_companyfacts.json")
    with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as said:
        z, rows = os.path.join(tmp, "f.zip"), os.path.join(tmp, "rows.jsonl")
        with zipfile.ZipFile(z, "w") as f:
            f.write(msft, "CIK0000789019.json")
            f.write(nvo, "CIK0000353278.json")
            f.writestr("CIK0000000001.json", "{broken")
        M.build(z, rows)
        got = [json.loads(line) for line in open(rows, encoding="utf-8")]
        M.run(rows, by_industry={})
    check([r["cik"] for r in got] == [789019], "MSFT kept, the foreign filer left out", str([r["cik"] for r in got]))
    check(len(got[0]["ic"]) > 12, "all fiscal years, not the app's twelve", str(len(got[0]["ic"])))
    text = said.getvalue()
    check("1 US operating companies kept of 3; 1 files failed" in text and "CIK0000000001.json" in text,
          "the broken file is named", text[:200])
    check("config.MOAT_EXCESS_CAP =" in text, "ends with the line for config")


def test_the_engine_holds_a_moat_to_what_was_measured():
    check(config.MOAT_EXCESS_CAP == {"wide": .018, "narrow": 0.0}, "the medians of the 2026-12-26 run")
    args = dict(sector_cap=.25, own_median=.40)
    now = {m: E.terminal_roic(.40, .08, moat=m, **args) for m in ("wide", "narrow", "none")}
    check(all(abs(now[m] - w) < 1e-12 for m, w in (("wide", .098), ("narrow", .08), ("none", .08))),
          "8% cost of capital: 9.8% forever for wide, 8% for narrow and none", str(now))
    saved = dict(config.MOAT_EXCESS_CAP)
    config.MOAT_EXCESS_CAP.update(wide=None, narrow=None)
    off = {m: E.terminal_roic(.40, .08, moat=m, **args) for m in ("wide", "narrow", "none")}
    check(off == {"wide": .28, "narrow": .25, "none": .08}, "off: the industry rule as before", str(off))
    base = E.DeepV82Engine().evaluate(_facts(), rf=.045)
    try:
        config.MOAT_EXCESS_CAP.update(wide=.05, narrow=.02)
        on = {m: E.terminal_roic(.40, .08, moat=m, **args) for m in ("wide", "narrow", "none")}
        check(on["wide"] == .13 and on["narrow"] == .10 and on["none"] == .08, "on: WACC + the class's cap", str(on))
        check(E.terminal_roic(.09, .08, moat="wide", **args) == .09, "a firm below the cap keeps its own return")
        v = E.DeepV82Engine().evaluate(_facts(), rf=.045)
    finally:
        config.MOAT_EXCESS_CAP.update(saved)
    check(v.fv_dcf < base.fv_dcf and any("held to WACC + 2.0%" in f for f in v.flags),
          "the DCF uses it and the card says so", f"{base.fv_dcf} -> {v.fv_dcf} {v.flags}")


if __name__ == "__main__":
    run_suite(globals(), "ALL test_moat_durability PASSED")
