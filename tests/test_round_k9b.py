"""Round K9b (2026-12-08, user option 1): remember the last consensus-backed fair value.

E167: a row with no analyst path scores P, the MoS caps and the rating on
     min(its FV, the last FV that had consensus behind it) while that value is at most
     180 days old; the displayed FV and the scenarios stay the model's own.
E168: the record lives in the facts (store, Drive mirror, watch cache), is pruned after
     180 days, split-adjusted from the split history, dropped on an unexplained
     share-count jump.
E169: the card's MoS, advice and the Risk Desk read the scored value; a Thai chip names it.
Fixtures: LLY and NVO facts from the K-series harness (tests/fixtures/round_k9b), the rows
of the K8-verify finding (LLY x1.20-1.50, NVO x1.45).
"""
import copy
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.facts import FinancialFacts                   # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from pipeline import lastgood as LG                       # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests import test_cyclical_norm as CN                 # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RANK = E._RECO_RANK
NOCONS = dict(rev_growth_path=[], fwd_growth_y1=None, fwd_growth_near=None, fwd_growth_far=None,
              n_analysts=None, n_analysts_y2=None)
PRICE_DAY = "2026-11-19"          # the fixtures' T-1 close


def _facts(t, **over):
    d = json.load(open(os.path.join(HERE, "fixtures", "round_k9b", t + ".json")))
    d.update(over)
    return FinancialFacts(**d)


def _ev(t, mult=1.0, **over):
    base = _facts(t)
    f = _facts(t, price=base.price * mult, **over)
    return E.DeepV82Engine().evaluate(f, rf=0.045), f


def _rec(value, day=PRICE_DAY, shares=None):
    return {"value": value, "date": day, "source": "fmp", "shares": shares}


def _memory(t):
    """The FV the row had with consensus at its own price: what a refresh stores."""
    v, f = _ev(t)
    # K9d E176: a refresh stores the consensus model's uncertainty rating with the value
    return dict(_rec(v.anchor_value, shares=f.shares_diluted), unc_rating=(v.uncertainty or {}).get("rating"))


# --- E167: the eight steps and the sweep ---
def test_E167_the_eight_steps():
    for t, mults in (("LLY", (1.20, 1.25, 1.30, 1.35, 1.40, 1.45, 1.50)), ("NVO", (1.45,))):
        mem = _memory(t)
        for m in mults:
            a, _ = _ev(t, m)
            n, _ = _ev(t, m, **NOCONS)
            r, _ = _ev(t, m, fv_consensus_last=mem, **NOCONS)
            check(RANK[n.recommendation] > RANK[a.recommendation],
                  f"{t} x{m}: with no memory the rating still rises ({a.recommendation} -> {n.recommendation})")
            check(RANK[r.recommendation] <= RANK[a.recommendation],
                  f"{t} x{m}: with the remembered FV the rating is not above the consensus one",
                  f"{a.recommendation} vs {r.recommendation}")
            check(r.anchor_value == n.anchor_value and r.key_metrics.get("fv_scored") == round(mem["value"], 2),
                  f"{t} x{m}: the card keeps the model FV; MoS/P/rating use the remembered one",
                  f"{r.anchor_value} {r.key_metrics.get('fv_scored')}")


def test_E167_sweep_property():
    bad = []
    for t in ("LLY", "NVO"):
        mem = _memory(t)
        prev = None
        for i in range(21):
            m = 0.5 + 0.05 * i
            a, _ = _ev(t, m)
            r, _ = _ev(t, m, fv_consensus_last=mem, **NOCONS)
            n, _ = _ev(t, m, **NOCONS)
            if RANK[r.recommendation] > RANK[a.recommendation]:
                bad.append((t, m, "above consensus", a.recommendation, r.recommendation))
            # K9c E174: with the memory binding P drops the no-consensus haircut, so it may sit
            # above the no-memory P; the bound that matters is the consensus rating (above)
            if r.recommendation == "BUY":
                bad.append((t, m, "BUY without consensus"))
            if prev and ((r.P or 0) > (prev.P or 0) + 1e-9 or RANK[r.recommendation] > RANK[prev.recommendation]):
                bad.append((t, m, "rose with the price"))
            prev = r
    check(not bad, "x0.5-1.5: no rating above the consensus one, no BUY, nothing rises with price",
          str(bad[:5]))


def test_E167_memory_above_the_fv_changes_nothing_and_consensus_rows_ignore_it():
    n, _ = _ev("LLY", 1.2, **NOCONS)
    r, _ = _ev("LLY", 1.2, fv_consensus_last=_rec(n.anchor_value * 1.5), **NOCONS)
    # K9c E174: the record is still in force (P on the consensus bands), but the value scored
    # is the model FV: no fv_scored, same MoS basis, rating not above the consensus one
    check("fv_scored" not in r.key_metrics and r.anchor_value == n.anchor_value
          and "no_consensus_shift_pct" not in (r.uncertainty or {}) and r.recommendation != "BUY",
          "a remembered FV above the model FV: the model FV is scored, on the consensus bands, never BUY",
          f"{r.P} {r.recommendation}")
    a, _ = _ev("LLY", 1.2)
    c, _ = _ev("LLY", 1.2, fv_consensus_last=_rec(10.0))
    check((c.P, c.recommendation) == (a.P, a.recommendation) and "fv_scored" not in c.key_metrics,
          "a row with consensus never reads the memory")


def test_E167_scenarios_keep_their_order():
    n, _ = _ev("LLY", 1.2, **NOCONS)
    r, _ = _ev("LLY", 1.2, fv_consensus_last=_memory("LLY"), **NOCONS)
    cn = [c.get("value") for c in (n.scenarios or {}).get("cases") or []]
    cr = [c.get("value") for c in (r.scenarios or {}).get("cases") or []]
    check(cn == cr and cr == sorted(cr) and (r.range_low, r.range_high) == (n.range_low, n.range_high),
          "Bear / Base / Bull and the range are the model's own, in order", f"{cn} {cr}")
    check(r.uncertainty.get("rating") == n.uncertainty.get("rating"), "uncertainty rating unchanged")


def test_E167_never_had_consensus_is_unchanged():
    v = CN._value("MU")
    w = CN._value("MU", fv_consensus_last=None)
    check((v.P, v.composite, v.recommendation) == (w.P, w.composite, w.recommendation)
          and "fv_scored" not in v.key_metrics, "MU (no consensus, no memory) unchanged")
    f = CN._facts("MU")
    check(LG.remember_consensus_fv(f, v, "2026-12-08") is None and f.fv_consensus_last is None,
          "nothing is remembered for a row without an analyst path")


# --- E168: expiry, split, first run, storage ---
def test_E168_expiry_at_181_days():
    day = dt.date.fromisoformat(PRICE_DAY)
    for age, used in ((180, True), (181, False)):
        rec = _rec(1000.0, (day - dt.timedelta(days=age)).isoformat())
        r, _ = _ev("LLY", 1.2, fv_consensus_last=rec, **NOCONS)
        check(("fv_scored" in r.key_metrics) == used, f"engine: {age} days old -> {'used' if used else 'not used'}")
        f = _facts("LLY")
        got, why = LG.carry_consensus_fv(f, {"fv_consensus_last": rec}, day)
        check((got is not None) == used and (why is None) == used and (f.fv_consensus_last is not None) == used,
              f"carry: {age} days old -> {'kept' if used else 'pruned'}", f"{got} {why}")


def test_E168_split():
    f = _facts("LLY")
    sh = f.shares_diluted
    rec = _rec(1000.0, "2026-06-01", shares=sh)
    f2 = copy.deepcopy(f); f2.shares_diluted = sh * 4
    got, why = LG.carry_consensus_fv(f2, {"fv_consensus_last": rec}, "2026-11-20",
                                     splits=[("2020-01-02", 3.0), ("2026-07-15", 4.0)])
    check(got and abs(got["value"] - 250.0) < 1e-9 and abs(got["shares"] - sh * 4) < 1
          and got["split_adjusted"] == [["2026-07-15", 4.0]],
          "a 4:1 split after the record: value / 4, shares x 4; an older split is ignored", str(got))
    got, why = LG.carry_consensus_fv(f2, {"fv_consensus_last": rec}, "2026-11-20", splits=None)
    check(got is None and "share count" in why and f2.fv_consensus_last is None,
          "no split history and shares x4: dropped, never used unadjusted", str(why))
    f3 = copy.deepcopy(f); f3.shares_diluted = sh * 1.05
    got, _ = LG.carry_consensus_fv(f3, {"fv_consensus_last": rec}, "2026-11-20", splits=None)
    check(got and got["value"] == 1000.0, "buyback-size share change: kept as is")
    got, why = LG.carry_consensus_fv(f2, {"fv_consensus_last": rec}, "2026-11-20", splits=[])
    check(got is None and "share count" in (why or ""), "empty history but shares x4: dropped too")


def test_E168_first_run_and_remember():
    f = _facts("LLY", **NOCONS)
    got, why = LG.carry_consensus_fv(f, None, "2026-11-20")
    check(got is None and why is None and f.fv_consensus_last is None, "first run: nothing stored, nothing said")
    v = E.DeepV82Engine().evaluate(f, rf=0.045)
    n, _ = _ev("LLY", 1.0, **NOCONS)
    check((v.P, v.recommendation) == (n.P, n.recommendation), "first run without consensus = K9 behaviour")
    a, fa = _ev("LLY")
    rec = LG.remember_consensus_fv(fa, a, "2026-11-20")
    # K9c E172: dated with the consensus read (this fixture's path is last-good 2026-11-15)
    check(rec and rec["value"] == round(a.anchor_value, 4) and rec["date"] == str(fa.consensus_as_of)[:10]
          and rec["shares"] == fa.shares_diluted and rec["source"],
          "a refresh with consensus stores value, date, source and shares", str(rec))


def test_E168_survives_store_mirror_and_watch_cache():
    a, fa = _ev("LLY")
    LG.remember_consensus_fv(fa, a, "2026-11-20")
    d = json.loads(json.dumps({"facts": {"LLY": fa.to_dict()}}))       # store / Drive copy is JSON
    back = FinancialFacts(**{k: v for k, v in d["facts"]["LLY"].items() if k in FinancialFacts.__dataclass_fields__})
    check(back.fv_consensus_last == fa.fv_consensus_last, "the record survives the JSON store (and its Drive mirror)")
    sub = LG.subset(fa.to_dict())
    check(sub.get("fv_consensus_last") == fa.fv_consensus_last, "the watch cache keeps it too")
    from domain import contracts
    check(contracts.CLOCK.get("fv_consensus_last") and contracts.UNIT.get("fv_consensus_last"),
          "declared in the facts contracts")


def test_E168_refresh_wiring():
    # analyze carries the record in before the engine runs and stores a new one after it;
    # the peer-median re-score stores again (its FV is the one committed)
    import inspect
    from pipeline import fundamentals as FU
    src = inspect.getsource(FU.analyze)
    i_carry, i_eval = src.find("_carry_consensus_fv(ff, prev, splits)"), src.find("get_engine().evaluate(ff, rf=rf)")
    check(0 < i_carry < i_eval, "analyze: carry -> evaluate", f"{i_carry} {i_eval}")
    # K9c E171: remembering moved to commit_fundamentals (after the peer re-score and the
    # outlier mark); test_round_k9c pins it
    check("remember_consensus_fv" in inspect.getsource(FU.commit_fundamentals),
          "the committed (final) FV is remembered")
    f = _facts("LLY", **NOCONS)
    FU._carry_consensus_fv(f, {"fv_consensus_last": _rec(900.0, "2026-01-01")}, None)
    check(f.fv_consensus_last is None and any("not used: expired" in x for x in f.flags),
          "an expired record on a row without consensus is dropped with a flag", str(f.flags[-1:]))


# --- E169: display, advice and Risk Desk read the scored value ---
def test_E169_rows_risk_and_chip():
    from pipeline import rows, risk_report
    r, f = _ev("LLY", 1.2, fv_consensus_last=_memory("LLY"), **NOCONS)
    vd = r.to_dict()
    row = rows.valuation_row("LLY", f.to_dict(), vd, {}, None, rev_surprises=None,
                             has_new_schema=True, fmp_on=False)
    sc = r.key_metrics["fv_scored"]
    want = round((sc - f.price) / sc * 100, 1)
    check(row["anchor_value"] == r.anchor_value and row["mos_pct"] == want and row["fv_consensus_memory"],
          "card: FV shown is the model's, MoS is on the remembered value", f"{row['mos_pct']} vs {want}")
    s = {"results": {"LLY": vd}, "holdings": {"LLY": {"shares": 1, "avg_cost": 100}}}

    class Book:
        positions = {"LLY": f.price}
    vi = risk_report._value_inputs(s, ["LLY"], Book())["LLY"]
    check(abs(vi["mos"] - (sc - f.price) / sc) < 1e-3, "Risk Desk MoS on the remembered value", str(vi["mos"]))
    from tests.test_round_k9 import _node
    from tests.test_young_panel_render import _card_js
    out = _node(_card_js() + "\nconsole.log(JSON.stringify({a:fvMemoryChip(%s),b:fvMemoryChip({anchor_value:1})}));"
                % json.dumps(row))
    if out is None:
        print("SKIP: node not available")
        return
    check("MoS และ rating ใช้ FV ล่าสุดที่มี consensus" in out["a"] and PRICE_DAY in out["a"]
          and "180 วัน" in out["a"] and out["b"] == "", "Thai chip with the value and its date", out["a"])


if __name__ == "__main__":
    run_suite(globals(), "ALL ROUND K9B TESTS PASSED")
