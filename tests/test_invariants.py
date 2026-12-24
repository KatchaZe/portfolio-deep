"""
test_invariants — things that must be true of EVERY row, on every ticker, always.

Not a unit test of any one function. Each check below is an identity that holds across
TWO code paths, and every one of them was a real defect first:

  I1  the two "actual revenue growth" figures on a card must be the same number
      (P3-1: the Demand pillar said 14.9% while the reverse DCF printed 29.8%)
  I2  spread must equal ROIC - WACC, on the ROIC the card actually shows
      (D3: the trend delta was built from a raw ROIC against an R&D-adjusted one)
  I3  the anchor fair value must be a value some method actually produced
  I4  the anchor must sit inside the range shown next to it
  I5  no other panel may offer what the rating holds back: a GARP candidate, a name the
      Targets may add to and a buy-side Action are all rated BUY or HOLD / Accumulate
      (2026-12-24: Targets said ADD on ELV, whose rating the ROIC gate caps at HOLD)
  I6  upside% must equal (anchor - price)/price
  I7  the watchlist row and the holdings row must carry the same fields
      (`2df2ce2 watchlist parity` — the schema used to be written twice)
  I8  a surprise list must be read newest-by-DATE, whatever order the source sent
      (B6: Yahoo returns newest-first, everything else oldest-first)
  I9  no pillar may score above 5 or below 0
  I14 on the same row and in the same market, stronger momentum never gives a weaker
      Action (2026-12-24: in RISK-OFF strong names read WAIT and weak ones ACCUMULATE)
  PP1 the peer panel and moat trend never move a score, fair value or recommendation
      (E18 in docs/peer-panel/PAST_ERRORS.md)

WHY A SEPARATE FILE
-------------------
Unit tests pin what a function DOES. These pin what the SYSTEM must never do. Three
review rounds found 9 of 16 defects by running real data and noticing two numbers that
should agree did not — this is that method, written down so it runs every time instead
of being reinvented each round.

The rows are the user's store when there is one, else the public filing data in
tests/fixtures/invariants (tools/invariant_fixture.py), so the suite never skips: from
2026-12-13 to 2026-12-24 it called two functions the engine rebuild had removed and
every run without a store still passed.

Run: python -m tests.test_invariants
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import advice, momentum, pead          # noqa: E402
from domain.engine.contract import BUY_SIDE        # noqa: E402
from domain.engine.deep_v82 import DeepV82Engine    # noqa: E402
from domain.facts import FinancialFacts             # noqa: E402
from domain.risk.portfolio import add_blocker      # noqa: E402
from pipeline import rows, screen                  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURE = os.path.join(HERE, "fixtures", "invariants", "facts.json")
RF = 0.045
EPS = 0.02          # percentage points: two figures within this are the same number
from tests._harness import FAIL, check, full_store, run_suite  # noqa: E402


def _rows():
    """(ticker, facts, valuation) for every ticker of the user's store, or of the
    committed fixture when there is no whole store with facts."""
    store = full_store()
    if not (store or {}).get("facts"):
        with open(FIXTURE, encoding="utf-8") as fh:
            store = json.load(fh)
    fields = set(FinancialFacts.__dataclass_fields__)
    engine = DeepV82Engine()
    out = []
    for t, fd in sorted((store.get("facts") or {}).items()):
        kw = {k: v for k, v in fd.items() if k in fields}
        kw["flags"] = []
        ff = FinancialFacts(**kw)
        try:
            out.append((t, ff, engine.evaluate(ff, rf=RF)))
        except Exception as e:
            FAIL.append(f"{t} crashed: {type(e).__name__}: {e}")
    return out


ROWS = _rows()


def _note(v, prefix):
    return next((n for n in v.subscores.get("breakdown", []) if n.startswith(prefix)), "")


# --------------------------------------------------------------------------
def test_growth_agrees_across_paths():
    """I1 — P3-1. The Demand band and the reverse-DCF 'actual' describe the same
    quantity for the same company; a card cannot show two of them."""
    print("I1 the two 'actual revenue growth' figures agree")
    bad = []
    for t, ff, v in ROWS:
        rd = v.reverse_dcf or {}
        shown = rd.get("actual_1y_pct")
        m = re.search(r"D base\(growth (-?\d+)%\)", _note(v, "D base"))
        if shown is None or not m:
            continue
        # the D note rounds to whole percent, so compare at that resolution
        if abs(float(m.group(1)) - round(shown)) > 1:
            bad.append(f"{t}: D {m.group(1)}% vs RevDCF {shown}%")
    check(not bad, f"same growth on both paths ({len(ROWS)} tickers)", "; ".join(bad))


def test_spread_identity():
    """I2 — D3. spread is a derived value; it must reconcile to the ROIC on the card."""
    print("I2 spread == ROIC - WACC, on the ROIC actually displayed")
    bad = []
    for t, ff, v in ROWS:
        km = v.key_metrics or {}
        roic = km.get("roic_adj_pct") if km.get("roic_adj_pct") is not None else km.get("roic_pct")
        w, sp = km.get("wacc_pct"), km.get("spread_pct")
        if None in (roic, w, sp):
            continue
        if abs((roic - w) - sp) > EPS:
            bad.append(f"{t}: {roic} - {w} != {sp}")
    check(not bad, "reconciles on every ticker", "; ".join(bad))


def test_anchor_is_a_real_method_output():
    """I3 — the anchor must be a number some valuation method produced, not a residue."""
    print("I3 the anchor fair value came from a method that ran")
    bad = []
    for t, ff, v in ROWS:
        if v.anchor_value is None or v.anchor_method == "Terminal-Anchored Reverse DCF":
            continue
        mc = (v.young_dcf or {}).get("monte_carlo") or {}
        cands = [x for x in (v.fv_dcf, v.fv_excess_return, v.fv_peg, v.fv_fvp, mc.get("p50")) if x]
        if not any(abs(v.anchor_value - c) < 0.01 for c in cands):
            bad.append(f"{t}: anchor {v.anchor_value} not in {cands}")
    check(not bad, "every anchor traces to DCF / excess return / PEG / FVP / young-DCF p50", "; ".join(bad))


def test_anchor_inside_its_range():
    """I4 — a range printed beside a point value must contain it."""
    print("I4 range_low <= anchor <= range_high")
    bad = [f"{t}: {v.range_low} / {v.anchor_value} / {v.range_high}"
           for t, ff, v in ROWS
           if v.range_low and v.range_high and v.anchor_value
           and not (v.range_low - 0.01 <= v.anchor_value <= v.range_high + 0.01)]
    check(not bad, "the anchor is always inside the band shown with it", "; ".join(bad))


def _display_row(t, ff, v, momentum_v2=None):
    return dict(rows.valuation_row(t, ff.to_dict(), v.to_dict(), {}, None, rev_surprises=None,
                                   has_new_schema=True, fmp_on=False), momentum_v2=momentum_v2 or {})


def test_no_panel_offers_what_the_rating_holds_back():
    """I5 — the rating carries the quality gate (ROIC* below WACC is at most HOLD). The
    GARP screen, the Targets' ADD and the card's Action each read value on their own, so
    each could offer a name the rating holds back; the screen and the Targets both did."""
    print("I5 GARP, ADD and a buy-side Action only on a name rated to buy")
    garp, add, act = [], [], []
    for t, ff, v in ROWS:
        if v.recommendation in BUY_SIDE:
            continue
        if screen.item(t, v.to_dict(), ff.price)["candidate"]:
            garp.append(f"{t} ({v.recommendation})")
        mos = (v.anchor_value - ff.price) / v.anchor_value if v.anchor_value and ff.price else None
        if add_blocker({"rating": v.recommendation, "net_mos": mos,
                        "add_min_mos": (v.uncertainty or {}).get("add_min_mos")}) is None:
            add.append(f"{t} ({v.recommendation}, MoS {mos * 100:.0f}%)")
        if advice.action(_display_row(t, ff, v)) in ("BUY", "ACCUMULATE"):
            act.append(f"{t} ({v.recommendation})")
    check(not garp, "no GARP candidate the rating holds back", "; ".join(garp))
    check(not add, "no ADD the rating holds back", "; ".join(add))
    check(not act, "no buy-side Action the rating holds back", "; ".join(act))
    held = [t for t, ff, v in ROWS if v.recommendation == "HOLD" and v.anchor_value and ff.price
            and (v.anchor_value - ff.price) / v.anchor_value >= (v.uncertainty or {}).get("add_min_mos", 9)]
    print(f"  (names cheap enough to BUY that the quality gate holds at HOLD: {', '.join(held) or 'none'})")


ACTION_ORDER = ("REDUCE", "NO ADD", "WATCH", "HOLD?", "HOLD", "ACCUMULATE", "BUY")


def test_stronger_momentum_never_weakens_the_action():
    """I14 — momentum schedules an entry. Whatever the market regime, the same name with
    better momentum may not read as less of a buy, and RISK-OFF never reads BUY."""
    print("I14 Action rises (or stays) with momentum, in both regimes")
    bad, buys = [], []
    for t, ff, v in ROWS:
        for regime in ("risk_on", "risk_off"):
            acts = [advice.action(_display_row(t, ff, v, {
                "mom_label": lab, "crash_guard": momentum.crash_guard(lab, regime)}))
                for lab in ("Negative", "Weak", "Neutral", "Positive", "Strong")]
            unknown = [a for a in acts if a is not None and a not in ACTION_ORDER]
            ranks = [ACTION_ORDER.index(a) for a in acts if a in ACTION_ORDER]
            if unknown or ranks != sorted(ranks):
                bad.append(f"{t} {regime}: {' > '.join(map(str, acts))}")
            if regime == "risk_off" and "BUY" in acts:
                buys.append(t)
    check(not bad, f"no inversion ({len(ROWS)} tickers x 2 regimes)", "; ".join(bad[:4]))
    check(not buys, "RISK-OFF never reads BUY", ", ".join(buys))


def test_upside_identity():
    """I6 — the number the card leads with is arithmetic on two others."""
    print("I6 upside% == (anchor - price) / price")
    bad = []
    for t, ff, v in ROWS:
        if not (v.anchor_value and ff.price):
            continue
        want = (v.anchor_value - ff.price) / ff.price * 100
        m = re.search(r"([-+]?\d+)% upside", v.verdict or "")
        if m and abs(float(m.group(1)) - want) > 1.0:
            bad.append(f"{t}: verdict says {m.group(1)}%, arithmetic says {want:.0f}%")
    check(not bad, "the verdict line reconciles to price and anchor", "; ".join(bad))


def test_row_schema_parity():
    """I7 — the watchlist row (watchlist.analyze_row) and the holdings row
    (portfolio.view) must carry the same fields, or one tab silently lacks a feature
    the other has. This has shipped once already. Both now build through
    rows.valuation_row; this pins that they still do, and that the holdings row keeps
    every field the shared builder emits."""
    print("I7 watchlist and holdings rows carry the same fields")
    import inspect
    from pipeline import portfolio, rows, watchlist
    shared = "rows.valuation_row("
    check(shared in inspect.getsource(watchlist.analyze_row)
          and shared in inspect.getsource(portfolio),
          "both row paths build through rows.valuation_row")

    ff = FinancialFacts("PARITY", company="Parity", sector="Technology", price=100.0)
    f = ff.to_dict()
    v = DeepV82Engine().evaluate(ff, rf=RF).to_dict()
    watch = rows.valuation_row("PARITY", f, v, {}, None, rev_surprises=None,
                               has_new_schema=True, fmp_on=False)
    watch["advice"] = None
    s = {"holdings": {"PARITY": {"shares": 1, "avg_cost": 50.0}},
         "facts": {"PARITY": f}, "results": {"PARITY": v}, "momentum": {},
         "updated": {}, "rev_surprises": {}, "market": {}}
    hold = portfolio.view(s)["rows"][0]
    missing = sorted(set(watch) - set(hold))
    check(not missing and len(watch) > 40,
          f"holdings path has every watchlist field ({len(watch)} checked)", str(missing))


def test_surprise_lists_are_read_by_date():
    """I8 — B6. Source order is not chronology; the newest quarter is a date question."""
    print("I8 the newest quarter is picked by date, not list position")
    bad = []
    for t, ff, v in ROWS:
        rows = ff.earnings_surprises or getattr(ff, "eps_surprises_backfill", None) or []
        qs = [r.get("quarter") for r in rows if isinstance(r, dict) and r.get("quarter")]
        if len(qs) < 2:
            continue
        want = max(qs)
        got = (pead.latest(rows) or {}).get("quarter")
        if got != want:
            bad.append(f"{t}: latest={got} but newest quarter on file is {want}")
    check(not bad, f"every stored track record resolves to its newest quarter", "; ".join(bad))
    # and the helper must be order-blind, not merely correct on today's data
    a = [{"quarter": "2026-03-31", "grade": "beat"}, {"quarter": "2025-06-30", "grade": "miss"}]
    check(pead.latest(a) == pead.latest(list(reversed(a))),
          "the same rows in either order give the same answer")


def test_scores_stay_in_band():
    """I9 — the pillars are 0-5 by definition. An adjustment that overflows shows up here
    before it shows up on a card nobody can explain."""
    print("I9 pillars in [0,5]")
    bad = [f"{t}.{name}={x}" for t, ff, v in ROWS
           for name, x in (("D", v.D), ("E_exec", v.E_exec), ("E_econ", v.E_econ), ("P", v.P))
           if x is not None and not (0 - 1e-9 <= x <= 5 + 1e-9)]
    check(not bad, f"all {len(ROWS)} rows in band", "; ".join(bad))


def test_roic_basis_is_declared_and_consistent():
    """I10 — G4. D3 was two ROICs subtracted across different bases: the current one
    R&D-capitalized, the prior one raw, reported as a 25.4pp collapse in returns that
    never happened. The basis is now recorded on every row, and the rule is that a trend
    may only be reported when BOTH sides could be measured the same way — `_roic_fy`
    returns None rather than mix, and the row says so."""
    print("I10 the ROIC basis is recorded, and no trend crosses two bases")
    bad = []
    for t, ff, v in ROWS:
        km = v.key_metrics or {}
        basis = km.get("roic_basis")
        if km.get("roic_pct") is None and basis is None:
            continue                                     # nothing measured, nothing to declare
        if basis not in ("raw+leases", "rd_capitalized+leases"):
            bad.append(f"{t}: basis={basis!r}")
            continue
        # if the headline is R&D-capitalized, a reported trend must not have been built
        # from a raw prior year — the engine expresses that by skipping with a flag
        trend_note = _note(v, "E_econ 1y-ROIC-trend")
        skipped = any("ROIC trend skipped" in fl for fl in v.flags)
        if trend_note and skipped:
            bad.append(f"{t}: reports a trend AND says it was skipped")
    check(not bad, f"basis declared on every measurable row ({len(ROWS)} checked)",
          "; ".join(bad))
    bases = {(v.key_metrics or {}).get("roic_basis") for _, _, v in ROWS}
    check(len(bases - {None}) >= 1, "at least one basis is actually in use", str(bases))


def test_contract_scanner_is_clean_and_declared():
    """I11 — the clock/unit contract covers the schema and the production modules pass.
    Duplicated from test_contracts on purpose: this file is the one a reviewer runs, and
    a contract that is only checked in its own test is easy to forget exists."""
    print("I11 clock/unit contract holds across the schema and the engine")
    from domain import contracts
    check(not contracts.undeclared_fields(FinancialFacts), "every field declares a clock",
          str(contracts.undeclared_fields(FinancialFacts)))
    check(not contracts.undeclared_units(FinancialFacts), "every field declares a unit",
          str(contracts.undeclared_units(FinancialFacts)))
    with open(os.path.join(ROOT, "pipeline", "normalize.py"), encoding="utf-8") as fh:
        unconverted = contracts.unconverted_money(fh.read())
    check(not unconverted, "every money field is FX-converted", str(unconverted))
    hits = contracts.scan_all(ROOT)
    check(not hits, "no clock or unit crossing in production code",
          "; ".join(f"{f}:{h[0]} {h[3]}" for f, hs in hits.items() for h in hs))


# --------------------------------------------------------------------------
# PP1 the peer panel and moat trend are display only
# --------------------------------------------------------------------------
PP1_FIELDS = ("recommendation", "signal", "D", "E_exec", "E_econ", "P",
              "anchor_method", "anchor_value", "range_low", "range_high", "fv_dcf",
              "fv_excess_return", "fv_peg", "fv_fvp")
PP1_ROW = ("recommendation", "anchor_value", "upside_pct", "advice")


def _pp1_run(attach):
    """{ticker: (valuation fields, display-row fields, panel)} after the real
    fundamentals._attach_relative, with the network parts faked (a fixed relative block
    holding panel points, a fixture universe) and `attach` as the panel hook."""
    import copy
    import datetime as dt
    from types import SimpleNamespace
    from domain import peer_panel as PPm
    from pipeline import fundamentals, peers

    today = dt.date(2026, 11, 16)
    snap = lambda r: PPm.fy_snapshot([[f"{y}-12-31", r * (1 - .1 * i)] for i, y in enumerate(range(2025, 2020, -1))],
                                     [[f"{y}-12-31", r * .4] for y in range(2025, 2020, -1)])
    pts = [dict({"symbol": f"Z{i}", "source": "damodaran", "currency": "USD", "accounting_standard": "us-gaap",
                 "period_end": "2026-09-30", "price_date": "2026-11-13", "revenue_ttm": 1e9 * (i + 1),
                 "ebit_ttm": 2e8 * (i + 1), "net_income_ttm": 1e8 * (i + 1), "ev": 3e9 * (i + 1),
                 "market_cap": 2.5e9 * (i + 1), "addback": 0.0}, **snap(1e9 * (i + 1))) for i in range(6)]
    block = {"model": {"panel_points": pts, "version": peers.MODEL_VERSION}, "excluded": [], "notes": []}
    tickers = [t for t, _ff, _v in ROWS]
    members = {f"Z{i}": ["Software", "1", "United States"] for i in range(6)}
    members.update({t: ["Software", "1", "United States"] for t in tickers})
    ciks = {t: str(n + 1).zfill(10) for n, t in enumerate(sorted(members))}
    frames = {y: {int(c): [1e9, f"{y}-12-31"] for c in ciks.values()} for y in range(2021, 2026)}
    uni = peers.Universe(members, {}, {}, as_of="2026-01", frames=frames)
    saved = (peers.relative_value, peers.Universe.lazy, peers.resolve_cik, fundamentals.attach_panel)
    peers.relative_value = lambda f, *a, **k: (copy.deepcopy(block), 0)
    peers.Universe.lazy = classmethod(lambda cls, today, **k: uni)
    peers.resolve_cik = lambda t: (ciks.get(t), t)
    fundamentals.attach_panel = attach
    try:
        fetched = {t: (ff, copy.deepcopy(v)) for t, ff, v in ROWS}
        fundamentals._attach_relative(fetched, "", None, {}, today=today)
    finally:
        peers.relative_value, peers.Universe.lazy, peers.resolve_cik, fundamentals.attach_panel = saved
    out = {}
    for t, (ff, v) in fetched.items():
        f, vd = ff.to_dict(), v.to_dict()
        row = rows.valuation_row(t, f, vd, {}, None, rev_surprises=f.get("rev_surprises_fmp"),
                                 has_new_schema=True, fmp_on=False)
        row["advice"] = advice.build(row)
        out[t] = ({k: vd.get(k) for k in PP1_FIELDS}, {k: row.get(k) for k in PP1_ROW},
                  vd.get("peer_panel"), vd.get("moat_trend"))
    return out


def _pp1_diffs(a, b):
    bad = []
    for t in a:
        for i, what in ((0, "valuation"), (1, "row")):
            for k in a[t][i]:
                if a[t][i][k] != b[t][i][k]:
                    bad.append(f"{t} {what}.{k}: {a[t][i][k]!r} vs {b[t][i][k]!r}")
    return bad


def test_peer_panel_never_moves_a_score():
    """PP1 (E18: REV-23 was a display feature that moved a routing decision).

    Every stored ticker is taken through the real wiring twice, once with the panel
    computed and once with it removed. Every pillar, the fair value,
    the recommendation and the display row's verdict must be identical, and the panel
    must actually have been built (a PP1 over empty panels proves nothing)."""
    print("PP1 peer panel and moat trend are display only")
    from pipeline import fundamentals
    on = _pp1_run(fundamentals.attach_panel)
    off = _pp1_run(lambda *a, **k: None)
    built = [t for t in on if (on[t][2] or {}).get("table") and on[t][3]]
    check(len(built) == len(on) and on, f"the panel was built for every row ({len(built)}/{len(on)})")
    check(all(not off[t][2] and not off[t][3] for t in off), "the removed run carries no panel")
    bad = _pp1_diffs(on, off)
    check(not bad, f"pillars, fair value and recommendation identical ({len(on)} rows)",
          "; ".join(bad[:5]))


# --------------------------------------------------------------------------
# MUTATION SELF-TEST
# --------------------------------------------------------------------------
def test_the_invariants_can_actually_fail():
    """An invariant that cannot go red is decoration.

    Every check above passes today, which proves nothing on its own — a check with a
    typo in it also passes. So the two invariants that correspond to defects we actually
    shipped are exercised against those defects, put back in memory for the duration.
    If a refactor ever makes one of them structurally unable to fire, this notices.

    (This is the reason the 46-suite wall was green while P3-1 was live: nobody had
    asked the tests to prove they could detect it.)"""
    print("SELF the invariants are shown to catch the defects they were written for")

    # P3-1: drop the growth the engine passes in, so the reverse DCF recomputes
    # `actual_1y_pct` from a TTM over a fiscal year two periods back — the old behaviour.
    import domain.engine.deep_v82 as eng
    original = eng.reverse_dcf

    def without_supplied_growth(*a, **kw):
        kw.pop("actual_growth", None)
        return original(*a, **kw)

    # round 8: profitable rows run reverse_dcf_ginzu, whose only growth input is the one
    # supplied; the defect there is a growth on the wrong clock, so shift it 10pp
    original_g = eng.reverse_dcf_ginzu

    def wrong_clock(kw, ev, actual_growth=None, roic_term=None):
        ag = None if actual_growth is None else actual_growth + 0.10
        return original_g(kw, ev, actual_growth=ag, roic_term=roic_term)

    eng.reverse_dcf = without_supplied_growth
    eng.reverse_dcf_ginzu = wrong_clock
    try:
        broken = _rows()
        bad = []
        for t, ff, v in broken:
            shown = (v.reverse_dcf or {}).get("actual_1y_pct")
            m = re.search(r"D base\(growth (-?\d+)%\)", _note(v, "D base"))
            if shown is not None and m and abs(float(m.group(1)) - round(shown)) > 1:
                bad.append(t)
    finally:
        eng.reverse_dcf = original
        eng.reverse_dcf_ginzu = original_g
    check(len(bad) >= 5, "I1 goes red when P3-1 is reintroduced",
          f"caught only {len(bad)} tickers — the check may no longer be able to fire")

    # B6: read the surprise list by position instead of by date.
    #
    # 2026-08-11: this used to hunt the STORE for a list where rows[-1] is not the newest
    # quarter. After the ordering fix landed, `reconcile_earnings` normalises every list
    # on write, so all 21 came back oldest-first and the mutation had nothing left to
    # bite — the self-test reported "caught []" and went red. A guard that can only fire
    # while the bug is still in the data is not a guard on the CODE. It builds its own
    # newest-first input now, which is the shape Yahoo actually returns.
    newest_first = [{"quarter": "2026-06-30", "grade": "beat"},
                    {"quarter": "2026-03-31", "grade": "miss"},
                    {"quarter": "2025-12-31", "grade": "beat"}]
    original_latest = pead.latest
    pead.latest = lambda rows: (rows[-1] if rows else None)
    try:
        bad2 = []
        broke = (pead.latest(newest_first) or {}).get("quarter")
        if broke != "2026-06-30":
            bad2.append(f"positional read picked {broke}")
        for t, ff, v in ROWS:                    # and the real rows, if any still differ
            rows = ff.earnings_surprises or getattr(ff, "eps_surprises_backfill", None) or []
            qs = [r.get("quarter") for r in rows if isinstance(r, dict) and r.get("quarter")]
            if len(qs) >= 2 and (pead.latest(rows) or {}).get("quarter") != max(qs):
                bad2.append(t)
    finally:
        pead.latest = original_latest
    check((pead.latest(newest_first) or {}).get("quarter") == "2026-06-30",
          "and the real pead.latest reads a newest-first list correctly")
    check(len(bad2) >= 1, "I8 goes red when the ordering fault is reintroduced",
          f"caught {bad2} — expected at least the Yahoo-sourced names")

    # REV-1: a money field dropped out of the FX conversion list. The SBC of an IFRS
    # filer stayed in DKK and was divided by a USD market cap.
    from domain import contracts
    with open(os.path.join(ROOT, "pipeline", "normalize.py"), encoding="utf-8") as fh:
        norm = fh.read()
    check(contracts.unconverted_money(norm.replace('          "sbc",\n', '')) == ["sbc"],
          "the FX check goes red when a money field leaves the conversion list",
          str(contracts.unconverted_money(norm.replace('          "sbc",\n', ''))))

    # G2/G3: the scanner must see a comparison and a call-site argument, not only
    # division. Both were blind spots in the first version.
    import tempfile

    def _scan(src):
        p = tempfile.mktemp(suffix=".py")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(src)
        try:
            return contracts.scan_source(p)
        finally:
            os.unlink(p)

    check(bool(_scan("def g(f):\n    a=f.revenue_annuals\n    return f.revenue > a[1]\n")),
          "the scanner goes red on a cross-clock COMPARISON (G2)")
    check(bool(_scan("def g(f):\n    return reverse_dcf(1, 2, 3, rev_1y=f.revenue)\n")),
          "the scanner goes red on a cross-clock CALL ARGUMENT (G3)")
    check(bool(_scan("def g(f):\n    return f.revenue / f.eps_gaap\n")),
          "the scanner goes red on a cross-UNIT division (G1)")

    # PP1: a panel hook that leaks into a score must turn the check red
    from pipeline import fundamentals
    real = fundamentals.attach_panel

    def leaky(ff, val, block, universe, today):
        real(ff, val, block, universe, today)
        if val.P is not None and (val.peer_panel or {}).get("table"):
            val.P = round(val.P + 0.25, 2)            # the panel "nudges" the Price pillar
    leaked = _pp1_diffs(_pp1_run(leaky), _pp1_run(lambda *a, **k: None))
    check(bool(leaked), "PP1 goes red when the panel leaks into a pillar",
          "no difference detected")


if __name__ == "__main__":
    assert len(ROWS) >= 10, f"only {len(ROWS)} rows: the invariants prove nothing"
    print(f"running system invariants over {len(ROWS)} tickers\n")
    run_suite(globals(), "test_invariants OK - every cross-path identity holds")
