"""
The pre-buy checklist: is the business good, and does the price allow adding. Two separate
answers, never one combined verdict (the 2013-2025 test found that the price gate cancels
the business filter). Display only: it moves no fair value, rating or target.

Business: a wide moat, and two cash ratios above the median of the company's own industry
(domain/checklist_lines.py, rebuilt once a year, never tuned to the holdings' results).
Price: the same rule that stops the Targets table from adding (risk.portfolio.add_blocker).

Rules and evidence: Project docs backtest-2026-12-31-card-elements-rules and
audit-2027-01-01-checklist-inputs. Pure: no I/O.
"""
import dataclasses
import statistics

from domain import checklist_lines
from domain.facts import FinancialFacts
from domain.trend import year_before

FCF_MIN = 0.08           # both fixed lines: an industry with too few companies for a median
EARNINGS_QUALITY_MIN = 0.04
MIN_COMPANIES = 5
STRONG_FROM = 2          # passes out of three
PAST_CHANGES, MIN_CHANGES = 8, 6       # quarters a change is measured against
MIXED_CASH = "เงินสดของบริษัทรวมเงินฝากลูกค้า จึงใช้ FCF และเงินสดเทียบกำไรตัดสินไม่ได้"
_FIELDS = {f.name for f in dataclasses.fields(FinancialFacts)}


def _ratio(num, den):
    return num / den if num is not None and den and den > 0 else None


def _last_year_fcf(f):
    """(FCF after SBC / revenue, year end) of the newest fiscal year that files all its parts:
    a 20-F filer's interim reports can lack capex (NVO)."""
    legs = [dict(f.get(k) or []) for k in ("cfo_annuals_dated", "capex_annuals_dated", "revenue_annuals_dated")]
    sbc, last = dict(f.get("sbc_annuals_dated") or []), max(legs[2], default=None)
    if last is None or any(leg.get(last) is None for leg in legs):
        return None, None
    return _ratio(legs[0][last] - legs[1][last] - (sbc.get(last) or 0), legs[2][last]), last


def ratios(facts):
    """{fcf, fcf_year, earnings_quality}. fcf_year is set when the last twelve months cannot be
    read and the newest fiscal year stands in. Profit is core profit: a gain on investments
    brings no cash from customers."""
    from domain.engine.deep_v82 import core_net_income
    f = facts or {}
    cfo, capex = f.get("cfo"), f.get("capex")
    fcf, year = None, None
    if cfo is not None and capex is not None:
        fcf = _ratio(cfo - capex - (f.get("sbc") or 0), f.get("revenue"))
    elif cfo is not None:
        fcf, year = _last_year_fcf(f)
    ni = core_net_income(FinancialFacts(**{k: v for k, v in f.items() if k in _FIELDS}))[0] if f.get("ticker") else None
    return {"fcf": fcf, "fcf_year": year,
            "earnings_quality": _ratio(None if cfo is None or ni is None else cfo - ni, f.get("total_assets"))}


def lines(industry):
    """{fcf, earnings_quality, n, fixed}: the industry's medians, or the fixed pair."""
    row = checklist_lines.LINES.get(industry)
    if row and row[2] >= MIN_COMPANIES:
        return {"fcf": row[0], "earnings_quality": row[1], "n": row[2], "fixed": False}
    return {"fcf": FCF_MIN, "earnings_quality": EARNINGS_QUALITY_MIN, "n": row[2] if row else 0, "fixed": True}


def business(facts, result):
    """{level, passed, known, values, passes, lines, industry, why, fcf_year}. level is strong /
    middle / weak, or None when the missing values could change it. A financial firm has no
    level: the test left them out. So does a firm whose cash flow holds customers' deposits."""
    from sources.industries import industry_mix, is_financial
    f, km = facts or {}, (result or {}).get("key_metrics") or {}
    r, why = ratios(f), None
    if any(is_financial(i) for i in industry_mix(f.get("ticker")) or {}):
        r, why = {"fcf": None, "fcf_year": None, "earnings_quality": None}, MIXED_CASH
    v = {"moat": ((km.get("labels") or {}).get("moat") or {}).get("value"),
         "fcf": r["fcf"], "earnings_quality": r["earnings_quality"]}
    industry = f.get("damodaran_industry")
    line = lines(industry)
    passes = {"moat": None if v["moat"] is None else v["moat"] == "wide",
              **{k: None if v[k] is None else v[k] > line[k] for k in ("fcf", "earnings_quality")}}
    known = [p for p in passes.values() if p is not None]
    n, missing = sum(known), len(passes) - len(known)
    if (result or {}).get("company_type") == "financial":
        level, why = None, "ธนาคารและประกันไม่อยู่ในชุดทดสอบ จึงไม่ให้ระดับ"
    elif n >= STRONG_FROM:
        level = "strong"
    elif missing:
        level = None
    else:
        level = "middle" if n else "weak"
    return {"level": level, "passed": n, "known": len(known), "values": v, "passes": passes,
            "lines": line, "industry": industry, "why": why, "fcf_year": r["fcf_year"]}


def price_gate(result, net_upside_pct):
    """(gate, reason). ok = adding is not blocked; hold = may be held, not added to; expensive =
    rated SELL; unrated = no rating. The reason is Targets' own."""
    from domain.risk.portfolio import add_blocker
    r = result or {}
    rating = str(r.get("recommendation") or "")
    if rating.startswith("SELL"):
        return "expensive", None
    if not rating or rating == "NOT RATED":
        return "unrated", None
    u = net_upside_pct
    need = (r.get("uncertainty") or {}).get("add_min_mos")
    why = add_blocker({"rating": rating, "net_mos": u / (100 + u) if u is not None and u > -100 else None,
                       "add_min_mos": need})
    return ("hold", why) if why else ("ok", None)


def off_trend(quarters, growth=False):
    """How far the newest quarter's change on the year sits from the changes before it, in their
    standard deviations; None without MIN_CHANGES of them. `growth`: % change, else the
    difference."""
    q = {d: v for d, v in (quarters or {}).items() if v is not None}
    moves = []
    for d in sorted(q):
        before = year_before(d, q)
        if before is not None and not (growth and q[before] <= 0):
            moves.append((d, q[d] / q[before] - 1 if growth else q[d] - q[before]))
    past = [m for _, m in moves[:-1]][-PAST_CHANGES:]
    if len(past) < MIN_CHANGES or moves[-1][0] != max(q):
        return None
    sd = statistics.stdev(past)
    return round((moves[-1][1] - statistics.mean(past)) / sd, 2) if sd > 0 else None


def card(facts, result, net_upside_pct):
    """Everything the card's checklist shows."""
    f = facts or {}
    gate, reason = price_gate(result, net_upside_pct)
    return dict(business(f, result), gate=gate, gate_reason=reason,
                rev=off_trend(f.get("revenue_quarters"), growth=True), eps=off_trend(f.get("eps_quarters")))
