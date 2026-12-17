"""E3 (review B4): company traits widen the uncertainty rating, one notch each.

User decision 2026-12-17: expected growth > 30%/yr, terminal value > 80% of value and a
country risk premium > 3% each move the rating one notch wider. The young-firm floor
(Very High) and the no-consensus notch stay. A wider rating asks for a deeper margin of
safety before BUY."""
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from domain.engine import deep_v82 as E           # noqa: E402
from domain.engine import uncertainty as U        # noqa: E402
from tests._harness import check                  # noqa: E402

MEDIUM = {"story_mc": {"p10": 80.0, "p50": 100.0, "p90": 130.0}}   # width 0.50
LOW = {"story_mc": {"p10": 90.0, "p50": 100.0, "p90": 110.0}}      # width 0.20


def _traits(*a, **k):
    fn = getattr(U, "traits", None)
    return fn(*a, **k) if fn else None


def _assess(scen, reasons, floor=None):
    try:
        return U.assess(scen, None, floor=floor, trait_reasons=reasons)
    except TypeError as e:
        check(False, "assess() takes the trait reasons", str(e))
        return {}


def test_trait_thresholds_are_strict():
    check(_traits(0.30, 80.0, 0.03) == [], "growth 30%, terminal 80%, CRP 3%: no trait",
          str(_traits(0.30, 80.0, 0.03)))
    check(_traits(None, None, None) == [], "unknown inputs are not traits")
    got = _traits(0.31, 80.5, 0.031) or []
    check(len(got) == 3, "growth 31%, terminal 80.5%, CRP 3.1%: three traits", str(got))


def test_one_notch_per_trait():
    want = {0: "Medium", 1: "High", 2: "Very High", 3: "Extreme"}
    for k, r in want.items():
        b = _assess(MEDIUM, ["t%d" % i for i in range(k)])
        check(b.get("rating") == r, f"Medium + {k} trait(s) -> {r}", str(b.get("rating")))
    b = _assess(MEDIUM, ["a", "b"])
    check(b.get("measured_rating") == "Medium" and b.get("trait_notches") == ["a", "b"],
          "the block records the measured rating and each notch", str(b))
    check(b.get("add_min_mos") == U.BANDS["Very High"][1], "bands follow the notched rating")
    un = _assess({}, ["a"])
    check(un.get("rating") == "Unrated" and not un.get("trait_notches"),
          "no measured range: Unrated is not notched", str(un))


def test_floor_lifts_after_the_notches():
    b = _assess(LOW, ["a"], floor="Very High")
    check(b.get("rating") == "Very High" and b.get("floored_by") == "Very High",
          "young floor still lifts Low + 1 to Very High", str(b))
    b = _assess(LOW, ["a", "b", "c", "d"], floor="Very High")
    check(b.get("rating") == "Extreme", "notches are capped at Extreme", str(b))


def _msft():
    from pipeline import normalize, validate

    def load(n):
        p = os.path.join(config.FIXTURE_DIR, "MSFT", n + ".json")
        return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None
    with contextlib.redirect_stdout(io.StringIO()):
        ff = normalize.build("MSFT", load("sec_companyfacts"), None, load("yahoo_quotesummary"))
        validate.validate(ff)
    return ff


def test_country_risk_widens_a_real_fixture():
    base = E.DeepV82Engine().evaluate(_msft(), rf=0.045)
    ff = _msft()
    ff.crp = 0.04
    ff.crp_basis = "test"
    v = E.DeepV82Engine().evaluate(ff, rf=0.045)
    b0, b1 = base.uncertainty.get("rating"), v.uncertainty.get("rating")
    check(b0 in U.ORDER and b1 in U.ORDER and U.ORDER.index(b1) == U.ORDER.index(b0) + 1
          or b0 == "Extreme",
          "MSFT with CRP 4%: one notch wider than without", f"{b0} -> {b1}")
    check(any("country risk premium 4.00% > 3%" in n for n in v.flags or []),
          "the card says why the rating widened", str([n for n in v.flags if "uncertainty" in n]))
    check(not any(n.startswith(E.NO_CONSENSUS_BADGE + ": uncertainty") for n in v.flags or [])
          or any(n.startswith(E.NO_CONSENSUS_BADGE + ": uncertainty") for n in base.flags or []),
          "a trait notch is not reported as the no-consensus notch")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "E3 UNCERTAINTY TRAIT FLOORS OK")
