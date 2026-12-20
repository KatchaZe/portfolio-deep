"""Round 2, review C10 = U5: "SEC data has no ... investment line" only when SEC data was
read for this field and had no such line.

Before, any facts without the field got the note and one more flag on the card: every
stored card until its next refresh (AMCX, LYV, NVDA, MU fixtures) and any facts not from
SEC (a skill spec, an FMP fallback), although nothing had looked."""
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from domain import facts as facts_mod             # noqa: E402
from domain.engine import deep_v82 as E           # noqa: E402
from domain.facts import FinancialFacts           # noqa: E402
from sources import sec_edgar                     # noqa: E402
from tests._harness import check, cut_network     # noqa: E402
from tests.test_young_dcf import PREPROFIT        # noqa: E402

cut_network()
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
F = set(FinancialFacts.__dataclass_fields__)
FIELD = "nonop_investments_to_assets"
NEW_TEXT = "SEC data has no investment line the app reads"


def _nonop_flags(v):
    return [n for n in (v.flags or []) if isinstance(n, str) and "non-operating investments" in n]


def _stored(path):
    with open(os.path.join(HERE, path), encoding="utf-8") as fh:
        d = json.load(fh)
    kw = {k: v for k, v in d.items() if k in F}
    kw["flags"] = []
    return FinancialFacts(**kw)


def _evaluate(f):
    with contextlib.redirect_stdout(io.StringIO()):
        return E.DeepV82Engine().evaluate(f, rf=0.045)


def _sec_facts(t):
    from pipeline import normalize, validate

    def load(n):
        p = os.path.join(config.FIXTURE_DIR, t, n + ".json")
        return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None
    with contextlib.redirect_stdout(io.StringIO()):
        ff = normalize.build(t, load("sec_companyfacts"), None, load("yahoo_quotesummary"))
        validate.validate(ff)
    return ff


def test_marker_literals_agree():
    check(getattr(facts_mod, "NONOP_NONE_FILED", None) is not None
          and facts_mod.NONOP_NONE_FILED == getattr(sec_edgar, "NONOP_NONE_FILED", None),
          "domain.facts and sources.sec_edgar write the same none-filed provenance")


def test_stored_facts_without_the_field_get_no_note():
    for p in ("round_k3/AMCX.json", "round_k5/LYV.json", "cyclical/NVDA.json", "cyclical/MU.json"):
        f = _stored(p)
        check(getattr(f, FIELD) is None, f"{p}: the stored facts have no cross-holdings field")
        got = _nonop_flags(_evaluate(f))
        check(got == [], f"{p}: not refreshed since the field existed -> no note, no extra flag", str(got))


def test_non_sec_facts_get_no_note():
    got = _nonop_flags(_evaluate(FinancialFacts("YOUNGCO", **PREPROFIT)))
    check(got == [], "facts not from SEC: no note", str(got))


def test_sec_read_with_no_line_says_so():
    ff = _sec_facts("AVGO")
    check(getattr(ff, FIELD) is None, "AVGO files none of the investment lines")
    check(ff.provenance.get(FIELD) == getattr(facts_mod, "NONOP_NONE_FILED", "<missing>"),
          "the SEC read records that it looked and found none", str(ff.provenance.get(FIELD)))
    got = _nonop_flags(_evaluate(ff))
    check(any(NEW_TEXT in n for n in got), "the card says the app read SEC data and found no line",
          str(got))


def test_sec_read_with_a_line_names_its_source():
    ff = _sec_facts("MSFT")
    check(ff.provenance.get(FIELD) == "sec (LongTermInvestments at 2026-03-31)",
          "provenance names the line and the balance-sheet date", str(ff.provenance.get(FIELD)))
    got = _nonop_flags(_evaluate(ff))
    check(any("$33.68B" in n for n in got) and not any(NEW_TEXT in n for n in got),
          "the amount added, and no 'no line' note", str(got))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX2 E C10 NONOP FLAG OK")
