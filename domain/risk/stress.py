"""
Loss estimates for the Risk Desk: scenario and historical stress, VaR/CVaR, reverse
stress, rate stress, and the suitability verdict against the user's tolerance.
Every scenario is illustrative; the caller tags [JUDG-SCENARIO] "not a forecast".
"""
import math

from .portfolio import beta_exposure
from .returns import TRADING_DAYS

# Each scenario is an equity-market shock applied through beta, with optional sector
# multipliers and an extra hit for high-beta names.
SCENARIOS = [
    {"key": "broad_selloff", "label": "Broad equity sell-off", "mkt": -0.20},
    {"key": "tech_derate", "label": "Tech / Semiconductor de-rating", "mkt": -0.12,
     "sector_mult": {"Technology": 2.2, "Semiconductors": 2.6, "Information Technology": 2.2}},
    {"key": "rate_shock", "label": "Inflation / Rate shock", "mkt": -0.12, "highbeta_extra": -0.10},
    {"key": "liquidity_crisis", "label": "Liquidity crisis", "mkt": -0.30, "highbeta_extra": -0.08},
]

# Historical replays: the equity-market drawdown of each episode, and the S&P 500's
# peak and trough closes it ran between (the window each holding is replayed over).
HISTORICAL = [
    {"key": "gfc_2008", "label": "GFC 2008", "mkt": -0.55, "start": "2007-10-09", "end": "2009-03-09"},
    {"key": "covid_2020", "label": "COVID crash 2020-03", "mkt": -0.34, "start": "2020-02-19", "end": "2020-03-23"},
    {"key": "rate_2022", "label": "Rate shock 2022", "mkt": -0.25, "start": "2022-01-03", "end": "2022-10-12"},
    {"key": "carry_2024", "label": "Yen carry unwind 2024-08", "mkt": -0.08, "start": "2024-07-16", "end": "2024-08-05"},
]

# A holding with no prices in a window is replayed on its industry's or sector's ETF
# (one that traded then); without one, on beta x the market drawdown.
PROXY_ETF = {
    "Semiconductors": "SOXX", "Technology": "XLK", "Information Technology": "XLK",
    "Healthcare": "XLV", "Financial Services": "XLF", "Energy": "XLE",
    "Consumer Cyclical": "XLY", "Consumer Defensive": "XLP", "Industrials": "XLI",
    "Basic Materials": "XLB", "Utilities": "XLU", "Real Estate": "IYR",
    "Communication Services": "VOX",
}


def proxy_for(sector, industry=None):
    return PROXY_ETF.get(industry) or PROXY_ETF.get(sector)


def historical_replay(weights, window_returns, betas, sectors, industries=None,
                      scenarios=None, default_beta=1.0):
    """Portfolio loss per historical episode from what each holding actually did over
    the S&P's peak-to-trough window: its own return when it traded then, else its
    industry/sector ETF's, else beta x the market drawdown. `window_returns` is
    {episode key: {symbol: return}}. Rows as stress_test's, plus how each holding
    was replayed, most negative first."""
    scenarios = scenarios or HISTORICAL
    industries = industries or {}
    out = []
    for scn in scenarios:
        got = window_returns.get(scn["key"]) or {}
        contrib, basis = {}, {}
        for t, w in weights.items():
            proxy = proxy_for(sectors.get(t), industries.get(t))
            if got.get(t) is not None:
                r, basis[t] = got[t], "own"
            elif proxy and got.get(proxy) is not None:
                r, basis[t] = got[proxy], f"proxy {proxy}"
            else:
                r = _position_shock(betas.get(t), sectors.get(t), scn, default_beta,
                                    industries.get(t))
                basis[t] = "beta"
            contrib[t] = w * max(r, -0.95)
        loss = sum(contrib.values())
        worst = min(contrib.items(), key=lambda kv: kv[1])[0] if contrib else None
        n_own = sum(1 for b in basis.values() if b == "own")
        out.append({"key": scn["key"], "label": scn["label"], "loss_pct": round(loss * 100, 1),
                    "worst_contributor": worst, "window": f"{scn['start']} → {scn['end']}",
                    "basis": basis,
                    "method": ("replay" if n_own == len(basis) else
                               "replay + proxy" if any(b != "beta" for b in basis.values()) else
                               "beta x market")})
    out.sort(key=lambda x: x["loss_pct"])
    return out


def _position_shock(beta, sector, scn, default_beta=1.0, industry=None):
    """Estimated single-position loss for a scenario (fraction, negative). A multiplier
    keyed on the industry wins over the sector's: FMP files "Semiconductors" as an
    industry inside the "Technology" sector."""
    b = beta if beta is not None else default_beta
    loss = b * scn["mkt"]
    sm = scn.get("sector_mult") or {}
    mult = sm.get(industry) if industry in sm else sm.get(sector)
    if mult:
        loss = b * scn["mkt"] * mult
    if scn.get("highbeta_extra") and b >= 1.3:
        loss += scn["highbeta_extra"]
    return max(loss, -0.95)         # floor a single name at -95%


def stress_test(weights, betas, sectors, scenarios=None, default_beta=1.0, industries=None):
    """Portfolio loss per scenario = Σ w_i * shock_i, most negative first."""
    scenarios = scenarios or SCENARIOS
    industries = industries or {}
    out = []
    for scn in scenarios:
        contrib = {t: w * _position_shock(betas.get(t), sectors.get(t), scn, default_beta,
                                          industries.get(t))
                   for t, w in weights.items()}
        loss = sum(contrib.values())
        worst = min(contrib.items(), key=lambda kv: kv[1])[0] if contrib else None
        out.append({"key": scn["key"], "label": scn["label"],
                    "loss_pct": round(loss * 100, 1), "worst_contributor": worst})
    out.sort(key=lambda x: x["loss_pct"])
    return out


def horizon_days(horizon_years):
    """The horizon in trading days (252 a year) every VaR block reports, so the screen can
    name it beside each figure (review V1)."""
    return max(1, int(round(TRADING_DAYS * horizon_years)))


def _log1p_floor(r):
    """ln(1 + r), floored: a day that lost everything (r <= -1) is a log return of about
    -27.6, i.e. exp() of it is 0 to machine precision, a 100% loss and never more."""
    return math.log(max(1.0 + r, 1e-12))


def centred_log_returns(port_returns):
    """The daily returns with the window's own mean simple return taken out (the window's
    drift is luck, not risk: the same demeaning as the bootstrap), as log returns
    y = ln(1 + r - mean), floored at a 100% day. A day of a zero-expected-return book."""
    rs = [r for r in (port_returns or []) if r is not None]
    if not rs:
        return []
    mu = sum(rs) / len(rs)
    return [_log1p_floor(r - mu) for r in rs]


def stretch_to_horizon(ys, days):
    """Each daily log return y as a horizon log return over `days` trading days, scaled in
    log space around the daily mean: X = days * mean(y) + sqrt(days) * (y - mean(y)).
    The mean scales with time and the spread with its square root, so for centred days
    (mean(y) is about -s_d^2/2) the horizon median is -s^2/2 and E[e^X] is about 1: the
    zero-expected-return model of the log-normal parametric VaR and the demeaned bootstrap
    (review Q1/X1). Scaling the raw log percentile by sqrt(days) alone dropped the -s^2/2
    drift, which read 3-5 points low at 3-5 years beside the other two."""
    if not ys:
        return []
    ybar = sum(ys) / len(ys)
    root = math.sqrt(days)
    return [days * ybar + root * (y - ybar) for y in ys]


def historical_var(port_returns, horizon_years=1.0, min_n=60, invested=1.0):
    """VaR/CVaR from the realized daily portfolio returns: no normality assumption, so
    fat tails show as they happened. Same zero-expected-return convention as the
    log-normal parametric VaR and the demeaned bootstrap (review Q1/X1): the daily simple
    returns are demeaned, taken to logs y = ln(1 + r - mean), and each day is stretched to
    the horizon (N = 252 x years trading days) in log space,
        X = N * mean(y) + sqrt(N) * (y - mean(y)),   loss = 1 - exp(X),
    so VaR_q = 1 - exp(N ybar + sqrt(N) (y_q - ybar)) and CVaR95 is the mean of the same
    loss over the worst 5% of days. A long-only book never shows a loss above 100%. On
    iid normal days it lands beside the parametric and the bootstrap; on fat-tailed days
    it reads above the parametric. Like the bootstrap, `port_returns` are the invested
    book's and `invested` its share of the whole portfolio: cash is held, so the
    portfolio's loss is invested x the book's. None-fields below `min_n` days."""
    rs = [r for r in (port_returns or []) if r is not None]
    n = len(rs)
    days = horizon_days(horizon_years)
    if n < min_n:
        return {"var95_pct": None, "var99_pct": None, "cvar95_pct": None,
                "n": n, "horizon_days": days,
                "method": "historical (insufficient history)"}
    xs = sorted(stretch_to_horizon(centred_log_returns(rs), days))     # worst first

    def loss(x):
        return invested * (1.0 - math.exp(x))

    def pct_loss(q):
        return loss(xs[max(0, min(n - 1, int(q * n)))])

    tail = xs[:max(1, int(0.05 * n))]
    c95 = sum(loss(x) for x in tail) / len(tail)
    return {"var95_pct": round(pct_loss(0.05) * 100, 1),
            "var99_pct": round(pct_loss(0.01) * 100, 1),
            "cvar95_pct": round(c95 * 100, 1),
            "n": n, "horizon_days": days,
            "method": "historical"}


BOOT_SIMS, BOOT_BLOCK, BOOT_SEED = 5000, 10, 7
BOOT_LOSS_LEVELS = (10, 20, 30)


def bootstrap_var(port_returns, horizon_years=1.0, sims=BOOT_SIMS, block=BOOT_BLOCK,
                  seed=BOOT_SEED, min_n=120, invested=1.0):
    """VaR/CVaR over the horizon from the realized daily portfolio returns, compounded.

    Scaling a one-day percentile by sqrt(252 * horizon) assumes days are independent;
    real losses cluster (a bad week follows a bad week). A block bootstrap keeps that:
    each simulated year is stitched from random runs of `block` consecutive real days
    (circular, so every day is equally likely),
    compounded, and the loss quantiles are read from `sims` such years. The days are
    demeaned first: the window's own drift (a bull run, a bear market) is luck, not
    risk, and would otherwise move the VaR by the window's return. Seeded, so the same
    history gives the same answer. Also reports the chance of losing more than each of
    BOOT_LOSS_LEVELS percent over the horizon.

    `port_returns` are the invested book's; `invested` is its share of the whole
    portfolio. Cash is held, not rebalanced daily, so the portfolio's horizon return
    is invested x the book's compounded return."""
    import random
    rs = [r for r in (port_returns or []) if r is not None]
    n = len(rs)
    if n < max(min_n, block + 1):
        return {"var95_pct": None, "var99_pct": None, "cvar95_pct": None, "median_pct": None,
                "p_loss": {}, "n": n, "method": "bootstrap (insufficient history)"}
    days = horizon_days(horizon_years)
    mu = sum(rs) / n
    rs = [r - mu for r in rs]
    rng = random.Random(seed)
    # Circular blocks: a block may run off the end and wrap to the start, so every day
    # is drawn equally often. Without the wrap the first and last block-1 days are
    # drawn less, the sampled mean is no longer the demeaned zero, and the window's
    # uneven drift leaks back in as a bias in the median and the VaR.
    out = []
    for _ in range(sims):
        g, left = 1.0, days
        while left > 0:
            k = rng.randrange(n)
            for i in range(min(block, left)):
                g *= max(0.0, 1 + rs[(k + i) % n])   # a demeaned day below -100% is still -100%
            left -= block
        out.append(invested * (g - 1))
    out.sort()

    def loss_at(q):
        return round(-out[max(0, min(sims - 1, int(q * sims)))] * 100, 1)

    tail = out[:max(1, int(0.05 * sims))]
    return {"var95_pct": loss_at(0.05), "var99_pct": loss_at(0.01),
            "cvar95_pct": round(-sum(tail) / len(tail) * 100, 1),
            "median_pct": round(out[sims // 2] * 100, 1),
            "p_loss": {str(L): round(100 * sum(1 for x in out if x <= -L / 100) / sims, 1)
                       for L in BOOT_LOSS_LEVELS},
            "n": n, "sims": sims, "block_days": block, "horizon_days": days,
            "method": "block bootstrap (demeaned)"}


Z95, Z99 = 1.6448536269514722, 2.3263478740408408


def _norm_cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def log_sigma(port_vol):
    """The annual sigma of daily LOG returns that matches an annual sigma of daily simple
    returns (the covariance's): for a log-normal day with zero mean simple return,
    Var(ln(1+r)) = ln(1 + s_d^2), s_d = port_vol / sqrt(252). Within 0.05% of port_vol
    for any book vol up to 60%; it states the model, it does not move the figures."""
    s_d = port_vol / math.sqrt(TRADING_DAYS)
    return math.sqrt(math.log(1.0 + s_d * s_d) * TRADING_DAYS)


def var_cvar(port_vol, horizon_years=1.0, invested=1.0):
    """Parametric VaR/CVaR as % of value; `port_vol` is the ANNUAL sigma_p of the invested
    book and `invested` its share of the portfolio (cash held, as in the bootstrap).

    Log-normal (review W1): the horizon log return is X ~ N(m, s^2), s = log_sigma * sqrt(T).
    The drift keeps the old assumption, a zero expected return (E[e^X] = 1, the same
    centring as the demeaned bootstrap), so m = -s^2 / 2 and
        VaR_q  = 1 - exp(m - z_q * s)
        CVaR95 = 1 - E[e^X | X <= m - z95 s] = 1 - exp(m + s^2/2) * Phi(-z95 - s) / 0.05
               = 1 - Phi(-z95 - s) / 0.05
    A long-only book never shows a loss above 100%. For small s these are z*s and 2.063*s,
    the old linear figures; at 5 years and 22.8% vol the linear VaR99 was 118.8%."""
    if not port_vol or port_vol <= 0:
        return {"var95_pct": None, "var99_pct": None, "cvar95_pct": None}
    s = log_sigma(port_vol) * math.sqrt(horizon_years)
    m = -s * s / 2.0
    return {
        "var95_pct": round(invested * (1.0 - math.exp(m - Z95 * s)) * 100, 1),
        "var99_pct": round(invested * (1.0 - math.exp(m - Z99 * s)) * 100, 1),
        "cvar95_pct": round(invested * (1.0 - _norm_cdf(-Z95 - s) / 0.05) * 100, 1),
        "horizon_days": horizon_days(horizon_years),
        "method": "parametric-lognormal",
    }


def reverse_stress(weights, betas, tolerance_pct, default_beta=1.0):
    """The broad equity move m that breaches the max-loss tolerance: Σw*beta * m = -tolerance."""
    wb = beta_exposure(weights, betas, default_beta)
    if wb <= 0 or not tolerance_pct:
        return {"market_move_pct": None, "port_beta": round(wb, 3)}
    m = -(tolerance_pct / 100.0) / wb
    return {"market_move_pct": round(m * 100, 1), "port_beta": round(wb, 3),
            "note": f"ตลาด (equity beta) ต้องลง ~{round(abs(m)*100,1)}% จึงแตะขีดรับขาดทุน {tolerance_pct}%"}


def effective_duration(bond_returns, yield_changes_bps):
    """Empirical duration from regressing bond daily returns on daily yield changes in
    bps: r ~ -(D/10000)*dy -> D = -slope*10000. None below 20 points or a flat yield."""
    n = min(len(bond_returns), len(yield_changes_bps))
    if n < 20:
        return None
    r, dy = bond_returns[-n:], yield_changes_bps[-n:]
    mr = sum(r) / n
    mdy = sum(dy) / n
    cov = sum((r[i] - mr) * (dy[i] - mdy) for i in range(n)) / n
    var = sum((dy[i] - mdy) ** 2 for i in range(n)) / n
    if var <= 0:
        return None
    return round(-(cov / var) * 10000, 1)


def rate_stress(weights, durations, bps):
    """Portfolio loss % from a parallel move of `bps`, on holdings with a duration only."""
    loss = 0.0
    for t, w in weights.items():
        d = durations.get(t)
        if d:
            loss += w * (-d * (bps / 10000.0))
    return round(loss * 100, 2)


def suitability(stress_rows, var_block, tolerance_pct):
    """The binding drawdown (the worse of the worst scenario and -VaR99) against the
    user's tolerance, surfaced as a headline finding. `binding_source` says which one
    binds (review W2, P8), so the screen never shows a 5-year VaR99 as a plain or
    "stress" drawdown: {"kind": "scenario", "key", "label"} or {"kind": "var99",
    "method": "bootstrap" | "parametric", "horizon_days"}; a tie goes to the scenario."""
    rows = [r for r in (stress_rows or []) if r.get("loss_pct") is not None]
    worst_row = min(rows, key=lambda r: r["loss_pct"]) if rows else None
    worst = worst_row["loss_pct"] if worst_row else None
    var99 = var_block.get("var99_pct")
    v = -var99 if var99 else None
    source = None
    if v is not None and (worst is None or v < worst):
        binding = v
        source = {"kind": "var99",
                  "method": ("bootstrap" if str(var_block.get("method") or "").startswith("block bootstrap")
                             else "parametric"),
                  "horizon_days": var_block.get("horizon_days")}
    elif worst is not None:
        binding = worst
        source = {"kind": "scenario", "key": worst_row.get("key"), "label": worst_row.get("label")}
    else:
        binding = None
    ok = (binding is not None and tolerance_pct is not None and binding >= -tolerance_pct)
    return {
        "tolerance_pct": tolerance_pct,
        "binding_drawdown_pct": binding,
        "binding_source": source,
        "within_tolerance": ok,
        "verdict": ("ภายในระดับที่รับได้" if ok else
                    "เกินระดับที่ผู้ใช้รับได้ — FINDING หลัก" if binding is not None else
                    "ข้อมูลไม่พอประเมิน"),
    }
