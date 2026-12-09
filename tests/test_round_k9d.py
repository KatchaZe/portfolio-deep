"""Round K9d (2026-12-09): the K9c verification notes (E175-E178).

E175: splits up to the refresh that computed the remembered FV are already in its value;
     the record keeps that refresh day (computed_on) and carries reference it, so a last-good
     refresh across a split no longer applies the split a second time. Split dedup compares
     ratios rounded, not as exact floats.
E176: with a remembered FV in force, P cuts on the consensus model's uncertainty bands,
     stored with the record; a record without them uses the strictest bands.
E177: a record in force that does not bind says so on the card and in a flag.
"""
import copy
import datetime as dt
import json
import os
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.facts import FinancialFacts                   # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from domain.engine import uncertainty as U                # noqa: E402
from pipeline import lastgood as LG                       # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests.test_round_k9b import _facts, _ev, _rec, _memory, NOCONS, RANK   # noqa: E402

d = dt.date


def _no_gate(fn):
    def run():
        real = LG.remember_block_reason
        LG.remember_block_reason = lambda ff, val: None
        try:
            fn()
        finally:
            LG.remember_block_reason = real
    run.__name__ = fn.__name__
    return run


def _remember_across_split(fv, shares):
    ff = FinancialFacts("X", shares_diluted=shares)
    ff.consensus_as_of = "2026-11-01"                  # last-good path read before the split
    ff.rev_growth_path = [[0.1, 10], [0.1, 10]]
    ff.provenance = {"rev_growth_path": "last-good fmp (2026-11-01)"}
    return LG.remember_consensus_fv(ff, NS(anchor_value=fv, uncertainty={"rating": "Medium"}), d(2026, 11, 20))


# --- E175: a last-good refresh across a split ---
@_no_gate
def test_E175_last_good_refresh_across_a_split():
    for lab, ratio, fv, shares in (("5:4", 1.25, 80.0, 1250e6), ("2:1", 2.0, 50.0, 2000e6)):
        rec = _remember_across_split(fv, shares)
        check(rec["date"] == "2026-11-01" and rec["computed_on"] == "2026-11-20",
              f"{lab}: dated with the read, computed_on = the refresh day", str(rec))
        prev = {"fv_consensus_last": rec}
        for day in (d(2026, 12, 5), d(2026, 12, 12)):
            f = FinancialFacts("X", shares_diluted=shares)
            got, why = LG.carry_consensus_fv(f, prev, day, [("2026-11-15", ratio)])
            check(got is not None and got["value"] == fv and why is None,
                  f"{lab}: carry {day} keeps {fv} (the split is already in the value)", f"{got} {why}")
            prev = {"fv_consensus_last": f.fv_consensus_last}
        # a split after the refresh day is still applied, once
        f = FinancialFacts("X", shares_diluted=shares * 2)
        got, _ = LG.carry_consensus_fv(f, {"fv_consensus_last": rec}, d(2026, 12, 20),
                                       [("2026-11-15", ratio), ("2026-12-10", 2.0)])
        check(got and got["value"] == fv / 2, f"{lab}: a later 2:1 still halves it", str(got))


def test_E175_split_dedup_tolerates_float_noise():
    base = {"value": 100.0, "date": "2026-11-10", "source": "fmp", "shares": 1000e6}
    f = FinancialFacts("X", shares_diluted=1250e6)
    g1, _ = LG.carry_consensus_fv(f, {"fv_consensus_last": dict(base)}, "2026-11-20", [("2026-11-15", 1.25)])
    f2 = FinancialFacts("X", shares_diluted=1250e6)
    g2, _ = LG.carry_consensus_fv(f2, {"fv_consensus_last": g1}, "2026-11-27", [("2026-11-15", 1.2500000001)])
    check(g2 and g2["value"] == 80.0, "1.2500000001 on a later fetch is the same split (80 stays 80)", str(g2))
    f3 = FinancialFacts("X", shares_diluted=1250e6)
    g3, _ = LG.carry_consensus_fv(f3, {"fv_consensus_last": g1}, "2026-11-27", [("2026-11-15T00:00:00", 1.25)])
    check(g3 and g3["value"] == 80.0, "a date with a time part is the same split")


# --- E176: P bands from the consensus model ---
@_no_gate
def test_E176_record_carries_the_consensus_uncertainty():
    a, f = _ev("LLY")
    rec = LG.remember_consensus_fv(f, a, "2026-11-20")
    check(rec.get("unc_rating") == (a.uncertainty or {}).get("rating"), "the record stores the consensus model's rating",
          str(rec))


def _p_same_mos(t, m):
    """(P with consensus, P without consensus + record at the consensus FV) at the same scored FV."""
    a, f = _ev(t, m)
    mem = dict(_rec(a.anchor_value, shares=f.shares_diluted), unc_rating=(a.uncertainty or {}).get("rating"))
    r, _ = _ev(t, m, fv_consensus_last=mem, **NOCONS)
    return a, r


def test_E176_p_never_above_the_consensus_p_at_the_same_mos():
    bad = []
    for t in ("PFE", "LLY", "NVO", "ELV"):
        for i in range(0, 21, 2):
            m = 0.5 + 0.05 * i
            a, r = _p_same_mos(t, m)
            if r.key_metrics.get("fv_scored") is not None and (r.P or 0) > (a.P or 0) + 1e-9:
                bad.append((t, m, a.P, r.P))
            if RANK[r.recommendation] > RANK[a.recommendation]:
                bad.append((t, m, "rating", a.recommendation, r.recommendation))
    check(not bad, "with the record at the consensus FV: P and rating never above the consensus ones", str(bad[:4]))


def test_E176_bands_from_the_record_and_strictest_fallback():
    hi, med = U.BANDS["High"], U.BANDS["Medium"]
    got = E._memory_p_bands({"unc_rating": "Medium"}, {"rating": "High"})
    check(tuple(got) == tuple(med), "record Medium, history High: the Medium (consensus) bands", str(got))
    strict = E._memory_p_bands({}, {"rating": "High"})
    # K10 E185: Extreme is included (K9d verify note 2)
    want = tuple(max(U.BANDS[r][i] for r in ("Low", "Medium", "High", "Very High", "Extreme")) for i in range(4))
    check(tuple(strict) == want, "no rating stored: the strictest edge of every rating, Extreme included", str(strict))
    # PFE-shaped case: history High is more lenient below zero than consensus Medium
    for mos in (-0.12, -0.14, 0.12, 0.25):
        p_med = E._r_price(100.0, 100 * (1 - mos), [], uncertainty={"rating": "Medium"})
        p_mem = E._r_price(100.0, 100 * (1 - mos), [], uncertainty={"rating": "High"}, bands=got)
        p_fb = E._r_price(100.0, 100 * (1 - mos), [], uncertainty={"rating": "High"}, bands=strict)
        check(p_mem == p_med and p_fb <= p_med, f"MoS {mos:+.0%}: record bands = consensus P, fallback <= it",
              f"{p_med} {p_mem} {p_fb}")


# --- E177: a record in force that does not bind is visible ---
def test_E177_in_force_not_binding_flag_and_card():
    n, f = _ev("ELV", 1.3, **NOCONS)
    rec = dict(_rec(n.anchor_value * 1.2), unc_rating="Medium")
    r, f = _ev("ELV", 1.3, fv_consensus_last=rec, **NOCONS)
    km = r.key_metrics
    check(km.get("fv_scored") is None and (km.get("fv_consensus_in_force") or {}).get("date") == rec["date"],
          "record above the model FV: not scored, but marked in force with its date", str(km.get("fv_consensus_in_force")))
    check(any(x.startswith(E.FV_BANDS_TEXT) for x in r.flags), "a Thai flag says the P bands come from the record",
          str([x for x in r.flags if "consensus" in x][-2:]))
    from pipeline import rows
    from tests.test_round_k9c import _pcard
    row = rows.valuation_row("ELV", f.to_dict(), r.to_dict(), {}, None, rev_surprises=None,
                             has_new_schema=True, fmp_on=False)
    row["uncertainty"] = r.uncertainty
    n2, f2 = _ev("ELV", 1.3, **NOCONS)
    row2 = rows.valuation_row("ELV", f2.to_dict(), n2.to_dict(), {}, None, rev_surprises=None,
                              has_new_schema=True, fmp_on=False)
    row2["uncertainty"] = n2.uncertainty
    html = _pcard([row, row2])
    if html is None:
        print("SKIP: node not available")
        return
    want = "Price ใช้เกณฑ์ MoS แบบมี consensus (FV ที่จำไว้ %s)" % rec["date"]
    check(want in html[0] and want not in html[1], "the card says so on the in-force row only", want)


if __name__ == "__main__":
    run_suite(globals(), "ALL ROUND K9D TESTS PASSED")
