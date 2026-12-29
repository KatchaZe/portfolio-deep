"""Round 2, review C11: cross holdings leave invested capital when the bridge adds them.

Book equity holds MSFT's $33.7B of cross holdings, which earn nothing in EBIT. Left in
invested capital they lowered sales-to-capital (more reinvestment per dollar of growth,
a lower operating value) while the bridge also added them at book."""
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                     # noqa: E402
from domain.engine import deep_v82 as E           # noqa: E402
from tests._harness import check, cut_network     # noqa: E402
from tests._harness import moat_cap_off                # noqa: E402

moat_cap_off()


cut_network()
FIELD = "nonop_investments_to_assets"


_KEEP = object()


def _facts(t, share=_KEEP):
    from pipeline import normalize, validate

    def load(n):
        p = os.path.join(config.FIXTURE_DIR, t, n + ".json")
        return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None
    with contextlib.redirect_stdout(io.StringIO()):
        ff = normalize.build(t, load("sec_companyfacts"), None, load("yahoo_quotesummary"))
        validate.validate(ff)
    if share is not _KEEP:
        setattr(ff, FIELD, share)
    return ff


def _evaluate(ff):
    with contextlib.redirect_stdout(io.StringIO()):
        return E.DeepV82Engine().evaluate(ff, rf=0.045)


def test_msft_sales_to_capital_excludes_cross_holdings():
    ff = _facts("MSFT")
    nonop = getattr(ff, FIELD) * ff.total_assets
    lease = ff.operating_leases or 0
    ic_without = (ff.total_debt or 0) + lease + ff.equity - ff.cash + ff.one_time_addback - nonop
    v = _evaluate(ff)
    s2c = v.dcf["inputs"]["sales_to_capital"]
    check(abs(s2c - round(ff.revenue / ic_without, 3)) < 0.002,
          "MSFT sales-to-capital = revenue / (IC without the $33.7B)",
          f"{s2c} vs {ff.revenue / ic_without:.3f}")
    check(s2c > 0.72, "MSFT s2c rises from 0.690 (cross holdings no longer in IC)", str(s2c))
    # 490.33 on the nine-month average count (7,457M); 490.96 on today's 7,447.4M (cover
    # 7,428.4M on 2026-04-23 + 19M of dilution): 490.33 x 7,457 / 7,447.4
    # The fixture holds Yahoo's two years only, so since 2026-12-29 the tested fade follows
    # them: 392.37 (490.96 on the linear fade). Live, FMP gives MSFT five years.
    check(abs(v.fv_dcf - 392.37) < 0.05, "MSFT DCF value on two analyst years 392.37", str(v.fv_dcf))


def test_no_holdings_no_change():
    a = _evaluate(_facts("MSFT", share=0.0))
    b = _evaluate(_facts("MSFT", share=None))
    check(a.fv_dcf == b.fv_dcf and a.dcf["inputs"]["sales_to_capital"] == b.dcf["inputs"]["sales_to_capital"],
          "no cross holdings: invested capital and value as before", f"{a.fv_dcf} vs {b.fv_dcf}")


if __name__ == "__main__":
    from tests._harness import run_suite
    run_suite(globals(), "FIX2 E C11 INVESTED CAPITAL OK")
