"""
The book's risk as a Thai-baht investor feels it. Holdings are priced in USD, so the
baht return of a day is (1 + USD return) x (1 + change in THB per USD) - 1: a falling
baht cushions a US sell-off, a rising one deepens it. Measured on the days the
portfolio series and the USD/THB closes share. Pure: no I/O.

Cash is held, as in section 5 (review Q2/X2): the series are the INVESTED book's returns
and `invested` its share of the portfolio. The cash is USD, so in dollars it does not move,
and in baht it moves with USD/THB like everything else: the portfolio's baht value is
(cash + invested x book level) x (USD/THB level), never a daily-rebalanced mix.
"""
import math

from .returns import TRADING_DAYS
from .stress import centred_log_returns, historical_var, horizon_days, stretch_to_horizon

MIN_DAYS = 60


def _vol(rs):
    m = sum(rs) / len(rs)
    return math.sqrt(sum((r - m) ** 2 for r in rs) / (len(rs) - 1) * TRADING_DAYS)


def _max_drawdown(rs):
    peak = level = 1.0
    worst = 0.0
    for r in rs:
        level *= 1 + r
        peak = max(peak, level)
        worst = min(worst, level / peak - 1)
    return worst


def _corr(a, b):
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    return cov / math.sqrt(va * vb) if va > 0 and vb > 0 else None


def _held_path(book_rets, fx_rets, invested):
    """Daily returns of the portfolio's value with the cash held (not rebalanced): in USD
    V_t = (1 - invested) + invested x B_t, in THB the same times the USD/THB level."""
    cash = 1.0 - invested
    usd, thb = [], []
    b = fxl = 1.0
    v_usd = v_thb = 1.0
    for r, x in zip(book_rets, fx_rets):
        b *= 1 + r
        fxl *= 1 + x
        nu = cash + invested * b
        nt = nu * fxl
        usd.append(nu / v_usd - 1 if v_usd > 0 else 0.0)
        thb.append(nt / v_thb - 1 if v_thb > 0 else 0.0)
        v_usd, v_thb = nu, nt
    return usd, thb


def _thb_var95(book_rets, fx_rets, horizon_years, invested):
    """Historical VaR 95% in baht with the USD cash held: each shared day is stretched to
    the horizon in log space, the book and the USD/THB move each centred to a zero expected
    simple return (stress.historical_var's convention), and the day's horizon loss is
        1 - e^F x ((1 - invested) + invested x e^X)
    (F the USD/THB move, X the book's); VaR95 is the 5th percentile of those losses. With
    no cash it is the historical VaR of the baht series; in USD (F = 0) it is exactly
    historical_var(book, invested)."""
    days = horizon_days(horizon_years)
    xs = stretch_to_horizon(centred_log_returns(book_rets), days)
    fs = stretch_to_horizon(centred_log_returns(fx_rets), days)
    cash = 1.0 - invested
    losses = sorted((1.0 - math.exp(f) * (cash + invested * math.exp(x)) for x, f in zip(xs, fs)),
                    reverse=True)                                         # worst first
    n = len(losses)
    return round(losses[max(0, min(n - 1, int(0.05 * n)))] * 100, 1)


def thb_view(port_rets, port_dates, fx_points, horizon_years=1.0, invested=1.0):
    """USD vs THB: vol, historical VaR, max drawdown, return over the window and the
    portfolio / USD-THB correlation, on the shared days. `port_rets` are the invested
    book's daily returns, `invested` its share of the portfolio (cash held, USD); with
    invested = 1 the book is the portfolio. The USD VaR is stress.historical_var on the
    same returns and invested share as section 5's Historical row, so the two agree when
    they read the same days. {"status": "insufficient"} below MIN_DAYS."""
    fx = {p["d"]: p["v"] for p in fx_points or []}
    days = sorted(fx)
    fx_ret = {d: fx[d] / fx[p] - 1 for p, d in zip(days, days[1:]) if fx[p]}
    pairs = [(r, fx_ret[d]) for r, d in zip(port_rets or [], port_dates or [])
             if r is not None and d in fx_ret]
    if len(pairs) < MIN_DAYS:
        return {"status": "insufficient", "n": len(pairs),
                "note": f"ต้องมีวันที่ตรงกันอย่างน้อย {MIN_DAYS} วัน (มี {len(pairs)})"}
    book = [r for r, _ in pairs]
    f = [x for _, x in pairs]
    usd, thb = _held_path(book, f, invested)
    vu = historical_var(book, horizon_years, invested=invested)
    corr = _corr(book, f)
    return {"status": "ok", "n": len(pairs),
            "invested_pct": round(invested * 100, 1),
            "vol_usd_pct": round(_vol(usd) * 100, 1), "vol_thb_pct": round(_vol(thb) * 100, 1),
            "var95_usd_pct": vu["var95_pct"],
            "var95_thb_pct": _thb_var95(book, f, horizon_years, invested),
            "max_dd_usd_pct": round(_max_drawdown(usd) * 100, 1),
            "max_dd_thb_pct": round(_max_drawdown(thb) * 100, 1),
            "return_usd_pct": round((math.prod(1 + r for r in usd) - 1) * 100, 1),
            "return_thb_pct": round((math.prod(1 + r for r in thb) - 1) * 100, 1),
            "corr_port_fx": round(corr, 2) if corr is not None else None,
            "tag": "[CALC] THB = (เงินสด + ส่วนที่ลงทุน) × USD/THB บนวันที่ตรงกัน · เงินสดถือไว้"}
