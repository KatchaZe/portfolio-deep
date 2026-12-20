"""Round 4, review P5: an IFRS investment tag that also carries facts in a second currency.

Round 3's guard skipped any tag whose preferred unit (USD first) differed from total
assets' currency. NVO's InvestmentsInAssociatesAccountedForUsingEquityMethod in DKK, with
USD convenience facts beside it, was then dropped and the provenance said "no investment
line filed", which was untrue. Now the tag is read in the assets' own currency and skipped
only when it has no facts in it; the provenance literal says "no investment line the app
reads" (the stored round-2/3 literal still raises the card's note)."""
import contextlib
import copy
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from sources import sec_edgar                     # noqa: E402
from domain import facts as facts_mod             # noqa: E402
from domain.facts import FinancialFacts           # noqa: E402
from domain.engine import deep_v82 as E           # noqa: E402
from tests._harness import check, cut_network     # noqa: E402

cut_network()
FIELD = "nonop_investments_to_assets"
TAG = "InvestmentsInAssociatesAccountedForUsingEquityMethod"


def _nvo():
    with open(os.path.join(config.FIXTURE_DIR, "NVO", "sec_companyfacts.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _extract(cf):
    with contextlib.redirect_stdout(io.StringIO()):
        d = sec_edgar.extract(cf)
    return (d.get(FIELD) or 0) * d["total_assets"], d.get(FIELD), d.get("nonop_source")


def test_tag_with_a_second_currency_is_read_in_the_assets_currency():
    cf = copy.deepcopy(_nvo())
    node = cf["facts"]["ifrs-full"][TAG]
    node["units"]["USD"] = [dict(e, val=e["val"] / 6.5) for e in node["units"]["DKK"]]
    dkk, ratio, src = _extract(cf)
    check(ratio is not None and abs(dkk - 366e6) < 1e6,
          "NVO's associates with USD convenience facts beside the DKK ones: DKK 366M is read "
          "(was dropped as 'no investment line filed')", f"{dkk} [{src}]")
    check(src and src.startswith(TAG + " at 2025-12-31"), "from the DKK facts at 2025-12-31", str(src))


def test_tag_only_in_another_currency_says_the_app_reads_none():
    cf = copy.deepcopy(_nvo())
    node = cf["facts"]["ifrs-full"][TAG]
    node["units"] = {"USD": [dict(e, val=e["val"] / 6.5) for e in node["units"]["DKK"]]}
    _, ratio, src = _extract(cf)
    check(ratio is None and src == sec_edgar.NONOP_NONE_FILED,
          "a line only in USD while total assets are in DKK is not divided by them", f"{ratio} [{src}]")
    check(src == "sec: no investment line the app reads" and "filed" not in src,
          "and the provenance no longer claims no line was filed", str(src))
    check(facts_mod.NONOP_NONE_FILED == sec_edgar.NONOP_NONE_FILED,
          "domain.facts and sources.sec_edgar carry the same literal")


def test_stored_round3_literal_still_raises_the_note():
    for src in (facts_mod.NONOP_NONE_FILED, "sec: no investment line filed"):
        ff = FinancialFacts("OLD", total_assets=1e9)
        ff.provenance[FIELD] = src
        E._nonop_note(ff, None)
        check(E.NONOP_UNAVAILABLE in ff.flags,
              "provenance %r: the card says SEC data has no line the app reads" % src, str(ff.flags))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX4 E P5 IFRS CURRENCY OK")
