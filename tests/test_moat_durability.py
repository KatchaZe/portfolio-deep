"""tools/moat_durability.py measures what the locked rule says, on companies whose answer
is known by hand, and config.MOAT_EXCESS_CAP does nothing until a number is set."""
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
    return {"cik": cik, "name": str(cik), "oi": oi, "ic": ic}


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
    flat = M.observations(_company(3, .30, .12, last=2023, growth=0.001), last_fy=2023)
    check([o.get("why") for o in flat] == ["capital did not grow"], "no new capital, no return on it", str(flat))
    loss = _company(4, .30, .12, last=2023)
    loss["oi"] = [[d, v if d < "2018" else -50.0] for d, v in loss["oi"]]
    check([o.get("why") for o in M.observations(loss, last_fy=2023)] == [M.LOSS], "a loss by year seven")


def test_the_cap_is_the_median_and_the_strict_median_counts_failures():
    obs = [{"cik": i, "class": "wide", "year": 2013, "excess": e} for i, e in enumerate((.01, .03, .08))]
    s = M.summarize(obs, draws=50)["wide"]
    check(s["median"] == .03 and s["cap"] == .03 and s["companies"] == 3, "median of three", str(s))
    obs += [{"cik": 10 + i, "class": "wide", "year": 2013, "why": w} for i, w in enumerate((M.GONE, M.LOSS))]
    s = M.summarize(obs, draws=50)["wide"]
    check(s["median"] == .03 and s["strict_median"] == .01, "two failures below: 1%", str(s))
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


def test_the_engine_cap_is_off_until_measured():
    check(config.MOAT_EXCESS_CAP == {"wide": None, "narrow": None}, "no number typed in by hand")
    args = dict(sector_cap=.25, own_median=.40)
    off = {m: E.terminal_roic(.40, .08, moat=m, **args) for m in ("wide", "narrow", "none")}
    check(off == {"wide": .28, "narrow": .25, "none": .08}, "off: the industry rule as before", str(off))
    saved = dict(config.MOAT_EXCESS_CAP)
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
