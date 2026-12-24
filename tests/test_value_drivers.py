"""Value-driver sources (plan step 4): pick each FCFF DCF driver's source, never a number.

Real fixtures (MSFT, ORCL): every driver lists its automatic sources with the DCF value
each gives; a stored pick moves the DCF to exactly the value its option showed; a pick
the filing cannot serve, or a cyclical's locked driver, falls back to the default with a
flag; a pick made before the newest annual report is flagged for a second look; the
store refuses a source a driver does not have."""
import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.engine.deep_v82 import DeepV82Engine                  # noqa: E402
from domain.facts import DRIVER_SOURCES, apply_overrides, override_value  # noqa: E402
from tests._harness import check, run_suite                       # noqa: E402
from tests.test_fix_e4_nonoperating_assets import _facts          # noqa: E402


def _run(t, picks=None, set_on="2099-01-01"):
    ff = _facts(t)
    if picks:
        apply_overrides(ff, {"driver_" + d: {"value": k, "set_on": set_on, "reason": ""}
                             for d, k in picks.items()})
    with contextlib.redirect_stdout(io.StringIO()):
        v = DeepV82Engine().evaluate(ff, rf=0.045)
    return v, ((v.dcf or {}).get("sources") or {}).get("drivers") or {}


def _opt(drv, d, k):
    return next((o for o in drv[d]["options"] if o["key"] == k), None)


def test_every_driver_lists_its_sources():
    v, drv = _run("MSFT")
    check({"growth", "margin", "s2c", "roic"} <= set(drv), "four drivers", str(sorted(drv)))
    check(drv["growth"]["default"] == "consensus" and _opt(drv, "growth", "history") is not None,
          "MSFT growth: consensus by default, history offered", str(drv["growth"]))
    check(all(o["fv"] is not None for d in drv.values() for o in d["options"]),
          "every option carries the DCF value it gives")
    used = _opt(drv, "growth", "consensus")
    check(abs(used["fv"] - v.dcf["per_share"]) < 1e-9, "the used option's value is the DCF's own")
    check(all("patch" not in o for d in drv.values() for o in d["options"]),
          "no internal patch reaches the card")


def test_a_pick_moves_the_dcf_to_the_value_it_showed():
    _, drv = _run("MSFT")
    want = _opt(drv, "roic", "wacc")["fv"]
    v, drv2 = _run("MSFT", {"roic": "wacc"})
    check(abs(v.dcf["per_share"] - want) < 0.01, "terminal ROIC = stable WACC gives the shown value",
          f"{v.dcf['per_share']} vs {want}")
    check(drv2["roic"]["used"] == "wacc" and drv2["roic"]["default"] == "rule", "used vs default kept apart")
    check(any("value driver roic" in fl and "your pick" in fl for fl in v.flags), "the pick is flagged")
    v, drv3 = _run("ORCL", {"growth": "history"})
    _, base = _run("ORCL")
    want_h = _opt(base, "growth", "history")["fv"]
    check(abs(v.dcf["per_share"] - want_h) < 0.01, "ORCL history growth gives the shown value",
          f"{v.dcf['per_share']} vs {want_h}")
    check(v.dcf.get("growth_basis") == "historical", "history growth is a historical basis",
          str(v.dcf.get("growth_basis")))


def test_an_unavailable_pick_keeps_the_default():
    _, base = _run("MSFT")
    has_ind = _opt(base, "margin", "industry") is not None
    v, drv = _run("MSFT", {"margin": "industry"})
    if not has_ind:
        check(drv["margin"]["used"] == "rule", "no industry margin on file: the rule stays")
        check(abs(v.dcf["per_share"] - _opt(base, "margin", "rule")["fv"]) < 0.01, "and so does the value")
        check(any("not available here" in fl for fl in v.flags), "with a flag that says so")


def test_a_pick_older_than_the_newest_10k_is_flagged():
    v, drv = _run("MSFT", {"roic": "wacc"}, set_on="2000-01-01")
    check(drv["roic"]["stale"] is True, "picked before the newest annual report: stale")
    check(any("worth a second look" in fl for fl in v.flags), "and flagged")
    _, drv = _run("MSFT", {"roic": "wacc"}, set_on="2099-01-01")
    check(drv["roic"]["stale"] is False, "a pick after it is not stale")


def test_store_validation():
    for d, keys in DRIVER_SOURCES.items():
        for k in keys:
            check(override_value("driver_" + d, k) == k, f"{d} takes {k}")
    for bad in ("12%", "", None, 5, "INDUSTRY", "industry"):
        try:
            got = override_value("driver_growth", bad)
            check(False, f"driver_growth refuses {bad!r}", str(got))
        except ValueError:
            check(True, f"driver_growth refuses {bad!r}")
    ff = _facts("MSFT")
    apply_overrides(ff, {"driver_roic": {"value": "wacc", "set_on": "2026-12-22"}})
    check(not hasattr(ff, "driver_roic") and ff.overrides["driver_roic"]["value"] == "wacc",
          "a driver pick lives on ff.overrides only")


def test_industry_sources_when_the_industry_is_on_file():
    ff = _facts("MSFT")
    ff.industry_margin, ff.industry_sales_to_capital, ff.terminal_roic_sector = 0.30, 1.20, 0.14
    with contextlib.redirect_stdout(io.StringIO()):
        v = DeepV82Engine().evaluate(ff, rf=0.045)
    drv = v.dcf["sources"]["drivers"]
    for d, want in (("margin", 0.30), ("s2c", 1.20)):
        o = _opt(drv, d, "industry")
        check(o is not None and abs(o["value"] - want) < 1e-9 and o["fv"], f"{d}: industry {want} offered with a value",
              str(drv[d]["options"]))
    o = _opt(drv, "roic", "industry")
    check(o is None or abs(o["value"] - 0.14) < 1e-9, "roic: the industry ROIC when it differs from the rule",
          str(drv["roic"]["options"]))


def test_a_cyclical_keeps_growth_and_margin_locked():
    from tests.test_cyclical_norm import _facts as cfacts
    ff = cfacts("MU")
    apply_overrides(ff, {"driver_margin": {"value": "own", "set_on": "2099-01-01"},
                         "driver_growth": {"value": "history", "set_on": "2099-01-01"}})
    with contextlib.redirect_stdout(io.StringIO()):
        v = DeepV82Engine().evaluate(ff, rf=0.045)
    drv = ((v.dcf or {}).get("sources") or {}).get("drivers") or {}
    if not drv:
        check(False, "MU has driver rows", str(v.anchor_method))
        return
    check(drv["margin"]["lock"] and drv["growth"]["lock"], "MU: growth and margin locked (D39)")
    check(drv["margin"]["used"] == "rule" and drv["growth"]["used"] == drv["growth"]["default"],
          "and a pick does not move them")
    check(drv["s2c"]["lock"] is None and drv["roic"]["lock"] is None, "s2c and terminal ROIC stay open")


def test_acquirer_story_e5():
    from domain.engine.deep_v82 import acquirer_story
    v, drv = _run("ABBV")
    check("acq" in drv and _opt(drv, "acq", "acquirer") is not None, "ABBV: the acquirer story is offered",
          str(sorted(drv)))
    o = _opt(drv, "acq", "acquirer")
    add, rate, years = acquirer_story(_facts("ABBV"))
    check(abs(o["value"] - add) < 1e-12 and abs(o["acq_rate"] - rate) < 1e-12 and years >= 3,
          "the option carries the amortization add-back and the acquisition rate", str((o, add, rate)))
    want = o["fv"]
    v2, drv2 = _run("ABBV", {"acq": "acquirer"})
    check(abs(v2.dcf["per_share"] - want) < 0.01, "picking it gives the value the option showed",
          f"{v2.dcf['per_share']} vs {want}")
    ins = v2.dcf["inputs"]
    check(abs(ins.get("acq_reinvest_rate", 0) - round(rate, 4)) < 1e-9, "acquisitions are reinvested",
          str(ins))
    back = _opt(drv2, "acq", "rule")
    check(abs(back["fv"] - v.dcf["per_share"]) < 0.01, "and the rule option shows the value without it",
          f"{back['fv']} vs {v.dcf['per_share']}")
    check(_run("MSFT")[1].get("acq") is None, "MSFT: no acquisition history on file, no story")


def test_acquirer_story_stacks_on_a_margin_pick():
    ff = _facts("ABBV")
    ff.industry_margin = 0.20
    apply_overrides(ff, {"driver_margin": {"value": "industry", "set_on": "2099-01-01"},
                         "driver_acq": {"value": "acquirer", "set_on": "2099-01-01"}})
    with contextlib.redirect_stdout(io.StringIO()):
        v = DeepV82Engine().evaluate(ff, rf=0.045)
    drv = v.dcf["sources"]["drivers"]
    add = _opt(drv, "acq", "acquirer")["value"]
    check(abs(v.dcf["inputs"]["margin_target"] - (0.20 + add)) < 1e-6,
          "industry margin plus the add-back, not the rule margin", str(v.dcf["inputs"]["margin_target"]))


if __name__ == "__main__":
    run_suite(globals(), "ALL test_value_drivers PASSED")
