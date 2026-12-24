"""FCFF DCF — the primary intrinsic value for an operating company (Damodaran's
simple Ginzu: revenue growth, operating margin, sales-to-capital, cost of capital).

    revenue_t   = revenue_{t-1} x (1 + g_t)       g: growth_path year by year when given
                                                  (consensus years), else g_high for
                                                  years 1-5; then a straight line down
                                                  to g_stable by year 10
    margin_t    today's margin for `margin_hold` years, then to the target margin over
                `margin_years`
    tax_t       effective rate for years 1-5, then a straight line to the marginal rate
    NOPAT_t     = revenue_t x margin_t x (1 - tax_t)
    reinvest_t  = (revenue_t - revenue_{t-1}) / sales_to_capital   (floored at 0 when
                  release_capital is False: a cyclical's way back to trend)
    FCFF_t      = NOPAT_t - reinvest_t
    discount    WACC for years 1-5, then a straight line to the stable-phase WACC
    terminal    NOPAT_11 x (1 - g_stable / ROIC_stable) / (WACC_stable - g_stable)
    equity      = PV(FCFF) + PV(terminal) + cash + non-operating investments (cross
                  holdings at book: their income is not in the operating FCFF)
                  - debt (leases included)
                  - minority interest (book; the consolidated FCFF is partly theirs)
    per share   = equity / diluted shares

The margin is the reported operating margin, so stock-based compensation is already an
expense; the share count is today's diluted count and is NOT grown again (that would
charge SBC twice). Pure: no I/O.
"""
from typing import Optional

HIGH_YEARS, TOTAL_YEARS = 5, 10


def _lerp(a, b, frac):
    return a + (b - a) * frac


def value(*, revenue, margin_now, margin_target, g_high, g_stable, sales_to_capital,
          tax_now, tax_marginal, wacc, wacc_stable, roic_stable, cash, debt, shares,
          minority_interest=0.0, nonoperating_assets=0.0,
          margin_years=5, growth_path=None, fade_start_cap=None,
          high_years=HIGH_YEARS, total_years=TOTAL_YEARS, release_capital=True,
          margin_hold=0, acq_reinvest_rate=0.0) -> Optional[dict]:
    """Per-share value and the projection behind it, or None when the inputs cannot
    support a DCF (no revenue, no shares, or a stable WACC at or below g).
    `high_years` / `total_years` set how long the firm earns above its stable state
    (the competitive advantage period); the defaults are 5 + 5. `release_capital`
    False floors reinvestment at zero: a cyclical whose revenue falls back to its trend
    keeps its plants, so the fall is not paid out as cash. `margin_hold` keeps today's
    margin for that many years before it starts to revert (a cyclical's consensus years).
    `acq_reinvest_rate` (E5, the acquirer story) is acquisition spend as a share of
    revenue, reinvested every year and in the terminal year beside the organic need."""
    if not revenue or revenue <= 0 or not shares or shares <= 0:
        return None
    if margin_now is None or margin_target is None or sales_to_capital is None or sales_to_capital <= 0:
        return None
    if wacc_stable <= g_stable or wacc <= 0 or not roic_stable or roic_stable <= 0:
        return None
    explicit = list(growth_path or [])[:total_years - 1] or [g_high] * high_years
    # the fade to g_stable starts from the last explicit year, at most `fade_start_cap`:
    # consensus years are taken as given, the years extrapolated past them are not
    fade_from = (min(explicit[-1], fade_start_cap) if fade_start_cap is not None
                 else explicit[-1])
    rows, pv_sum, disc = [], 0.0, 1.0
    rev_prev = revenue
    for t in range(1, total_years + 1):
        k = len(explicit)
        g = explicit[t - 1] if t <= k else _lerp(fade_from, g_stable, (t - k) / (total_years - k))
        rev = rev_prev * (1 + g)
        m = (_lerp(margin_now, margin_target, min(1.0, max(0, t - margin_hold) / margin_years))
             if margin_years else margin_target)
        fade = (t - high_years) / (total_years - high_years)
        tax = tax_now if t <= high_years else _lerp(tax_now, tax_marginal, fade)
        r = wacc if t <= high_years else _lerp(wacc, wacc_stable, fade)
        ebit = rev * m
        nopat = ebit * (1 - tax) if ebit > 0 else ebit       # no tax on an operating loss
        reinvest = (rev - rev_prev) / sales_to_capital
        if not release_capital:
            reinvest = max(0.0, reinvest)
        reinvest += rev * (acq_reinvest_rate or 0.0)
        fcff = nopat - reinvest
        disc *= (1 + r)
        pv = fcff / disc
        pv_sum += pv
        rows.append({"year": t, "growth": round(g, 4), "revenue": round(rev, 0), "margin": round(m, 4),
                     "tax": round(tax, 4), "nopat": round(nopat, 0), "reinvestment": round(reinvest, 0),
                     "fcff": round(fcff, 0), "wacc": round(r, 4), "pv": round(pv, 0)})
        rev_prev = rev
    rev_t1 = rev_prev * (1 + g_stable)
    nopat_t1 = rev_t1 * margin_target * (1 - tax_marginal)
    reinvest_rate = min(0.9, max(0.0, g_stable / roic_stable))
    tv = (nopat_t1 * (1 - reinvest_rate) - rev_t1 * (acq_reinvest_rate or 0.0)) / (wacc_stable - g_stable)
    pv_tv = tv / disc
    firm = pv_sum + pv_tv
    equity = (firm + (cash or 0.0) + (nonoperating_assets or 0.0) - (debt or 0.0)
              - (minority_interest or 0.0))
    per_share = equity / shares
    return {"per_share": round(per_share, 2) if per_share > 0 else None,
            "equity_value": round(equity, 0), "firm_value": round(firm, 0),
            "pv_fcff": round(pv_sum, 0), "pv_terminal": round(pv_tv, 0),
            "terminal_share_pct": round(pv_tv / firm * 100, 1) if firm > 0 else None,
            "terminal_reinvestment_rate": round(reinvest_rate, 3),
            "implied_roic_high": round(margin_target * (1 - tax_now) * sales_to_capital, 4),
            # margins at 6 dp: the card rounds them to 0.1% again, and at 4 dp AMCX's
            # 16.9458% became 0.1695 -> 17.0% beside the reverse DCF's 16.9% (E4)
            "inputs": {"g_high": round(explicit[0], 4), "g_stable": round(g_stable, 4),
                       "growth_path": [round(g, 4) for g in explicit],
                       "margin_now": round(margin_now, 6), "margin_target": round(margin_target, 6),
                       "sales_to_capital": round(sales_to_capital, 3), "wacc": round(wacc, 4),
                       "wacc_stable": round(wacc_stable, 4), "roic_stable": round(roic_stable, 4),
                       "tax_now": round(tax_now, 4), "tax_marginal": round(tax_marginal, 4),
                       **({"acq_reinvest_rate": round(acq_reinvest_rate, 4)} if acq_reinvest_rate else {})},
            "path": rows}
