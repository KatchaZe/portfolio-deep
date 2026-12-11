"""Round K10 (2026-12-09): audit group A (user-approved) and the K9d verification notes.

E179 (F63): the effective tax rate on a pre-tax income near zero is blended toward 21%
     (weight 0 at <= 0.25% of revenue, 1 at >= 1%; and from 1 at a 50% rate to 0 at 60%).
E180 (F27): with a TTM EBIT <= 0 the card shows the TTM coverage (<= 0x) and a Thai
     warning; the DCF's Kd/WACC keep the coverage on the DCF's EBIT (E131).
E181 (F61): unfiled quarters are the filer's projected ends (its own quarter lengths).
E182 (F42): the non-ginzu reverse DCF runs to the FCFF DCF's target margin when it has one.
E183 (item 9): the store-folder import read retries a transient error twice.
E184 (K9d verify 1): the card's uncertainty line names the rating P cut on.
E185 (K9d verify 2): the strictest fallback includes Extreme.
E186 (F64): the young-DCF Price cap ramps in over band ratios 3x-4x.
"""
import copy
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from domain import one_time                               # noqa: E402
from domain import fiscal_quarter as fq                   # noqa: E402
from domain.facts import FinancialFacts, blended_tax_rate, DEFAULT_TAX_RATE   # noqa: E402
from domain.engine import deep_v82 as E                   # noqa: E402
from domain.engine import uncertainty as U                # noqa: E402
from tests._harness import check, run_suite                # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FIX10 = os.path.join(HERE, "fixtures", "round_k10")
FIELDS = set(FinancialFacts.__dataclass_fields__)


def _facts10(t, normalize=True, **over):
    d = json.load(open(os.path.join(FIX10, t + ".json")))
    d.update(over)
    ff = FinancialFacts(**{k: v for k, v in d.items() if k in FIELDS})
    ff.flags = []
    if normalize:
        one_time.normalize_operating_income(ff)
    return ff


def _value10(t, normalize=True, **over):
    f = _facts10(t, normalize, **over)
    return E.DeepV82Engine().evaluate(f, rf=0.045), f


# --- E179: tax rate on a near-zero pre-tax base -------------------------------------------
def test_E179_blend_band():
    rev = 100.0
    check(blended_tax_rate(0.12, 0.07, rev) == (DEFAULT_TAX_RATE, 0.0),
          "MOH-like: pre-tax 0.12% of revenue at 58% -> 21%, weight 0", str(blended_tax_rate(0.12, 0.07, rev)))
    r, w = blended_tax_rate(2.0, 0.5, rev)
    check(abs(r - 0.25) < 1e-12 and w == 1.0, "pre-tax 2% of revenue at 25%: the filed rate", f"{r} {w}")
    r, w = blended_tax_rate(0.625, 0.125, rev)          # 0.625% of revenue: halfway, 20% rate
    check(abs(w - 0.5) < 1e-9 and abs(r - (0.5 * 0.2 + 0.5 * 0.21)) < 1e-12, "halfway in the band: half each",
          f"{r} {w}")
    check(blended_tax_rate(-1.0, 0.1, rev) == (DEFAULT_TAX_RATE, 0.0), "a loss: 21%")
    check(blended_tax_rate(10.0, 5.5, rev) == (0.5, 1.0), "55% filed: used at the 50% ceiling (K10b E187)")
    check(blended_tax_rate(10.0, 8.0, rev) == (0.5, 1.0), "80% filed: still 50%, never back to 21%")
    check(blended_tax_rate(10.0, 2.0, None) == (0.2, 1.0), "no revenue: the base ramp is skipped")


def test_E179_continuous_across_zero():
    rev = 1000.0
    for tax in (0.07, 0.3, 2.0, 5.0, 20.0, -0.5):
        prev, worst = None, 0.0
        for i in range(-2000, 8001):
            p = i * 0.01                                 # -2% .. +8% of revenue in 0.001% steps
            r, _ = blended_tax_rate(p, tax, rev)
            if prev is not None:
                worst = max(worst, abs(r - prev))
            prev = r
        check(worst < 0.01, f"tax {tax}: no jump in the rate as pre-tax income crosses 0, the band and 60%",
              f"largest step {worst:.4f}")


def test_E187_used_rate_non_decreasing_in_the_filed_rate():
    rev = 1000.0
    for base in (-0.02, 0.0, 0.002, 0.004, 0.006, 0.01, 0.03, 0.08):
        p = base * rev
        prev = None
        for i in range(0, 1001):
            r = i / 1000                                   # filed 0% .. 100%
            used, _ = blended_tax_rate(p, r * p, rev)
            if prev is not None:
                check(used >= prev - 1e-12, f"base {base:.1%}: filed {r:.1%} -> used {used:.4f} not below {prev:.4f}")
            prev = used
        top, _ = blended_tax_rate(p, 0.7 * p, rev)
        check(top <= 0.5 + 1e-12, f"base {base:.1%}: used rate never above 50%", str(top))


def test_E187_elv_fv_non_increasing_in_the_filed_rate():
    from tests.test_round_k9b import _facts
    f0 = _facts("ELV")
    add = f0.one_time_addback or 0.0
    from domain.one_time import ADDBACK_TAX_RATE
    ib = f0.income_before_tax + add
    prev = None
    for r in (0.40, 0.45, 0.50, 0.52, 0.55, 0.58, 0.60, 0.62, 0.70):
        f = _facts("ELV", tax_expense=r * ib - add * ADDBACK_TAX_RATE)
        v = E.DeepV82Engine().evaluate(f, rf=0.045)
        if prev is not None:
            check(v.anchor_value <= prev[0] + 1e-6 and E._RECO_RANK.get(v.recommendation, 0) <= E._RECO_RANK.get(prev[1], 0),
                  f"ELV filed {r:.0%}: FV {v.anchor_value} and {v.recommendation} not above the lower rate's {prev}")
        prev = (v.anchor_value, v.recommendation)


def test_E179_moh_add_back_no_longer_lowers_fv():
    v, f = _value10("MOH")
    n, g = _value10("MOH", normalize=False)
    check(abs(f.tax_rate - 0.21) < 1e-9, "MOH: 21% on +$0.052B pre-tax (was 58.2%)", str(f.tax_rate))
    check(f.one_time_addback > 0 and v.anchor_value >= n.anchor_value,
          "MOH: FV with the impairment add-back is not below FV without it",
          f"{v.anchor_value} vs {n.anchor_value}")
    check(abs(v.anchor_value - 569.28) < 0.05, "MOH FV $569.28 (was $544.91)", str(v.anchor_value))


def test_E179_flag_names_the_near_zero_base():
    from pipeline import validate
    f = _facts10("MOH")
    f.flags = []
    try:
        validate.validate(f)
    except Exception:
        pass
    check(any("too close to 0" in x for x in f.flags) and not any("no usable filing data" in x for x in f.flags),
          "MOH: the flag says the base is near 0, not that the data is missing", str([x for x in f.flags if "tax" in x]))


# --- E180: coverage on a TTM loss ----------------------------------------------------------
def test_E180_cost_negative_ttm_shows_the_actual_coverage():
    from tests.test_round_k3 import _dip
    c = _dip("COST", -0.02)
    km = c.key_metrics
    check(km["kd_coverage_x"] > 5, "COST -2%: Kd/WACC still read the DCF's normal (E131)", str(km["kd_coverage_x"]))
    check(km["kd_coverage_shown_x"] is not None and km["kd_coverage_shown_x"] <= 0
          and km["kd_coverage_shown_x"] == km["kd_coverage_ttm_x"],
          "the card shows the TTM coverage (<= 0x)", f"{km['kd_coverage_shown_x']} {km['kd_coverage_ttm_x']}")
    check(km["kd_coverage_warn"] and "ความสามารถชำระดอกเบี้ยจริงวันนี้ต่ำ" in km["kd_coverage_warn"], "with a Thai warning",
          str(km["kd_coverage_warn"]))
    from tests.test_round_k2 import _value, _facts
    a = _value("ABBV")
    k = a.key_metrics
    check(k["kd_coverage_shown_x"] == min(k["kd_coverage_x"], k["kd_coverage_ttm_x"]) and not k["kd_coverage_warn"],
          "ABBV: the lower of TTM and DCF coverage, no warning", f"{k['kd_coverage_shown_x']} {k['kd_coverage_ttm_x']}")


def test_E190_coverage_warns_below_1_5x_and_does_not_jump():
    from tests.test_round_k2 import _value, _facts
    ax = _value("AXON").key_metrics
    check(ax["kd_coverage_ttm_x"] is not None and ax["kd_coverage_ttm_x"] < 1.5 and ax["kd_coverage_warn"]
          and ax["kd_coverage_shown_x"] == ax["kd_coverage_ttm_x"],
          "AXON TTM 0.6x warns and shows 0.6x (was 3.0x, no warning)", f"{ax['kd_coverage_ttm_x']} {ax['kd_coverage_shown_x']}")
    f = _facts("COST")
    ie = f.interest_expense
    prev = None
    for ebit_x in (-0.5, -0.01, 0.0, 0.01, 0.5, 1.0, 1.49, 1.5, 2.0, 5.0, 50.0, 200.0):
        k = _value("COST", operating_income=ebit_x * ie).key_metrics
        if ebit_x == 0.0:
            check(k["kd_coverage_warn"] and k["kd_coverage_shown_x"] == 0.0, "EBIT == 0: 0x with the warning",
                  f"{k['kd_coverage_shown_x']} {bool(k['kd_coverage_warn'])}")
        check(bool(k["kd_coverage_warn"]) == (ebit_x < 1.5), f"TTM {ebit_x}x: warning only below 1.5x")
        if prev is not None:
            check(k["kd_coverage_shown_x"] >= prev and k["kd_coverage_shown_x"] - prev <= (ebit_x - pe) + 0.02,
                  f"TTM {pe}x -> {ebit_x}x: shown {prev} -> {k['kd_coverage_shown_x']} rises no faster than the TTM (no 0x -> 131x jump)")
        prev, pe = k["kd_coverage_shown_x"], ebit_x


def _node(prog):
    node = shutil.which("node")
    if not node:
        return None
    from tests.frontend_source import frontend_files
    shipped = {os.path.basename(p): p for p in frontend_files()}
    js = ["globalThis.window=globalThis;globalThis.document={addEventListener(){},getElementById(){return null},"
          "querySelectorAll(){return []},querySelector(){return null}};globalThis.localStorage={getItem(){return null},setItem(){}};"]
    for m in ("format.js", "card_signals.js", "card_value.js", "card_drawer.js", "card_peer.js", "card.js"):
        js.append(open(shipped[m], encoding="utf-8").read())
    js.append(prog)
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write("\n".join(js))
        path = fh.name
    try:
        r = subprocess.run([node, path], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr[-1500:]
        return json.loads(r.stdout)
    finally:
        os.unlink(path)


def test_E180_drawer_renders_the_warning():
    from tests.test_round_k3 import _dip
    km = _dip("COST", -0.02).key_metrics
    rows = [{"key_metrics": km, "subscores": {}, "pillars": {}}, {"key_metrics": dict(km, kd_coverage_warn=None,
             kd_coverage_shown_x=km["kd_coverage_x"]), "subscores": {}, "pillars": {}}]
    out = _node("const R=%s;console.log(JSON.stringify(R.map(x=>deepDrawer(x))));" % json.dumps(rows))
    if out is None:
        print("SKIP node not available")
        return
    check("ชำระดอกเบี้ยจริงวันนี้ต่ำ" in out[0] and "⚠" in out[0], "drawer: Coverage chip with ⚠ and the Thai warning")
    check("ชำระดอกเบี้ยจริงวันนี้ต่ำ" not in out[1] and ("%.1f×" % km["kd_coverage_x"]) in out[1],
          "no warning on a positive TTM; the chip shows the DCF coverage")


# --- E181: quarter ends from the filer's own calendar ---------------------------------------
def _eps(pairs):
    return [{"quarter": d, "eps_actual": a, "eps_estimate": 1.0, "surprise_pct": 0.0, "grade": "meet"} for d, a in pairs]


def _q(out):
    return [(r["quarter"], r["eps_actual"]) for r in out]


LLY2 = ["2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]
COST7 = ["2024-11-24", "2025-02-16", "2025-05-11", "2025-08-31", "2025-11-23", "2026-02-15", "2026-05-10"]
NVDA6 = ["2025-04-27", "2025-07-27", "2025-10-26", "2026-01-25", "2026-04-26", "2026-07-26"]
MU5 = ["2025-05-29", "2025-08-28", "2025-11-27", "2026-02-26", "2026-05-28"]
UNH5 = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]


def test_E181_lly_two_unfiled_quarters():
    out = fq.align(_eps([("2026-06-30", 1.0), ("2026-09-30", 2.0), ("2026-12-31", 3.0)]), LLY2, report_dated=False)
    check(_q(out) == [("2026-06-30", 1.0), ("2026-09-30", 2.0), ("2026-12-31", 3.0)],
          "LLY SEC to 06-30, Finnhub 09-30 and 12-31: both stay (12-31 was moved to 09-29)", str(_q(out)))
    labs = fq.quarter_labels([r["quarter"] for r in out], ["2025-12-31"])
    check(sorted(labs.values()) == ["Q2'26", "Q3'26", "Q4'26"], "three labels, no second Q3", str(labs))
    fmp = fq.align(_eps([("2026-08-01", 1.0), ("2026-10-30", 2.0), ("2027-02-05", 3.0)]), LLY2)
    check(_q(fmp) == [("2026-06-30", 1.0), ("2026-09-30", 2.0), ("2026-12-31", 3.0)],
          "LLY FMP report dates: 06-30, 09-30, 12-31 (were 09-29, 12-29)", str(_q(fmp)))


def test_E181_cost_sixteen_week_q4():
    check([d.isoformat() for d in fq.projected_ends([fq._d(x) for x in COST7], 4)] ==
          ["2026-08-30", "2026-11-22", "2027-02-14", "2027-05-09"], "COST projected 12/12/12/16-week ends")
    fmp = fq.align(_eps([("2026-05-28", 1.0), ("2026-09-24", 2.0), ("2026-12-11", 3.0)]), COST7)
    check(_q(fmp) == [("2026-05-10", 1.0), ("2026-08-30", 2.0), ("2026-11-22", 3.0)],
          "COST FMP: Q4 on 08-30 (was 05-10 + 91 = 08-09)", str(_q(fmp)))
    y = fq.align(_eps([("2026-05-10", 1.0), ("2026-08-30", 2.0)]), COST7, report_dated=False)
    check(_q(y) == [("2026-05-10", 1.0), ("2026-08-30", 2.0)], "COST Yahoo period end 08-30 stays", str(_q(y)))


def test_E181_nvda_mu_calendar():
    n = fq.align(_eps([("2026-08-27", 1.0), ("2026-11-19", 2.0)]), NVDA6)
    check(_q(n) == [("2026-07-26", 1.0), ("2026-10-25", 2.0)], "NVDA FMP -> 07-26, 10-25", str(_q(n)))
    m = fq.align(_eps([("2026-06-25", 1.0), ("2026-09-23", 2.0)]), MU5)
    check(_q(m) == [("2026-05-28", 1.0), ("2026-08-27", 2.0)], "MU FMP -> 05-28, 08-27 (53-week drift <= 7 days)", str(_q(m)))
    u = fq.align(_eps([("2026-07-15", 1.0), ("2026-10-14", 2.0), ("2027-01-20", 3.0)]), UNH5)
    check(_q(u) == [("2026-06-30", 1.0), ("2026-09-30", 2.0), ("2026-12-31", 3.0)],
          "calendar filer (UNH): next ends are calendar quarter ends", str(_q(u)))
    o = fq.align(_eps([("2026-12-10", 1.0), ("2027-03-12", 2.0)]), ["2025-11-30", "2026-02-28", "2026-05-31", "2026-08-31"])
    check(_q(o) == [("2026-11-30", 1.0), ("2027-02-28", 2.0)], "month-end filer (ORCL, May year): 11-30, 02-28", str(_q(o)))
    again = fq.align(u, UNH5)
    check(_q(again) == _q(u), "idempotent")


AAPL23 = ["2021-09-25", "2021-12-25", "2022-03-26", "2022-06-25", "2022-09-24", "2022-12-31", "2023-04-01",
          "2023-07-01", "2023-09-30", "2023-12-30"]


def test_E189_after_a_53_week_year():
    ends = AAPL23
    fmp = fq.align(_eps([("2024-05-02", 1.0), ("2024-08-01", 2.0)]), ends)
    y = fq.align(_eps([("2024-03-30", 1.0), ("2024-06-29", 2.0)]), ends, report_dated=False)
    check(_q(fmp) == [("2024-03-30", 1.0), ("2024-06-29", 2.0)],
          "AAPL after FY23 (14-week Q1): FMP 05-02 -> 03-30, two unfiled 08-01 -> 06-29 (K10: 04-03 / 07-03)", str(_q(fmp)))
    check([r["quarter"] for r in y] == [r["quarter"] for r in fmp], "paired with the Yahoo period-end rows", str(_q(y)))
    p = fq.projected_ends([fq._d(x) for x in ends[:-1]], 2)
    check([d.isoformat() for d in p] == ["2023-12-30", "2024-03-30"],
          "projecting FY24 Q1 from the 14-week FY23 Q1: the extra week is dropped", str(p))
    p = fq.projected_ends([fq._d(x) for x in ends[4:9]], 1)
    check(p[0].isoformat() == "2023-12-30", "one year of history: the 98-day Q1 counts as 91", str(p))


def test_E181_min_report_lag_pinned():
    out = fq.align(_eps([("2026-10-05", 1.0)]), LLY2)
    check(fq.MIN_REPORT_LAG == 10 and _q(out) == [("2026-06-30", 1.0)],
          "a release 5 days after a projected end (09-30) reports the quarter before it", str(_q(out)))
    out = fq.align(_eps([("2026-10-12", 1.0)]), LLY2)
    check(_q(out) == [("2026-09-30", 1.0)], "12 days after it: that projected quarter", str(_q(out)))


def test_E181_eps_rev_mgn_pair():
    from pipeline import rows
    ends = COST7[-5:]
    q = {d: 60e9 for d in ends}
    eps = [{"quarter": r, "eps_actual": 4.0, "eps_estimate": 3.9, "surprise_pct": 2.5, "grade": "beat"}
           for r in ("2025-12-11", "2026-03-05", "2026-05-28", "2026-09-24")]
    rs = [{"quarter": r, "rev_actual": 1, "rev_estimate": 1, "surprise_pct": 0.0, "grade": "meet"}
          for r in ("2026-03-05", "2026-05-28", "2026-09-24")]
    f = {"price": 900.0, "flags": [], "provenance": {}, "revenue_quarters": q, "operating_income_quarters": {d: 2e9 for d in ends},
         "eps_quarters": {d: 4.0 for d in ends}, "earnings_surprises": eps,
         "revenue_annuals_dated": [["2025-08-31", 270e9]]}
    r = rows.valuation_row("COST", f, {}, {}, {}, today="2026-12-07", rev_surprises=rs, has_new_schema=True, fmp_on=False)
    e = [x["quarter"] for x in r["earnings_surprises"]]
    v = [x["quarter"] for x in r["rev_surprises"]]
    check(e[-1] == v[-1] == "2026-08-30", "EPS and REV Q4 on the same 16-week end", f"{e} {v}")
    labs = r["quarter_labels"]
    check(len(set(labs.values())) == len(labs), "one label per date", str(labs))
    mg = [x["quarter"] for x in (r["margin_trend"] or [])]
    check(all(labs.get(d) for d in e + v + mg), "every EPS / REV / MGN date has its label", str(labs))


# --- E182: the reverse DCF of a loss-making firm ---------------------------------------------
def test_E182_hog_reverse_dcf_reads_the_dcf_margin():
    from tests.test_round_k5 import _facts as f5
    f = f5("HOG")
    v = E.DeepV82Engine().evaluate(f, rf=0.045)
    km = v.key_metrics
    check(abs(km["terminal_margin_pct"] - km["dcf_margin_target_pct"]) < 0.051 and km["terminal_margin_anchored"],
          "HOG: the reverse DCF runs to the DCF's 13.5% (was a generic 25%)",
          f"{km['terminal_margin_pct']} vs {km['dcf_margin_target_pct']}")
    check(not any("generic assumption" in x for x in f.flags), "no generic-margin flag")
    real = E._dcf_inputs
    E._dcf_inputs = lambda *a, **k: None
    try:
        g = f5("HOG")
        w = E.DeepV82Engine().evaluate(g, rf=0.045)
    finally:
        E._dcf_inputs = real
    check(w.key_metrics["terminal_margin_pct"] == 25.0 and any("RevDCF verdict approximate" in x for x in g.flags),
          "no DCF target: the generic 25% with its flag", str(w.key_metrics["terminal_margin_pct"]))


# --- E183: the store-folder read retries a transient error -----------------------------------
def test_E183_E188_import_read_retries_fast_errors_only():
    from tests.test_round_k7 import FakeDrive, _with_drive, PORTFOLIO, IMPORT
    from sources import gdrive_store as g
    import httplib2
    from googleapiclient.errors import HttpError
    now = [0.0]
    slept = []

    def fake_sleep(x):
        slept.append(x)
        now[0] += x
    keep = (g._sleep, g._clock)
    g._sleep, g._clock = fake_sleep, (lambda: now[0])

    def flaky(drive, side, errs, cost=0.1):
        svc = getattr(drive, side)
        real = svc.files

        def files():
            F = real()
            lst = F.list

            def wrapped(*a, **k):
                now[0] += cost
                if errs:
                    e = errs.pop(0)

                    class R:
                        def execute(self):
                            raise e
                    return R()
                return lst(*a, **k)
            F.list = wrapped
            return F
        svc.files = files
        return drive

    def http(code, reason):
        body = b'{"error": {"code": %d, "message": "%s", "errors": [{"reason": "%s"}]}}' % (
            code, reason.encode(), reason.encode())
        return HttpError(httplib2.Response({"status": code}), body)

    def run(side, errs, cost=0.1):
        slept.clear()
        now[0] = 0.0
        d = flaky(FakeDrive([PORTFOLIO, IMPORT]), side, list(errs), cost)
        return _with_drive(d, lambda: g.read_store_folder_json("consensus_import.json"))
    try:
        # K10c E194: a timeout in the folder lookup (store side) is retried once; on the read it is not
        doc, status, why = run("reader", [socket.timeout("The read operation timed out")], cost=15.0)
        check(status == "error" and slept == [] and "timed out" in why and "attempts" not in why,
              "a timeout is not retried (it already took the 30 s socket timeout)", f"{status} {why} {slept}")
        doc, status, why = run("reader", [RuntimeError("socket timed out")])
        check(status == "error" and slept == [], "a timeout named only in the text is not retried either", f"{why} {slept}")
        doc, status, why = run("reader", [ConnectionError("Connection timed out")])
        check(status == "error" and slept == [], "a connection error that timed out is not retried", f"{why} {slept}")
        doc, status, why = run("store", [ConnectionResetError("Connection reset by peer")])
        check(status == "ok" and doc is not None and slept == [2.0], "a fast connection reset is retried, then reads",
              f"{status} {why} {slept}")
        doc, status, why = run("reader", [http(403, "userRateLimitExceeded")])
        check(status == "ok" and slept == [2.0], "a Drive 403 userRateLimitExceeded is retried", f"{status} {why} {slept}")
        doc, status, why = run("reader", [http(403, "rateLimitExceeded")])
        check(status == "ok" and slept == [2.0], "a Drive 403 rateLimitExceeded is retried", f"{status} {why} {slept}")
        doc, status, why = run("reader", [http(403, "forbidden")])
        check(status != "ok" and slept == [], "a 403 forbidden is not retried", f"{status} {why} {slept}")
        for code, retried in ((429, True), (503, True), (404, False)):
            doc, status, why = run("reader", [http(code, "x")])
            check((status == "ok") == retried and bool(slept) == retried,
                  f"HTTP {code}: {'retried' if retried else 'not retried'}", f"{status} {why} {slept}")
        doc, status, why = run("store", [ConnectionResetError("Connection reset by peer")] * 5)
        check(status == "error" and "Connection reset by peer" in why and "3 attempts" in why and slept == [2.0, 5.0],
              "every fast attempt fails: 3 attempts, the detail names the last error", f"{status} {why} {slept}")
        doc, status, why = run("store", [ConnectionResetError("reset")] * 5, cost=19.0)
        check(now[0] <= g.READ_DEADLINE_S + 1e-9 and slept == [2.0],
              "deadline: 19 s attempts stop before 45 s (one retry only)", f"total {now[0]} {slept}")
        doc, status, why = run("store", [ConnectionResetError("reset")] * 5, cost=21.0)
        check(slept == [2.0] and now[0] <= g.READ_DEADLINE_S + 1e-9,
              "K10c: 21 s attempts get one retry and stop inside the 45 s deadline", f"total {now[0]} {slept}")
    finally:
        g._sleep, g._clock = keep


# --- E184: the uncertainty line names the rating P cut on ------------------------------------
def test_E184_pfe_uncertainty_line_render():
    from tests.test_round_k9b import _ev, _memory, NOCONS
    from tests.test_round_k9c import _pcard
    from pipeline import rows
    mem = _memory("PFE")
    cases = [("cons", {}), ("mem rated", dict(fv_consensus_last=mem, **NOCONS)),
             ("mem unrated", dict(fv_consensus_last={k: v for k, v in mem.items() if k != "unc_rating"}, **NOCONS))]
    out = []
    for lab, over in cases:
        v, f = _ev("PFE", 1.0, **over)
        row = rows.valuation_row("PFE", f.to_dict(), v.to_dict(), {}, None, rev_surprises=None,
                                 has_new_schema=True, fmp_on=False)
        row["uncertainty"] = v.uncertainty
        out.append(row)
    hist_unrated = copy.deepcopy(out[1])
    hist_unrated["uncertainty"]["rating"] = "Unrated"
    out.append(hist_unrated)
    html = _pcard(out)
    if html is None:
        print("SKIP node not available")
        return
    import re
    import html as H
    lines = [H.unescape((re.search(r"ความไม่แน่นอน[^<]*", h) or [""])[0]) for h in html]
    check(lines[0].startswith("ความไม่แน่นอน Medium · ต้องการ MoS ≥ 10%"), "consensus: Medium, 10%", lines[0])
    check(lines[1].startswith("ความไม่แน่นอน Medium · ต้องการ MoS ≥ 10%") and "FV ที่จำไว้ 2026-11-19" in lines[1]
          and "โมเดลประวัติ High" in lines[1], "record rated Medium: Medium (was High), its source named", lines[1])
    check("เกณฑ์เข้มที่สุด · ต้องการ MoS ≥ 40%" in lines[2] and "ไม่มีระดับบันทึกไว้" in lines[2],
          "record without a rating: the strictest edges, said so", lines[2])
    check(lines[3].startswith("ความไม่แน่นอน Medium · ต้องการ MoS ≥ 10%"), "history Unrated: still shown", lines[3])


def test_E191_history_unrated_uncertainty_line_render():
    """The history model rated Unrated with a record in force: the line still shows the record's rating
    (rated record) or the strictest edges (no rating), never hidden."""
    from tests.test_round_k9b import _ev, _memory, NOCONS
    from tests.test_round_k9c import _pcard
    from pipeline import rows
    import re
    import html as H
    mem = _memory("PFE")
    out = []
    for rec in (mem, {k: v for k, v in mem.items() if k != "unc_rating"}):
        v, f = _ev("PFE", 1.0, fv_consensus_last=rec, **NOCONS)
        row = rows.valuation_row("PFE", f.to_dict(), v.to_dict(), {}, None, rev_surprises=None,
                                 has_new_schema=True, fmp_on=False)
        u = dict(v.uncertainty)
        u["rating"] = "Unrated"
        row["uncertainty"] = u
        out.append(row)
    html = _pcard(out)
    if html is None:
        print("SKIP node not available")
        return
    lines = [H.unescape((re.search(r"ความไม่แน่นอน[^<]*", h) or [""])[0]) for h in html]
    check(lines[0].startswith("ความไม่แน่นอน Medium · ต้องการ MoS ≥ 10%") and "โมเดลประวัติ Unrated" in lines[0],
          "history Unrated, record Medium: shown, Medium", lines[0])
    check("เกณฑ์เข้มที่สุด · ต้องการ MoS ≥ 40%" in lines[1] and "โมเดลประวัติ Unrated" in lines[1],
          "history Unrated, record without a rating: the strictest edges", lines[1])


# --- E185: the strictest fallback includes Extreme -------------------------------------------
def test_E185_strictest_includes_extreme():
    fb = E._memory_p_bands({}, None)
    check(fb == (0.75, 0.40, -0.05, -0.25), "fallback = edge-wise max over Low..Extreme", str(fb))
    for m in (0.25, 0.27, 0.30):
        for adj in (0.0, 0.5, -0.5):
            pe = E._r_price(100.0, 100.0 * (1 - m), [], fcf_adj=adj, fcf_note="x" if adj else None,
                            uncertainty={"rating": "Extreme"})
            pf = E._r_price(100.0, 100.0 * (1 - m), [], fcf_adj=adj, fcf_note="x" if adj else None,
                            uncertainty={"rating": "Extreme"}, bands=fb)
            check(pf <= pe, f"MoS {m:.0%} adj {adj}: fallback P {pf} <= Extreme P {pe}")


def test_E185_extreme_name_with_an_unrated_old_record():
    from tests.test_round_k9b import _ev, NOCONS, _rec
    real = E.uncertainty_mod.assess

    def extreme(*a, **k):
        u = real(*a, **k)
        if isinstance(u, dict):
            u["rating"] = "Extreme"
        return u
    E.uncertainty_mod.assess = extreme
    try:
        v0, f0 = _ev("PFE", 1.0)
        fv = v0.anchor_value
        for m in (0.25, 0.27, 0.29):
            mult = fv * (1 - m) / f0.price
            c, _ = _ev("PFE", mult)
            r, _ = _ev("PFE", mult, fv_consensus_last=_rec(fv, shares=f0.shares_diluted), **NOCONS)
            check((c.uncertainty or {}).get("rating") == "Extreme" and r.P <= c.P,
                  f"Extreme PFE at MoS {m:.0%}: P without consensus {r.P} <= with {c.P}")
    finally:
        E.uncertainty_mod.assess = real


# --- E186: the young-DCF Price cap is continuous ----------------------------------------------
def test_E186_hims_no_jump_and_monotone():
    base = _facts10("HIMS").price
    prev = None
    worst = 0.0
    for i in range(50, 151, 2):
        v, f = _value10("HIMS", price=base * i / 100)
        check(v.recommendation == "NOT RATED", f"HIMS x{i/100:.2f} stays NOT RATED", v.recommendation)
        if prev is not None:
            check(v.P <= prev + 1e-9, f"HIMS x{i/100:.2f}: P {v.P} not above P {prev} at the lower price")
            worst = max(worst, prev - v.P)
        prev = v.P
    check(worst < 0.5, "no step of 2 points where the chip switches on (was 4.5 -> 2.5)", f"largest drop {worst:.2f}")
    v, _ = _value10("HIMS")
    check((v.young_dcf or {}).get("uncertain_w") is not None and 2.5 < v.P < 4.5,
          "HIMS x1.00 (band 3.94x): P between neutral and the uncapped 4.5", str(v.P))


def test_E186_hims_without_consensus_not_above_with():
    from tests.test_round_k9b import NOCONS
    from pipeline import lastgood as LG
    import datetime as dt
    from types import SimpleNamespace as NS
    for m in (0.5, 0.7, 1.0):
        base = _facts10("HIMS").price
        on, f = _value10("HIMS", price=base * m)
        real = LG.remember_block_reason
        LG.remember_block_reason = lambda ff, val: None
        try:
            g = _facts10("HIMS", price=base * m)
            g.consensus_as_of = "2026-11-19"
            rec = LG.remember_consensus_fv(g, on, dt.date(2026, 11, 20))
        finally:
            LG.remember_block_reason = real
        check(rec and rec.get("young_unc_w") is not None, f"x{m}: the record stores the young cap weight", str(rec))
        off, _ = _value10("HIMS", price=base * m, fv_consensus_last=rec, **NOCONS)
        check(off.P <= on.P + 1e-9, f"HIMS x{m}: P without consensus {off.P} <= with {on.P} (same scored FV)")
        old = {k: v for k, v in rec.items() if k not in ("young_unc_w", "unc_rating")}
        o2, _ = _value10("HIMS", price=base * m, fv_consensus_last=old, **NOCONS)
        check(o2.P <= min(on.P, off.P) + 1e-9 and o2.P <= 2.5 + 1e-9,
              f"HIMS x{m}: a pre-K10 record (no weight) caps at neutral: {o2.P}")


if __name__ == "__main__":
    run_suite(globals(), "ALL ROUND K10 TESTS PASSED")
