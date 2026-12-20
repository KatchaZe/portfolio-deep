"""E4 follow-up (outside review, 2026-12-18): an insurer's or health plan's investment
portfolio is not a cross holding. It backs claim reserves and its income is already in
revenue, so the equity bridge must not add it again. UNH's $57.7B of long-term
investments added about $64 a share before this fix."""
import contextlib
import gzip
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.engine import deep_v82 as E           # noqa: E402
from domain.facts import FinancialFacts           # noqa: E402
from sources import sec_edgar                     # noqa: E402
from tests._harness import check, cut_network     # noqa: E402

cut_network()
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
F = set(FinancialFacts.__dataclass_fields__)


def _stored(path, **over):
    d = json.load(open(os.path.join(HERE, path), encoding="utf-8"))
    kw = {k: v for k, v in d.items() if k in F}
    kw.update(flags=[], **over)
    return FinancialFacts(**kw)


def _fv(f):
    with contextlib.redirect_stdout(io.StringIO()):
        v = E.DeepV82Engine().evaluate(f, rf=0.045)
    return v.anchor_value, f.flags


def _unh_share():
    cf = json.load(gzip.open(os.path.join(HERE, "sec_gap", "UNH_companyfacts_trim.json.gz")))
    with contextlib.redirect_stdout(io.StringIO()):
        x = sec_edgar.extract(cf)
    return x.get("nonop_investments_to_assets")


def test_unh_float_is_not_added_to_equity():
    share = _unh_share()
    check(share is not None and 0.15 < share < 0.22,
          "SEC reads UNH's long-term investments as ~19% of total assets", str(share))
    base, _ = _fv(_stored("round_k3/UNH.json"))
    fv, flags = _fv(_stored("round_k3/UNH.json", nonop_investments_to_assets=share))
    check(fv == base, "UNH fair value is the same with or without its investment portfolio",
          f"{base} vs {fv}")
    check(E.NONOP_OPERATING in flags, "the card says why the portfolio was not added", str(flags))


def test_health_plan_without_sic_is_exempt_by_ticker():
    f = _stored("round_k3/ELV.json", sic=None, nonop_investments_to_assets=0.2)
    check(E.nonop_is_operating(f) and E._nonop(f) == 0.0,
          "a managed-care name with no SIC on file is still exempt (as for its cash)")


def test_other_firms_still_get_their_cross_holdings():
    f = _stored("round_k3/UNH.json", ticker="XYZ", sic=["7372", "Prepackaged Software"],
                industry="Software - Infrastructure", damodaran_industry="Software (System & Application)",
                nonop_investments_to_assets=0.1)
    check(not E.nonop_is_operating(f), "a software firm's investments are cross holdings")
    check(abs(E._nonop(f) - 0.1 * f.total_assets) < 1, "and are added at book", str(E._nonop(f)))


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "E4 FLOAT EXEMPTION OK")
