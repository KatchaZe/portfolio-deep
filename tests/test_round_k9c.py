"""Round K9c (2026-12-08): the K9b verification fixes (E170-E174).

E170: a split is applied to the remembered FV exactly once (split_adjusted is read).
E171: the record is taken only from a rated, non-outlier, clean-data refresh, after the
     outlier mark, and carries the engine build (a build change does not invalidate it).
E172: the record is dated with the consensus read date (consensus_as_of), not the refresh day.
E173: the live card (pcard -> valueGauge -> priceVsValueGauge) renders the no-consensus
     chip, the memory chip and "MoS คิดจาก $X (FV ล่าสุดที่มี consensus date)"; anchorCell retired.
E174: when the remembered FV binds, P is read on the consensus bands (no +10 pts, no x0.7),
     capped at 3.5; the HOLD / Accumulate ceiling stays (user decision 2026-12-08).
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.facts import FinancialFacts                   # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from pipeline import lastgood as LG                       # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests.test_round_k9b import _facts, _ev, _rec, _memory, NOCONS, RANK   # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


# --- E170: one application per split ---
def _carries(rec, splits, shares, n):
    prev, out = {"fv_consensus_last": rec}, []
    for i in range(n):
        f = FinancialFacts("X", shares_diluted=shares)
        got, why = LG.carry_consensus_fv(f, prev, "2026-11-%02d" % (20 + i), splits)
        out.append((round(got["value"], 6) if got else None, why))
        prev = {"fv_consensus_last": f.fv_consensus_last}
    return out


def test_E170_split_applied_once_over_consecutive_carries():
    base = {"value": 100.0, "date": "2026-11-10", "source": "fmp", "shares": 1000e6}
    for lab, ratio, shares, rec in (("2:1", 2.0, 2000e6, base), ("5:4", 1.25, 1250e6, base),
                                    ("5:4, no shares", 1.25, 1250e6, dict(base, shares=None)),
                                    ("1:10 reverse", 0.1, 100e6, base)):
        want = round(100.0 / ratio, 6)
        for n in (2, 3):
            got = _carries(dict(rec), [("2026-11-15", ratio)], shares, n)
            check(all(v == want and why is None for v, why in got),
                  f"{lab}: {n} consecutive carries keep {want} (applied once)", str(got))
    # a second split later is applied on its own date, the first is not re-applied
    f = FinancialFacts("X", shares_diluted=2000e6)
    g1, _ = LG.carry_consensus_fv(f, {"fv_consensus_last": dict(base)}, "2026-11-20", [("2026-11-15", 2.0)])
    f2 = FinancialFacts("X", shares_diluted=4000e6)
    g2, _ = LG.carry_consensus_fv(f2, {"fv_consensus_last": g1}, "2026-12-20",
                                  [("2026-11-15", 2.0), ("2026-12-15", 2.0)])
    check(g2 and g2["value"] == 25.0 and len(g2["split_adjusted"]) == 2, "two splits: each once (100 -> 25)", str(g2))
    f3 = FinancialFacts("X", shares_diluted=1000e6)
    g3, _ = LG.carry_consensus_fv(f3, {"fv_consensus_last": dict(base)}, "2026-11-12", [("2026-11-15", 2.0)])
    check(g3 and g3["value"] == 100.0, "an announced split after today is not applied yet")


# --- E171: what may be remembered ---
class _V:
    def __init__(self, fv, reco="HOLD", km=None):
        self.anchor_value, self.recommendation, self.key_metrics = fv, reco, km or {}


def test_E171_validity_gate_and_build():
    import config
    a, f = _ev("LLY")
    f.flags = []
    clean = copy.deepcopy(f)
    from pipeline import dataquality
    dq = [d["code"] for d in dataquality.assess(clean) if d["severity"] in ("warn", "block")]
    rec = LG.remember_consensus_fv(clean, a, "2026-11-20")
    check(rec is not None and not (set(dq) & set(LG.FV_DOUBT_WARNS)), f"LLY fixture remembered (warns {dq})", str(rec))
    import pipeline.dataquality as DQ
    real = DQ.assess
    DQ.assess = lambda ff, today=None: []
    try:
        for lab, v, ok in (("rated", _V(1000.0), True), ("NOT RATED", _V(1000.0, E.NOT_RATED), False),
                           ("outlier", _V(1000.0, km={"fv_outlier": {"flag": True}}), False),
                           ("no FV", _V(None), False)):
            g = copy.deepcopy(f); g.fv_consensus_last = {"value": 1.0, "date": "2026-11-01"}
            got = LG.remember_consensus_fv(g, v, "2026-11-20")
            check((got is not None) == ok and (g.fv_consensus_last["value"] == (1000.0 if ok else 1.0)),
                  f"{lab}: {'remembered' if ok else 'previous record kept'}", str(g.fv_consensus_last))
        g = copy.deepcopy(f)
        got = LG.remember_consensus_fv(g, _V(1000.0), "2026-11-20")
        check(got["build"] == config.BUILD, "the record carries the engine build", str(got))
    finally:
        DQ.assess = real
    DQ_assess = DQ.assess
    try:
        for code, sev, ok in (("stale_financials", "warn", False), ("no_fiscal_year", "warn", False),
                              ("currency_unconverted", "block", False), ("stale_financials", "block", False),
                              ("interim_not_used", "warn", True), ("gap_invested_capital", "warn", True),
                              ("sec_filing_missing", "warn", True)):
            DQ.assess = lambda ff, today=None, c=code, s=sev: [{"code": c, "severity": s, "message": "m", "penalty": 12}]
            g = copy.deepcopy(f)
            got = LG.remember_consensus_fv(g, _V(1000.0), "2026-11-20")
            check((got is not None) == ok, f"data quality {sev} {code}: {'remembered' if ok else 'not remembered'}")
    finally:
        DQ.assess = DQ_assess
    import inspect
    from pipeline import fundamentals as FU, watchlist as W
    c = inspect.getsource(FU.commit_fundamentals)
    check("lastgood.remember_consensus_fv(ff, val, today)" in c, "commit_fundamentals remembers the final FV")
    w = inspect.getsource(W.analyze_row)
    check(w.find("fv_outlier.mark(val)") < w.find("lastgood.remember_consensus_fv(ff, val, today)"),
          "the watchlist remembers after the outlier mark")
    check("remember_consensus_fv" not in inspect.getsource(FU.analyze), "analyze no longer remembers before the mark")


# --- E172: dated with the consensus read ---
def test_E172_record_dated_with_the_consensus_read():
    import pipeline.dataquality as DQ
    real = DQ.assess
    DQ.assess = lambda ff, today=None: []
    try:
        a, f = _ev("LLY")
        f.consensus_as_of = "2026-10-21"                 # a last-good path read live then
        rec = LG.remember_consensus_fv(f, a, "2026-11-19")
        check(rec["date"] == "2026-10-21", "a last-good path keeps its live read date", str(rec))
        f.consensus_as_of = None
        check(LG.remember_consensus_fv(f, a, "2026-11-19")["date"] == "2026-11-19", "no read date -> the refresh day")
    finally:
        DQ.assess = real
    # the engine's 180 days then run from 2026-10-21: price 2027-04-20 (181 days) -> not used
    r, _ = _ev("LLY", 1.2, fv_consensus_last=_rec(1063.33, "2026-10-21"),
               provenance={"price": "yahoo close 2027-04-20 (T-1)"}, **NOCONS)
    check("fv_scored" not in r.key_metrics, "181 days after the live read the memory is not used")


# --- E174: one haircut when the memory binds ---
def test_E174_single_haircut_when_memory_binds():
    check(E.REMEMBERED_FV_KEEPS_NO_CONSENSUS_P is False, "user decision: the memory binding drops the shift and scale")
    a, _ = _ev("ELV")
    r, _ = _ev("ELV", 1.0, fv_consensus_last=_memory("ELV"), **NOCONS)
    check(r.key_metrics.get("fv_scored") is not None, "ELV x1.00: the remembered FV binds")
    check(r.recommendation == a.recommendation == "HOLD" and r.P == min(a.P, E.NO_CONSENSUS_P_CAP),
          "ELV x1.00 stays HOLD; P on the consensus bands, capped at 3.5",
          f"{a.P}/{a.recommendation} vs {r.P}/{r.recommendation}")
    check("no_consensus_shift_pct" not in (r.uncertainty or {}), "the shown edges are the consensus ones too")
    bad = []
    for t in ("NVO", "ELV", "LLY"):
        mem = _memory(t)
        for i in range(21):
            m = 0.5 + 0.05 * i
            c, _ = _ev(t, m)
            n, _ = _ev(t, m, fv_consensus_last=mem, **NOCONS)
            if RANK[n.recommendation] > RANK[c.recommendation] or n.recommendation == "BUY":
                bad.append((t, m, "rise/BUY", c.recommendation, n.recommendation))
            if n.key_metrics.get("fv_scored") is not None and abs(n.key_metrics["fv_scored"] - (c.anchor_value or 0)) < 0.02 \
                    and RANK[n.recommendation] < RANK[c.recommendation] and c.recommendation != "BUY":
                bad.append((t, m, "binding drop at the same FV", c.recommendation, n.recommendation))
    check(not bad, "NVO / ELV / LLY: no rise, no BUY, no non-ceiling drop at the same FV", str(bad[:4]))
    saved = E.REMEMBERED_FV_KEEPS_NO_CONSENSUS_P
    E.REMEMBERED_FV_KEEPS_NO_CONSENSUS_P = True
    try:
        r2, _ = _ev("ELV", 1.0, fv_consensus_last=_memory("ELV"), **NOCONS)
        check(r2.recommendation == "SELL / AVOID", "the old setting (two haircuts) gives SELL / AVOID", r2.recommendation)
    finally:
        E.REMEMBERED_FV_KEEPS_NO_CONSENSUS_P = saved


def test_E174_no_jump_where_the_model_fv_crosses_the_memory():
    # memory = the history FV at x1.00: the model FV drifts with the price across it, so a rule
    # keyed on "binds" would switch the haircut on and off (AXON x1.00 -> x1.05 P rose)
    for t in ("ELV", "LLY"):
        n1, _ = _ev(t, 1.0, **NOCONS)
        mem = _rec(n1.anchor_value)
        prev, bad = None, []
        for i in range(21):
            m = 0.5 + 0.05 * i
            r, _ = _ev(t, m, fv_consensus_last=mem, **NOCONS)
            if prev and ((r.P or 0) > (prev.P or 0) + 1e-9 or (r.composite or 0) > (prev.composite or 0) + 1e-9
                         or RANK[r.recommendation] > RANK[prev.recommendation]):
                bad.append((t, m, prev.P, r.P))
            prev = r
        check(not bad, f"{t}: memory at the model FV, P / composite / rating never rise with the price", str(bad))


def test_E174_continuous_where_the_memory_meets_the_model_fv():
    # a remembered value a hair above vs a hair below the model FV must score the same P
    for t, m in (("ELV", 1.0), ("LLY", 1.2), ("NVO", 1.45)):
        n, _ = _ev(t, m, **NOCONS)
        hi, _ = _ev(t, m, fv_consensus_last=_rec(n.anchor_value * 1.0001), **NOCONS)
        lo, _ = _ev(t, m, fv_consensus_last=_rec(n.anchor_value * 0.9999), **NOCONS)
        check(abs((hi.P or 0) - (lo.P or 0)) < 0.05 and hi.recommendation == lo.recommendation,
              f"{t} x{m}: memory just above / below the model FV -> same P and rating", f"{hi.P} {lo.P}")


# --- E173: the live card renders both chips and the scored FV ---
def _pcard(rows):
    node = shutil.which("node")
    if not node:
        return None
    from tests.frontend_source import frontend_files
    shipped = {os.path.basename(p): p for p in frontend_files()}
    js = ["globalThis.window=globalThis;globalThis.document={addEventListener(){},getElementById(){return null},"
          "querySelectorAll(){return []},querySelector(){return null}};globalThis.localStorage={getItem(){return null},setItem(){}};"]
    for m in ("format.js", "card_signals.js", "card_value.js", "card_drawer.js", "card_peer.js", "card.js"):
        js.append(open(shipped[m], encoding="utf-8").read())
    js.append("const R=%s;console.log(JSON.stringify(R.map(x=>pcard(x,false))));" % json.dumps(rows))
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write("\n".join(js))
        path = fh.name
    try:
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr[-1500:]
        return json.loads(r.stdout)
    finally:
        os.unlink(path)


def test_E173_live_card_renders_the_chips_and_the_scored_fv():
    from pipeline import rows
    out = []
    for over in (dict(fv_consensus_last=_memory("LLY"), **NOCONS), dict(NOCONS), {}):
        v, f = _ev("LLY", 1.2, **over)
        row = rows.valuation_row("LLY", f.to_dict(), v.to_dict(), {}, None, rev_surprises=None,
                                 has_new_schema=True, fmp_on=False)
        row["uncertainty"] = v.uncertainty
        out.append(row)
    html = _pcard(out)
    if html is None:
        print("SKIP: node not available")
        return
    mem, nocons, cons = html
    sc = out[0]["fv_consensus_memory"]
    check("ไม่มี consensus — สูงสุด HOLD/Accumulate" in mem and "ไม่มี consensus — สูงสุด HOLD/Accumulate" in nocons,
          "the no-consensus chip is on the live card")
    check("MoS และ rating ใช้ FV ล่าสุดที่มี consensus" in mem, "the memory chip is on the live card")
    want = "MoS คิดจาก $%s (FV ล่าสุดที่มี consensus %s)" % (f"{sc['value']:,.2f}", sc["date"])
    check((">" + want + "</div>") in mem, "the value block names the scored FV and its date (a line, not only a tooltip)", want)
    check(('title="' + want) in mem and "MoS คิดจาก <b>$" in mem, "the gauge marks the scored FV and labels it")
    check("MoS คิดจาก" not in nocons and "MoS คิดจาก" not in cons and "สูงสุด HOLD/Accumulate" not in cons,
          "no scored-FV line without memory; no chip with consensus")
    check(("$%s" % f"{out[0]['anchor_value']:,.2f}") in mem, "the model FV is still shown")
    src = open(os.path.join(ROOT, "static", "js", "card_value.js"), encoding="utf-8").read()
    check("function anchorCell" not in src, "anchorCell (no caller since ee1fef7) is retired")


def test_E173_times_fv_on_the_mos_basis():
    from pipeline import rows
    v, f = _ev("LLY", 2.4, fv_consensus_last=_memory("LLY"), **NOCONS)
    row = rows.valuation_row("LLY", f.to_dict(), v.to_dict(), {}, None, rev_surprises=None,
                             has_new_schema=True, fmp_on=False)
    html = _pcard([row])
    if html is None:
        return
    ratio = f.price / row["fv_consensus_memory"]["value"]
    check(row["mos_pct"] < -100 and ("ราคา %.1f× FV" % ratio) in html[0],
          "'ราคา N× FV' divides by the scored FV, like MoS", "%.1f %s" % (ratio, row["mos_pct"]))


if __name__ == "__main__":
    run_suite(globals(), "ALL ROUND K9C TESTS PASSED")
