"""Round K9 (2026-12-08): E162-E165, from the K8 independent verification.

E162 (K8-verify finding 1): a row with no analyst revenue path is never BUY - at most
     HOLD / Accumulate, next to the MoS caps; the card names the ceiling in Thai.
E163 (K8-verify finding 2, audit F10): without consensus the shifted-band score (FCF-yield
     adjustment included) is scaled 0-5 -> 0-3.5, so P falls at every band edge; MU has
     no flat top from MoS +60% to -5%.
E164 (K8-verify finding 3): the card's uncertainty tooltip shows the no-consensus edges
     and the 3.5 ceiling instead of "Price 5 at MoS >= 50%".
E165 (K8-verify finding 5): an Unrated no-consensus row carries the shifted edges in its
     block, so the advice line and the Risk Desk ADD gate cut where P cuts.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain.engine import deep_v82 as E                   # noqa: E402
from domain.engine import uncertainty as U                # noqa: E402
from tests._harness import check, run_suite                # noqa: E402
from tests import test_cyclical_norm as CN                 # noqa: E402

RANK = E._RECO_RANK
NOCONS = dict(rev_growth_path=[], fwd_growth_y1=None, fwd_growth_near=None, fwd_growth_far=None,
              n_analysts=None, n_analysts_y2=None)
RATINGS = ("Low", "Medium", "High", "Very High", "Extreme", "Unrated")


# --- E162: no consensus -> at most HOLD / Accumulate ---
def test_E162_cap_rule():
    r, why = E.cap_reco_without_consensus("BUY", True)
    check(r == "HOLD / Accumulate" and why and why.startswith(E.NO_CONSENSUS_CAP_TEXT),
          "BUY without consensus -> HOLD / Accumulate, flag starts with the Thai ceiling", f"{r} {why}")
    check(E.NO_CONSENSUS_CAP_TEXT == "ไม่มี consensus — สูงสุด HOLD/Accumulate", "Thai ceiling text")
    for reco in ("HOLD / Accumulate", "HOLD", "SELL / AVOID", "NOT RATED", None):
        check(E.cap_reco_without_consensus(reco, True) == (reco, None), f"{reco} is not lifted or changed")
    check(E.cap_reco_without_consensus("BUY", False) == ("BUY", None), "a consensus row keeps BUY")


def _mu_grid():
    fv = CN._value("MU").anchor_value
    return fv, [(m, CN._value("MU", price=fv * (1 - m))) for m in
                (0.70, 0.60, 0.52, 0.40, 0.30, 0.20, 0.10, 0.0, -0.05, -0.12, -0.30, -0.50, -0.80)]


def test_E162_mu_never_buy_and_says_why():
    fv, rows = _mu_grid()
    check(not any(v.recommendation == "BUY" for _, v in rows), "MU without consensus is never BUY",
          str([(m, v.recommendation) for m, v in rows]))
    capped = [(m, v) for m, v in rows if v.composite is not None and v.composite >= 4.0 and m >= 0]
    check(capped, "some MU step has composite >= 4 and MoS >= 0 (the cap is what holds it)",
          str([(m, v.composite) for m, v in rows]))
    for m, v in capped:
        check(v.recommendation == "HOLD / Accumulate"
              and any(fl.startswith(E.NO_CONSENSUS_CAP_TEXT) for fl in v.flags),
              f"MoS {m:+.0%}: composite {v.composite} reads BUY, capped with the Thai flag",
              f"{v.recommendation} {[fl for fl in v.flags if 'consensus' in fl][-2:]}")
    check(rows[0][1].key_metrics.get("no_consensus_ceiling") == "HOLD / Accumulate",
          "key_metrics carries the ceiling for the card")
    f = CN._facts("MU", rev_growth_path=[[0.30, 20], [0.20, 20]])
    v = E.DeepV82Engine().evaluate(f, rf=0.045)
    check(v.key_metrics.get("no_consensus_ceiling") is None, "a consensus row has no ceiling")


def test_E162_losing_consensus_never_raises_the_rating_on_the_fixtures():
    # same facts with an analyst path and without, across x0.5-1.5 of the price
    paths = ([[0.30, 20], [0.20, 20]], [[0.05, 20], [0.04, 20]], [[0.60, 20], [0.40, 20]])
    bad = []
    for t in ("MU", "TSLA", "VSYC"):
        base = CN._facts(t)
        for path in ([None] if E.consensus_growth_path(base) else paths):
            for i in range(11):
                s = 0.5 + 0.1 * i
                over = {} if path is None else {"rev_growth_path": path}
                a = CN._value(t, price=base.price * s, **over)
                n = CN._value(t, price=base.price * s, **NOCONS)
                if a.recommendation in RANK and n.recommendation in RANK \
                        and RANK[n.recommendation] > RANK[a.recommendation]:
                    bad.append((t, path, round(s, 2), a.recommendation, n.recommendation))
                if n.recommendation == "BUY":
                    bad.append((t, "BUY without consensus", round(s, 2)))
    check(not bad, "no fixture step rates higher, or BUY, without consensus", str(bad[:6]))


# --- E163: P scaled 0-5 -> 0-3.5, moves at every edge ---
def test_E163_scale_after_the_fcf_adjustment():
    hi = {"rating": "High"}
    sc = E.NO_CONSENSUS_P_SCALE
    check(abs(sc - 0.7) < 1e-12, "scale = 3.5 / 5", str(sc))
    for mos, fcf, want in ((0.60, 0.5, 3.5), (0.60, 0.0, 3.5), (0.40, 0.5, 3.15), (0.40, 0.0, 2.8),
                           (0.10, 0.0, 2.1), (-0.10, 0.0, 1.4), (-0.10, -0.5, 1.05), (-0.60, 0.0, 0.7)):
        p = E._r_price(100.0, 100.0 * (1 - mos), [], fcf_adj=fcf, fcf_note="x" if fcf else None,
                       uncertainty=hi, mos_shift=E.NO_CONSENSUS_MOS_SHIFT, scale=sc)
        check(abs(p - want) < 1e-9, f"High, MoS {mos:+.0%}, FCF {fcf:+}: P {want}", str(p))


def test_E163_never_above_the_consensus_p_and_monotone():
    # for the same MoS, every rating and FCF adjustment: P without consensus <= P with,
    # and neither rises as MoS falls
    bad = []
    for r in RATINGS:
        u = {"rating": r}
        for fcf in (-0.5, 0.0, 0.5):
            prev = None
            for k in range(160, -161, -1):
                mos = k / 200.0
                px = 100.0 * (1 - mos)
                kw = dict(fcf_adj=fcf, fcf_note="x" if fcf else None, uncertainty=u)
                c = E._r_price(100.0, px, [], **kw)
                n = E._r_price(100.0, px, [], mos_shift=E.NO_CONSENSUS_MOS_SHIFT,
                               scale=E.NO_CONSENSUS_P_SCALE, **kw)
                if n > c + 1e-9 or n > E.NO_CONSENSUS_P_CAP + 1e-9:
                    bad.append((r, fcf, mos, c, n))
                if prev is not None and n > prev + 1e-9:
                    bad.append(("rise", r, fcf, mos, prev, n))
                prev = n
    check(not bad, "no-consensus P <= consensus P at the same MoS, <= 3.5, never rises as MoS falls", str(bad[:5]))


def test_E163_mu_ladder_has_no_flat_top():
    fv, rows = _mu_grid()
    p = {m: v.P for m, v in rows}
    check(p[0.60] > p[0.40] > p[0.10] >= p[-0.05] > p[-0.12] > p[-0.50],
          "MU P falls at the 50/25/-5/-45 edges: +60 > +40 > +10 >= -5 > -12 > -50", str(p))
    top = [v.P for m, v in rows if -0.05 <= m <= 0.60]
    check(len(set(top)) >= 3, "at least three P levels between MoS +60% and -5% (K8: one, 3.5)", str(top))
    check(max(p.values()) <= 3.5 + 1e-9, "P never above 3.5", str(p))
    notes = [n for _, v in rows for n in v.subscores["breakdown"] if "historical only" in n]
    check(not notes, "the 3.5 cap never binds (the scale already ends at 3.5)", str(notes[:2]))
    for (_, a), (_, b) in zip(rows, rows[1:]):            # rising price
        check(b.P <= a.P + 1e-9 and b.composite <= a.composite + 1e-9
              and RANK[b.recommendation] <= RANK[a.recommendation],
              "P, composite and rating never rise with the price",
              f"{a.P}/{a.composite}/{a.recommendation} -> {b.P}/{b.composite}/{b.recommendation}")


# --- E164: the tooltip shows the no-consensus edges and the 3.5 ceiling ---
def _node(js):
    node = shutil.which("node")
    if not node:
        return None
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(js)
        path = fh.name
    try:
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr[-1500:]
        return json.loads(r.stdout)
    finally:
        os.unlink(path)


def test_E164_tooltip_and_badge_render():
    from tests.test_young_panel_render import _card_js
    nc = CN._value("MU")
    f = CN._facts("MU", rev_growth_path=[[0.30, 20], [0.20, 20]])
    wc = E.DeepV82Engine().evaluate(f, rf=0.045)
    cases = {k: {"uncertainty": v.uncertainty, "key_metrics": v.key_metrics, "anchor_value": v.anchor_value,
                 "dcf": v.dcf} for k, v in (("nc", nc), ("wc", wc))}
    out = _node(_card_js() + "\nconst C=%s;const o={};for(const k in C){o[k]={u:uncertaintyNote(C[k]),"
                "b:noConsensusBadge(C[k])}};console.log(JSON.stringify(o));" % json.dumps(cases))
    if out is None:
        print("SKIP: node not available")
        return
    u, b = out["nc"]["u"], out["nc"]["b"]
    check("Price 5" not in u and "0–3.5" in u and "50% / 25% / -5% / -45%" in u,
          "no-consensus tooltip: shifted High edges and 0-3.5, no 'Price 5'", u)
    check("ไม่มี consensus — สูงสุด HOLD/Accumulate" in b and "3.0" not in b, "badge names the ceiling, no stale 3.0", b)
    check("Price 5 ที่ MoS ≥" in out["wc"]["u"] and out["wc"]["b"] == "",
          "consensus row: plain tooltip, no badge", json.dumps(out["wc"], ensure_ascii=False))


# --- E165: Unrated no-consensus rows carry the shifted edges to advice and the ADD gate ---
def test_E165_unrated_block_feeds_advice_and_add_gate():
    from domain import advice
    from domain.risk import portfolio as RP
    real = U.assess
    U.assess = lambda *a, **k: real(None)            # no scenarios -> Unrated
    try:
        v = CN._value("MU")
    finally:
        U.assess = real
    u = v.uncertainty
    want = [round((b + 0.10) * 100, 1) for b in U.BANDS["Unrated"]]
    check(u["rating"] == "Unrated" and u["bands_pct"] == want and abs(u["add_min_mos"] - 0.25) < 1e-12,
          "Unrated without consensus: edges 50/25/-5/-30, ADD needs 25%", str(u))
    check(advice._bands_pct({"uncertainty": u}) == tuple(want), "advice reads the shifted edges",
          str(advice._bands_pct({"uncertainty": u})))
    gate = RP.add_blocker({"rating": "HOLD / Accumulate", "net_mos": 0.20, "add_min_mos": u["add_min_mos"]})
    check(gate is not None and "25%" in gate, "ADD gate blocks a 20% net MoS at the shifted 25%", str(gate))
    p = [n for n in v.subscores["breakdown"] if n.startswith("P base")]
    check(p and "5 at >= 50%" in p[0] and "4 at >= 25%" in p[0], "P cut on the same 50/25 edges", str(p))


if __name__ == "__main__":
    run_suite(globals(), "ALL ROUND K9 TESTS PASSED")
