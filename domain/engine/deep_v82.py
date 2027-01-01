"""
DEEP Framework v8.2 engine — implements the DeepEngine contract.
Free-data limits handled per skill invariant 17 (skip + flag, never fabricate).
"""
import contextlib
import contextvars
import decimal as _decimal
import math
import re
import datetime
from typing import NamedTuple, Optional

import config
from domain import pead as pead_mod
from domain import trend as trend_mod
from domain import fv_outlier as fv_outlier_mod
from domain.company_type import (CYCLE_PEAK_MARGIN_X, NORMAL_MIN_YEARS, NORMAL_YEARS, CompanyType,
                                 classify, own_normal_margin, peak_line, revenue_trend)
from . import fcff_dcf, young_dcf
from . import scenarios as scenarios_mod
from . import financial as financial_mod
from . import uncertainty as uncertainty_mod
from .contract import DeepEngine, Valuation
from domain.facts import (NONOP_CURRENT_ONLY, NONOP_NONE_FILED, NONOP_NONE_FILED_LEGACY,
                          claims_before_common, share_count)
from sources.damodaran import MARGINAL_TAX_US as _MARGINAL_TAX  # noqa: E402

# Functions read config.ERP / config.ERP_AS_OF at call time so the dashboard's
# Assumptions override applies without a restart. These snapshots are reference only.
ERP = config.ERP             # snapshot at import — do NOT use in calculations
ERP_AS_OF = config.ERP_AS_OF
ROIC_TERMINAL = 0.15
# D22: a wide moat's stable-phase ROIC may sit this far above its industry's (app rule)
WIDE_TERMINAL_PREMIUM = 0.03
REVERSE_HORIZON = 10
GROWTH_CAP = 0.30
# The terminal value is NOPAT x (1 - g/ROIC) / (WACC - g): a spread of 2pp makes it
# 50x NOPAT and every 0.5pp of rate moves it by a quarter. g_stable stays at least this
# far under the stable-phase WACC (HCA: 6.2% WACC, rf 4.1% left 2.1pp) and Ke.
WACC_G_MIN_SPREAD = 0.03
RD_LIFE = 5
DEFAULT_KD_SPREAD = 0.013

# Damodaran synthetic rating -> default spread, non-financial firms, interest
# coverage = EBIT / interest. Vintage: January 2026
# (pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/ratings.html). Refresh with the
# annual January data update; the previous table sat 30-75 bp above it.
# The page has two coverage -> rating tables, one for large firms and one for smaller,
# riskier ones (market cap below $5 billion), which need more coverage for the same
# rating; the spread of a rating is the same in both (B11).
SYNTH_SPREAD_AS_OF = "2026-01"
RATING_SPREAD = {"AAA": 0.0040, "AA": 0.0055, "A+": 0.0070, "A": 0.0078, "A-": 0.0089,
                 "BBB": 0.0111, "BB+": 0.0138, "BB": 0.0184, "B+": 0.0275, "B": 0.0321,
                 "B-": 0.0509, "CCC": 0.0885, "CC": 0.1261, "C": 0.1600, "D": 0.1900}
# Round 2 (review C12): a hard switch at $5B made the spread, WACC and fair value jump as
# the PRICE crossed it (AMCX -9.0%, LOAR -18.8% from the table alone). Between $4B and $6B
# the spread is a straight-line blend of the two tables' spreads: the small table's at or
# below $4B, the large table's at or above $6B, half each at $5B.
SMALL_FIRM_BLEND = (4e9, 6e9)
SYNTH_RATING_LARGE = [
    (8.50, "AAA"), (6.50, "AA"), (5.50, "A+"), (4.25, "A"), (3.00, "A-"), (2.50, "BBB"),
    (2.25, "BB+"), (2.00, "BB"), (1.75, "B+"), (1.50, "B"), (1.25, "B-"), (0.80, "CCC"),
    (0.65, "CC"), (0.20, "C"), (-1e9, "D"),
]
SYNTH_RATING_SMALL = [
    (12.50, "AAA"), (9.50, "AA"), (7.50, "A+"), (6.00, "A"), (4.50, "A-"), (4.00, "BBB"),
    (3.50, "BB+"), (3.00, "BB"), (2.50, "B+"), (2.00, "B"), (1.50, "B-"), (1.25, "CCC"),
    (0.80, "CC"), (0.50, "C"), (-1e9, "D"),
]
SYNTH_SPREAD = [(lb, RATING_SPREAD[r]) for lb, r in SYNTH_RATING_LARGE]

TERMINAL_MARGIN_CAP = 0.40
TERMINAL_MARGIN_FLOOR = 0.05


def terminal_margin(ticker, operating_income, revenue, industry_margin=None, industry=None,
                    own_margin=None):
    """Terminal operating margin for the reverse DCF when the FCFF DCF's own target is
    not available (the ginzu reverse DCF reads that target whenever it runs): with a
    positive margin, the highest of today's, the own 5-year median `own_margin` and the
    pre-profit target below (so the margin is continuous where the firm turns profitable:
    a 1% firm does not converge on less than a loss-maker would); pre-profit, the Damodaran
    industry pre-tax operating margin (a young firm converges on its industry's economics),
    then a generic 25% when the industry is unknown. Returns (margin, source_label, anchored_bool)."""
    ind_t = (max(TERMINAL_MARGIN_FLOOR, min(TERMINAL_MARGIN_CAP, industry_margin))
             if (industry_margin is not None and industry_margin > 0) else None)
    if operating_income is not None and revenue:
        cur = operating_income / revenue
        if cur > 0:
            tm = max(cur, own_margin or 0.0, ind_t or 0.0)
            why = ("current op margin" if tm == cur else "own 5-year median" if tm == own_margin
                   else f"industry margin, Damodaran {industry or 'industry'}")
            return tm, f"terminal margin {tm*100:.1f}% ({why})", True
    if industry_margin is not None and industry_margin > 0:
        tm = max(TERMINAL_MARGIN_FLOOR, min(TERMINAL_MARGIN_CAP, industry_margin))
        return tm, (f"terminal margin {tm*100:.0f}% (industry margin, Damodaran "
                    f"{industry or 'industry'} - pre-profit)"), False
    return 0.25, "terminal margin 25% (generic assumption - pre-profit, no table)", False


NONOP_MATERIAL = 0.10          # non-operating gains above 10% of EBIT are stripped
CASH_YIELD = 0.045             # a normal yield on cash: interest income, not a gain


def core_net_income(f):
    """Net income without non-operating GAINS, and the amount stripped. (net income,
    None) when there is nothing material to strip or it cannot be measured.

    non-operating = pretax income - (EBIT - interest expense), less a normal yield on
    the cash the firm holds (interest on cash is equity earnings an EPS-based value
    should keep). GOOGL's TTM net income ($244B) sat far above its operating income
    ($148B) on $136B of investment gains; valued, scored for accruals and used for its
    own P/E history as if it were recurring, it read as cheap and low-quality at once.

    Only gains are stripped: adding back a "loss" here would mostly be interest the
    filing's tags missed (CELH's term loan reads 0 interest). And with debt on the
    books but no interest figure, the difference cannot be told apart from interest,
    so nothing is stripped."""
    ni, oi, pt = f.net_income, f.operating_income, f.income_before_tax
    if ni is None or oi is None or pt is None or not oi:
        return ni, None
    if str((getattr(f, "provenance", None) or {}).get("operating_income", "")).startswith("sec-derived"):
        return ni, None                    # EBIT derived from pretax: nothing to strip
    if not f.interest_expense and (f.total_debt or 0) > 0:
        return ni, None
    gains = pt - oi + (f.interest_expense or 0.0) - (f.cash or 0.0) * CASH_YIELD
    if gains <= NONOP_MATERIAL * abs(oi):
        return ni, None
    return ni - gains * (1 - f.tax_rate), gains


def working_capital_change(f):
    """dWC = (AR + inventory - AP)_now - (AR + inventory - AP)_prior, the dWC leg of
    reinvestment (capex + acquisitions + dWC - D&A).

    Built from the balance sheet, not `IncreaseDecreaseInOperatingCapital`, whose sign
    convention varies between filers. Receivables are required: the legs have opposite
    signs, so a filer tagging only payables would read as working capital RELEASING
    cash and inflate FCFF. Returns (dWC, label) or (None, why-not).
    """
    def pair(now_attr, prior_attr):
        return getattr(f, now_attr, None), getattr(f, prior_attr, None)

    ar_now, ar_prior = pair("receivables", "receivables_prior")
    if ar_now is None or ar_prior is None:
        return None, "receivables not filed for both years - dWC not computable"
    legs, have = [ar_now - ar_prior], ["AR"]
    for name, (n, p) in (("inventory", pair("inventory", "inventory_prior")),
                         ("AP", pair("accounts_payable", "accounts_payable_prior"))):
        if n is None or p is None:
            continue
        legs.append((-1 if name == "AP" else 1) * (n - p))
        have.append(name)
    return sum(legs), f"dWC from {'+'.join(have)}"


def erp_months_old(as_of=None, today=None):
    """Months since the ERP assumption was set (for the staleness flag).
    Reads config.ERP_AS_OF at call time (store override aware)."""
    try:
        y, m = (int(x) for x in str(as_of or config.ERP_AS_OF).split("-")[:2])
        d = today or datetime.date.today()
        return (d.year - y) * 12 + (d.month - m)
    except Exception:
        return 99          # an as-of nobody can read is stale, not fresh


def _clamp(x, lo=0.0, hi=5.0):
    return max(lo, min(hi, x))


NONOP_UNAVAILABLE = ("non-operating investments: SEC data has no investment line the app reads "
                     "(long-term, equity-method, non-marketable equity or noncurrent "
                     "securities) - the equity bridge adds none")
NONOP_CURRENT_ONLY_NOTE = ("non-operating investments: SEC data files only current equity "
                           "securities (a current asset, not a cross holding) - the equity "
                           "bridge adds none")


# Damodaran adds cross holdings to the equity bridge only when their income is NOT in the
# operating income the DCF values. An insurer's (or a health plan's) investment portfolio
# backs its claim reserves and its yield is in revenue, so adding the portfolio again
# counts it twice (UNH: +$64 a share). A balance-sheet financial is valued on its book
# equity, which already holds its investments. The app already treats a health plan's
# short-term securities as operating capital, not cash (sources.industries).
NONOP_OPERATING = ("non-operating investments: not added to equity value - this firm's "
                   "investment portfolio backs its insurance reserves (float) and its "
                   "income is already in revenue")


def nonop_is_operating(f):
    """True when the firm's long-term investments are operating capital, not cross
    holdings: an insurance carrier or health plan (SEC SIC 6300-6399), a managed-care
    name the app already treats this way, or a balance-sheet financial."""
    from sources.industries import FINANCIAL_INDUSTRIES, securities_are_operating
    return (float_funded(f)
            or securities_are_operating(getattr(f, "ticker", None), getattr(f, "industry", None))
            or getattr(f, "damodaran_industry", None) in FINANCIAL_INDUSTRIES)


def _nonop(f):
    """Cross holdings at book (E4): their share of total assets on the filed balance
    sheet times total assets; absent is zero (the bridge is unchanged), and zero for a
    firm whose investments are operating capital (nonop_is_operating)."""
    if nonop_is_operating(f):
        return 0.0
    share = getattr(f, "nonop_investments_to_assets", None)
    return share * f.total_assets if (share and f.total_assets and f.total_assets > 0) else 0.0


def _enterprise_value(f, cap):
    """EV of the operating firm the WACC priced: market cap + debt (leases included) -
    cash - non-operating investments + noncontrolling interest and preferred. One definition for the
    reverse DCF and the FCF yield."""
    return cap.mcap + (cap.debt_eff or 0) - (f.cash or 0) - _nonop(f) + claims_before_common(f)


def _nonop_note(f, ctype):
    """Say what the equity bridge did with cross holdings: the amount it added, or that
    SEC data had no line for them. A financial is valued on its book equity, which
    already holds its investments, so it gets neither.

    "No line" only when SEC data was read for this field and had none (provenance
    NONOP_NONE_FILED, review C10 / U5), or that only current equity securities were filed
    (NONOP_CURRENT_ONLY, round 3 review N1). Stored facts from before the field existed and
    facts not from SEC get no note: nothing looked, so nothing is known to be missing."""
    if ctype is CompanyType.FINANCIAL:
        return
    if nonop_is_operating(f):
        if getattr(f, "nonop_investments_to_assets", None):
            _add_flag(f, NONOP_OPERATING)
        return
    if getattr(f, "nonop_investments_to_assets", None) is None:
        src = (getattr(f, "provenance", None) or {}).get("nonop_investments_to_assets")
        if src in (NONOP_NONE_FILED, NONOP_NONE_FILED_LEGACY):
            _add_flag(f, NONOP_UNAVAILABLE)
        elif src == NONOP_CURRENT_ONLY:
            _add_flag(f, NONOP_CURRENT_ONLY_NOTE)
    elif _nonop(f) > 0:
        _add_flag(f, (f"non-operating investments ${_nonop(f)/1e9:.2f}B (book, "
                      f"{f.nonop_investments_to_assets*100:.1f}% of total assets) added to "
                      f"equity value, taken out of enterprise value and invested capital"))


def _add_flag(f, note):
    """Append a flag once."""
    if note and note not in f.flags:
        f.flags.append(note)


def _band(x, bands):
    for t, s in bands:
        if x >= t:
            return s
    return bands[-1][1]


_ERP_IN_USE = contextvars.ContextVar("erp_in_use", default=None)


@contextlib.contextmanager
def priced_at_erp(erp):
    """Evaluate at another ERP inside the block. Per thread, so a refresh running at the
    same time keeps config.ERP."""
    token = _ERP_IN_USE.set(erp)
    try:
        yield
    finally:
        _ERP_IN_USE.reset(token)


_MOAT_READ_AS = contextvars.ContextVar("moat_read_as", default=None)


@contextlib.contextmanager
def moat_read_as(cls):
    """Evaluate as if the moat were `cls`, at the same cost of capital: what the fair value
    would be across the line. Per thread, like priced_at_erp."""
    token = _MOAT_READ_AS.set(cls)
    try:
        yield
    finally:
        _MOAT_READ_AS.reset(token)


def cost_of_equity(rf, beta, crp=0.0):
    """Ke = Rf + beta x (ERP + CRP). `crp` is the firm's revenue-weighted country risk
    premium over the US (sources/country_risk.py); scaling it by beta is Damodaran's
    simplest exposure measure. config.ERP is read at call time (override aware)."""
    erp = _ERP_IN_USE.get()
    return rf + beta * ((config.ERP if erp is None else erp) + (crp or 0.0))


def synthetic_rating(cov, market_cap=None):
    """(rating, spread, table) from interest coverage: the small-firm table at or below
    $4B of market cap, the large-firm table at or above $6B (and when the market cap is
    unknown), and between them the two spreads blended by where the market cap sits
    (SMALL_FIRM_BLEND). In the blend the rating reads "small/large" when they differ."""
    def read(table):
        r = next((r for lb, r in table if cov >= lb), table[-1][1])
        return r, RATING_SPREAD[r]
    lo, hi = SMALL_FIRM_BLEND
    if market_cap is None or market_cap <= 0 or market_cap >= hi:
        return (*read(SYNTH_RATING_LARGE), "large-firm")
    if market_cap <= lo:
        return (*read(SYNTH_RATING_SMALL), "small-firm")
    w = (hi - market_cap) / (hi - lo)              # weight of the small-firm table
    (rs, ss), (rl, sl) = read(SYNTH_RATING_SMALL), read(SYNTH_RATING_LARGE)
    spread = round(w * ss + (1 - w) * sl, 6)
    rating = rs if rs == rl else f"{rs}/{rl}"
    return rating, spread, f"{w * 100:.0f}% small-firm / {(1 - w) * 100:.0f}% large-firm"


TERMINAL_BETA_LO, TERMINAL_BETA_HI = 0.8, 1.2


def terminal_beta(beta):
    """Beta for the stable-growth phase, clamped to Damodaran's 0.8-1.2 band in both
    directions: a firm growing at ~risk-free forever cannot stay twice as risky as
    the market, nor at beta 0.2."""
    if beta is None:
        return 1.0
    return min(TERMINAL_BETA_HI, max(TERMINAL_BETA_LO, beta))


def wacc_true(rf, beta, equity_mktcap, total_debt, cash, tax, interest_expense, operating_income,
              beta_override=None, crp=0.0):
    """True WACC. Returns (wacc, ke, kd_pretax, note).
    `beta_override` recomputes Ke at a different beta while holding the capital
    structure and cost of debt fixed — used for the terminal-phase WACC."""
    ke = cost_of_equity(rf, beta_override if beta_override is not None else beta, crp)
    if not total_debt or not equity_mktcap:
        return ke, ke, None, "no debt/weights -> WACC=Ke"
    # an EBIT of exactly 0 is a measurement (worst coverage), not missing data
    if interest_expense and interest_expense > 0 and operating_income is not None:
        cov = operating_income / interest_expense
        rating, spread, table = synthetic_rating(cov, equity_mktcap)
        note = f"Kd via coverage {cov:.1f}x ({rating}, {table} table)"
    else:
        spread = DEFAULT_KD_SPREAD
        note = "Kd via default spread (no interest data)"
    kd_after = (rf + spread) * (1 - tax)
    v = equity_mktcap + total_debt
    we, wd = equity_mktcap / v, total_debt / v
    return ke * we + kd_after * wd, ke, rf + spread, note


def rd_capitalize(rnd_annuals, reported_oi, reported_ic, tax, life=RD_LIFE):
    rd = [x for x in (rnd_annuals or []) if isinstance(x, (int, float)) and x > 0]
    if not rd or reported_oi is None or not reported_ic or reported_ic <= 0:
        return None
    if len(rd) < life + 1:
        rd = rd + [rd[-1]] * (life + 1 - len(rd))
    research_asset = sum(rd[i] * (life - i) / life for i in range(0, life + 1))
    amort = sum(rd[i] / life for i in range(1, life + 1))
    adj_oi = reported_oi + rd[0] - amort
    adj_ic = reported_ic + research_asset
    if adj_ic <= 0:
        return None
    return adj_oi, adj_ic, adj_oi * (1 - tax) / adj_ic


def two_stage_pe(g_h, n, g_st, ke, roic_h, roic_st, ke_st=None):
    """Justified P/E over a high-growth stage then a perpetuity.

    `ke` prices the high-growth years, `ke_st` capitalizes the perpetuity; the
    terminal value is still discounted back across the high-growth years at `ke`.
    ke_st defaults to ke."""
    ke_st = ke if ke_st is None else ke_st
    if ke_st <= g_st:
        return None
    payout_h = max(0.0, 1 - g_h / roic_h) if roic_h else 0.0
    payout_st = max(0.0, 1 - g_st / roic_st) if roic_st else 0.0
    comp = ((1 + g_h) ** n) / ((1 + ke) ** n)
    if abs(ke - g_h) < 1e-9:
        term1 = payout_h * (1 + g_h) * n / (1 + ke)
    else:
        term1 = payout_h * (1 + g_h) * (1 - comp) / (ke - g_h)
    term2 = payout_st * ((1 + g_h) ** n) * (1 + g_st) / ((ke_st - g_st) * (1 + ke) ** n)
    return term1 + term2


# One justified-P/E band for both valuation paths, wide enough to catch garbage
# without donating value: a low P/E is the correct answer for a high-Ke, low-ROIC
# business. The ceiling is a real judgement cap, not a no-op: term2 carries
# ((1+g_h)/(1+ke))^n, which exceeds 1 when g_h > ke, so raw P/Es of 40-56 are
# reachable. Whenever it binds the row is flagged as a boundary.
PE_FLOOR, PE_CEIL = 5.0, 35.0

# Past this ratio the two point methods' [low, high] pair is a method conflict, not
# a range that narrows a decision.
FV_DISAGREE_RATIO = 2.0

# Past this ratio between the fair value on consensus growth and on realised growth,
# the Price pillar stops claiming to know whether the stock is cheap. Tighter than
# FV_DISAGREE_RATIO because it compares two growth stories, not two methods.
GROWTH_FV_DISAGREE = 1.5


def fundamental_peg_price(g_high, g_stable, ke, roic_high, roic_stable, forward_eps, years=5,
                          ke_stable=None):
    # Zero growth is a valid input (a shrinking company floored at 0%), not a missing
    # one: the two-stage formula handles it with payout_h = 1.
    if forward_eps is None or forward_eps <= 0 or g_high is None or g_high < 0:
        return None, None
    pe_trailing = two_stage_pe(g_high, years, g_stable, ke, roic_high, roic_stable, ke_st=ke_stable)
    if pe_trailing is None or pe_trailing <= 0:
        return None, None
    # two_stage_pe is Damodaran's P0/EPS0: every term carries (1 + g_high). It is
    # applied to NEXT year's EPS here, so it becomes the forward multiple
    # P0/EPS1 = P0/EPS0 / (1 + g_high); multiplying the trailing multiple by forward
    # EPS counted the first year of growth twice (+20% at g = 20%).
    pe = pe_trailing / (1 + g_high)
    pe_clamped = _clamp(pe, PE_FLOOR, PE_CEIL)
    detail = {"fair_pe": round(pe_clamped, 2), "fair_pe_raw": round(pe, 2),
              "fair_pe_trailing": round(pe_trailing, 2),
              # PEG is undefined at zero growth — report None rather than dividing by 0
              "fundamental_peg": round(pe_clamped / (g_high * 100), 3) if g_high > 0 else None,
              "pe_clamped": pe_clamped != pe}
    return pe_clamped * forward_eps, detail


def fundamental_growth(capex, dep_amort, nopat, roic_now, acquisitions=0.0):
    """Damodaran's fundamental growth: g = reinvestment rate x ROIC, with
    acquisitions counted as reinvestment.

    A cross-check, not the driver: (capex - D&A)/NOPAT sees only physical
    reinvestment, so it badly understates asset-light R&D spenders. Returns None
    when it cannot be computed honestly."""
    if capex is None or dep_amort is None or not nopat or nopat <= 0:
        return None
    if roic_now is None or roic_now <= 0:
        return None
    return _clamp((capex + (acquisitions or 0.0) - dep_amort) / nopat, 0.0, 0.8) * roic_now


def sustainable_growth_cap(roic_now, roic_fallback=None):
    """Growth ceiling for the high-growth stage: g <= ROIC, because reinvestment
    above 100% of earnings needs outside capital, and the payout term
    max(0, 1 - g/ROIC) would otherwise make the excess growth free.

    When ROIC is unmeasurable (e.g. negative invested capital at a cash-rich firm)
    the cap falls back to `roic_fallback`, the terminal ROIC, rather than the full
    GROWTH_CAP: the firms we cannot measure must not get the most generous growth."""
    if roic_now is None or roic_now <= 0:
        if roic_fallback and roic_fallback > 0:
            return min(GROWTH_CAP, roic_fallback)
        return GROWTH_CAP
    return min(GROWTH_CAP, roic_now)


# SBC is a real expense charged through DILUTION of the forward EPS, not a score
# penalty. The measured diluted share-count growth is primary; SBC$ / market cap is
# only a fallback for filers with no share-count series (IFRS), because it counts
# gross grants (not net of buybacks) and doubles when the stock halves.
SBC_DILUTION_CAP = 0.06
SBC_DILUTION_FLAG_AT = 0.015
# Dilution is measured over up to this many years so one buyback-heavy or
# acquisition-heavy year cannot set the whole forward assumption.
DILUTION_LOOKBACK_YEARS = 3


def share_count_growth(shares_annuals, years=DILUTION_LOOKBACK_YEARS):
    """Actual annual growth in the diluted share count; negative when buybacks
    exceed grants. Returns (rate, label) or (None, None) when the history is too
    short."""
    s = [x for x in (shares_annuals or []) if isinstance(x, (int, float)) and x > 0]
    if len(s) < 2:
        return None, None
    n = min(years, len(s) - 1)
    rate = (s[0] / s[n]) ** (1.0 / n) - 1
    return rate, f"actual diluted share count, {n}y CAGR"


def sbc_dilution_rate(sbc, market_cap):
    """Fallback dilution proxy for filers with no share-count series (IFRS)."""
    if not sbc or sbc <= 0 or not market_cap or market_cap <= 0:
        return None
    return min(SBC_DILUTION_CAP, sbc / market_cap)


def dilution_rate(f, market_cap):
    """Annual share-count growth to charge against a forward EPS.

    Real history first, SBC proxy only when there is none. Clamped at 0 on the low
    side for VALUATION purposes: a buyback programme is a capital-allocation choice
    that can stop at any time, so crediting negative dilution would capitalise a
    discretionary policy into perpetuity. Returns (rate, label)."""
    real, label = share_count_growth(getattr(f, "shares_diluted_annuals", None))
    if real is not None:
        return max(0.0, min(SBC_DILUTION_CAP, real)), label + (
            " (floored at 0: net buybacks are discretionary, not capitalised)" if real < 0 else "")
    proxy = sbc_dilution_rate(getattr(f, "sbc", None), market_cap)
    if proxy is None:
        return None, None
    return proxy, "SBC / market cap proxy (no share-count history filed)"


def dilute(eps, rate, years=1):
    """EPS after `years` of SBC dilution. Identity when the rate is unknown."""
    if eps is None or not rate:
        return eps
    return eps / (1 + rate) ** years


def terminal_roic(roic_now, wacc_val, sector_cap=None, moat=None, own_median=None):
    """Stable-phase ROIC under Damodaran's terminal rules: excess returns fade, a
    durable moat keeps a modest part of its spread, and the cost of capital is the
    floor. So: keep half of today's spread, never above the industry ceiling, never
    above today's ROIC, never below the cost of capital.

    `sector_cap` is Damodaran's industry ROIC (sources/damodaran.py); without it the
    ceiling is ROIC_TERMINAL = 15%, close to his market-wide adjusted figure."""
    cap = sector_cap if (sector_cap and sector_cap > 0) else ROIC_TERMINAL
    if moat is not None and wacc_val is not None and wacc_val > 0:
        # D2 / D22 (audit 2026-12-12): the stable-phase return follows the measured moat.
        # none: excess returns are competed away, ROIC = the stable cost of capital.
        # narrow: the industry's return, never above the firm's own.
        # wide: up to WIDE_TERMINAL_PREMIUM over the industry, never above the firm's own.
        # Both: no more than config.MOAT_EXCESS_CAP over the cost of capital, once measured.
        # The cost of capital is the floor in every case.
        if moat == "none":
            return wacc_val
        own = roic_now if (roic_now is not None and roic_now > 0) else cap
        if own_median is not None and own_median > 0:
            # D30: one good year is not the steady state: the lower of today's ROIC and
            # its 5-year median (on today's adjusted basis)
            own = min(own, own_median)
        top = cap + (WIDE_TERMINAL_PREMIUM if moat == "wide" else 0.0)
        durable = config.MOAT_EXCESS_CAP.get(moat)
        if durable is not None:
            top = min(top, wacc_val + durable)
        return max(wacc_val, min(own, top))
    if roic_now is None or wacc_val is None or wacc_val <= 0:
        # No ROIC to fade from: start at the market-average default and let the
        # industry figure only pull it down (an industry ROIC of 77% would be a gift).
        # The cost-of-capital floor still holds, because the growth cap and the
        # high-growth ROIC fall back to this number too.
        base = min(cap, ROIC_TERMINAL)
        return base if wacc_val is None or wacc_val <= 0 else max(wacc_val, base)
    half = wacc_val + 0.5 * max(0.0, roic_now - wacc_val)
    return max(wacc_val, min(roic_now, cap, half))


def stable_exit_pe(g_st, ke, roic_st):
    """Justified STABLE-period P/E (Damodaran, Gordon form):
    PE = payout_st * (1+g_st) / (Ke - g_st), payout_st = 1 - g_st/ROIC_st.
    The exit multiple of the Future Value Projection."""
    if ke is None or g_st is None or ke <= g_st:
        return None
    payout = max(0.0, 1 - g_st / roic_st) if roic_st else 0.0
    return payout * (1 + g_st) / (ke - g_st)


def future_value_projection(eps0, growth, ke, exit_pe, payout=0.0):
    """PV of the dividends paid in years 1-5 plus the year-5 price (EPS_5 x exit P/E).
    `payout` is the high-growth payout 1 - g/ROIC; leaving the dividends out undervalued
    the projection by ~10% at g = 20% against the full DDM."""
    if eps0 is None or eps0 <= 0 or exit_pe is None:
        return None
    pe = _clamp(exit_pe, PE_FLOOR, PE_CEIL)     # same band as the PEG path
    div = sum(eps0 * (1 + growth) ** t * max(0.0, payout or 0.0) / (1 + ke) ** t
              for t in range(1, 6))
    return div + (eps0 * (1 + growth) ** 5 * pe) / (1 + ke) ** 5


# implied CAGR / actual growth -> how hard the priced-in growth is to reach
ACCELERATION_VERDICTS = [(5.0, "Exceptional"), (3.0, "Aggressive"), (1.5, "Ambitious"),
                         (-1e9, "Plausible")]


def _rdcf_verdict(base, why, a1, accel):
    """Reverse-DCF verdict from the implied CAGR `base` and the actual growth a1."""
    if base is None:
        # a price no CAGR in the band can reach is its own verdict, not "Unknown"
        return why or "Beyond model band"
    if a1 is not None and a1 <= 0:
        return "Cannot benchmark - shrinking"
    if accel is None:
        return "Unknown"
    return _band(accel, ACCELERATION_VERDICTS)


def _implied_cagr(pv, ev):
    """Lowest revenue CAGR x in [-50%, +100%] with pv(x) >= ev. Returns (x, why-not).

    pv is unimodal in x, not monotonic: value rises while growth earns more than it
    costs, then falls as reinvestment outruns profit. So locate the peak, then bisect
    the rising branch for the least growth that justifies the price. If even the peak
    falls short of EV, no growth path does, and that is reported."""
    lo, hi = -0.50, 1.00
    plo = pv(lo)
    if plo is None:
        return None, "path not computable"
    if plo >= ev:
        return lo, None         # even permanent decline is worth more than the price
    n = 40
    vals = [(v, x) for v, x in ((pv(lo + (hi - lo) * i / n),
                                 lo + (hi - lo) * i / n) for i in range(n + 1))
            if v is not None]
    if not vals:
        return None, "path not computable"
    peak_v, peak_x = max(vals)
    if peak_v < ev:
        # Peak inside the band: a thin spread means no growth rate justifies the
        # price. Peak at the boundary: the price needs more than 100%/yr.
        if peak_x < hi - 1e-9:
            return None, (f"no growth rate justifies this price - value peaks at "
                          f"{peak_x*100:.0f}%/yr and the spread is too thin to add more")
        return None, "price implies more than 100%/yr revenue growth"
    a, b = lo, peak_x
    for _ in range(60):
        mid = (a + b) / 2
        if (pv(mid) or 0) < ev:
            a = mid
        else:
            b = mid
    return (a + b) / 2, None


def _fcff_path_pv(x, m, *, revenue, tax, g, roic_t, wacc_val, wacc_term, margin_now,
                  roic_now=None):
    """PV of the reverse-DCF FCFF path at revenue CAGR x with terminal operating
    margin m. The margin ramps linearly from margin_now to m (flat when None), and the
    return on new capital from the firm's own ROIC to the terminal one (Damodaran
    fades excess returns; charging a 34%-ROIC firm a 15% ROIC's reinvestment for all
    ten years read its implied growth as harsher than the market's)."""
    if m <= 0:
        return None
    # Reinvestment is x/ROIC with x the REVENUE CAGR, uncapped. Under a constant
    # sales-to-capital ratio dCapital = Capital * x, so reinvest = x / ROIC exactly;
    # margin expansion costs no capital. Above x = ROIC the growth is funded with
    # outside capital and FCFF goes negative, which keeps FCFF strictly decreasing
    # in x (a cap would make growth above it free).
    r0 = roic_now if (roic_now and roic_now > roic_t) else roic_t
    reinvest_t = min(0.8, g / roic_t)
    pv = 0.0
    rev_t = revenue
    for t in range(1, REVERSE_HORIZON + 1):
        roic_y = r0 + (roic_t - r0) * (t / REVERSE_HORIZON)
        reinvest = max(0.0, x / roic_y) if x > 0 else 0.0
        rev_t *= (1 + x)
        m_t = m if margin_now is None else margin_now + (m - margin_now) * (t / REVERSE_HORIZON)
        # A loss year gives negative FCFF and the solver must see it. Reinvestment
        # is a dollar outlay sized at the TERMINAL margin, never NOPAT_t * reinvest:
        # with reinvest > 1, a negative NOPAT times (1 - reinvest) books a loss year
        # as positive cash.
        nopat_t = rev_t * m_t * (1 - tax if m_t > 0 else 1.0)
        reinvest_cash = rev_t * m * (1 - tax) * reinvest
        fcff = nopat_t - reinvest_cash
        pv += fcff / (1 + wacc_val) ** t
    fcff_next = rev_t * (1 + g) * m * (1 - tax) * (1 - reinvest_t)
    tv = fcff_next / (wacc_term - g)          # perpetuity at the STABLE rate...
    return pv + tv / (1 + wacc_val) ** REVERSE_HORIZON   # ...discounted back at the risky one


def reverse_dcf(price, shares, revenue, rev_1y, total_debt, cash, wacc_val, g, tax, margin,
                wacc_term=None, roic_term=None, market_cap=None, margin_now=None,
                actual_growth=None, roic_now=None, senior_claims=0.0,
                nonoperating_assets=0.0):
    """Full-path reverse DCF: solve the revenue CAGR x such that PV(FCFF years 1..H)
    + PV(terminal value) = enterprise value, i.e. what growth the market prices in.

    The terminal value is 90-97% of PV here, so the terminal phase decides the
    answer: `wacc_term` capitalizes the perpetuity (Ke at a stable-growth beta) and
    `roic_term` prices the reinvestment. Both default to the current WACC / 15%.

    The operating margin ramps linearly from `margin_now` to the terminal `margin`
    over the horizon (as young_dcf does), so a loss-maker is not credited with the
    terminal margin from year 1. With margin_now=None it is held flat at `margin`.

    `market_cap` should be the one the WACC weights were built from, so EV prices
    the same firm as the discount rate (price x shares is the wrong unit for a
    depositary listing)."""
    wacc_term = wacc_val if wacc_term is None else wacc_term
    roic_t = roic_term if (roic_term and roic_term > 0) else ROIC_TERMINAL
    if not (price and shares and revenue) or wacc_val <= g or wacc_term <= g:
        return {"triggered": False}
    mcap = market_cap if (market_cap and market_cap > 0) else price * shares
    ev = (mcap + (total_debt or 0) - (cash or 0) - (nonoperating_assets or 0)
          + (senior_claims or 0))

    def implied(m):
        if m <= 0 or ev <= 0:
            return None, "no margin / no enterprise value"
        return _implied_cagr(lambda x: _fcff_path_pv(
            x, m, revenue=revenue, tax=tax, g=g, roic_t=roic_t, wacc_val=wacc_val,
            wacc_term=wacc_term, margin_now=margin_now, roic_now=roic_now), ev)

    base, why = implied(margin)
    # P3-1 clock trap: `revenue` is TTM while `rev_1y` is the fiscal year BEFORE the
    # last completed one, so revenue / rev_1y spans ~21 months and overstates growth,
    # making the verdict too forgiving. The engine passes the FY-over-FY rate the
    # Demand pillar scores; the ratio is only a fallback for direct callers.
    a1 = actual_growth if actual_growth is not None else (
        (revenue / rev_1y - 1) if rev_1y else None)
    accel = (base / a1) if (base and a1 and a1 > 0) else None
    out_of_band = base is None
    # How far past self-funding the price sits, as a ratio: implied CAGR slightly
    # above terminal ROIC is normal for any growth name.
    fund_ratio = None if (base is None or not roic_t) else round(base / roic_t, 2)
    sens = {}
    for k, dm in (("bear", -0.05), ("base", 0.0), ("bull", 0.05)):
        x, _ = implied(margin + dm)
        sens[k] = round(x * 100, 1) if x else None
    return {"triggered": True, "enterprise_value": round(ev, 0),
            "implied_cagr_pct": round(base * 100, 1) if base else None,
            "actual_1y_pct": round(a1 * 100, 1) if a1 is not None else None,
            "acceleration": round(accel, 2) if accel else None,
            "verdict": _rdcf_verdict(base, why, a1, accel),
            "out_of_band": out_of_band,
            "funding_ratio": fund_ratio, "roic_terminal_pct": round(roic_t * 100, 1),
            "sensitivity": sens}


def earnings_quality(net_income, cfo, total_assets, sbc, revenue,
                     receivables=None, receivables_prior=None, revenue_prior=None,
                     revenue_growth=None):
    """Accrual-quality verdict: cash conversion, accruals, and receivables growing
    much faster than revenue (sales not turning into cash).
    Returns (verdict, flags + disclosures, cash_conversion)."""
    if cfo is None or net_income is None:
        return None, [], None
    flags, tested = [], 0
    cc = (cfo / net_income) if net_income > 0 else None
    if cc is not None:
        tested += 1
        if cc < 0.8:
            flags.append("low cash conversion <0.8")
    if total_assets:
        tested += 1
        acc = (net_income - cfo) / total_assets
        if acc > 0.05:
            flags.append("high accruals >5% of assets")
    # SBC is charged once, through dilution of the forward EPS, so it is a disclosure
    # here and stays out of the verdict that scores (no double counting).
    disclosures = []
    if sbc is not None and revenue:
        if sbc / revenue > 0.10:
            disclosures.append(f"SBC {sbc / revenue * 100:.0f}% of revenue "
                               f"(คิดผ่าน dilution ใน forward EPS แล้ว — ไม่หักคะแนนซ้ำ)")
    # Prefer the caller's growth rate: the fallback revenue / revenue_prior is TTM over FY,
    # overstates growth, and so suppresses the receivables flag.
    rev_g = revenue_growth if revenue_growth is not None else (
        (revenue / revenue_prior - 1) if (revenue and revenue_prior) else None)
    if receivables and receivables_prior and rev_g is not None:
        tested += 1
        ar_g = receivables / receivables_prior - 1
        if ar_g > 0.10 and ar_g > rev_g + 0.15:
            flags.append(f"receivables +{ar_g*100:.0f}% vs revenue +{rev_g*100:.0f}% "
                         f"(sales not turning into cash)")
    # CLEAN is a finding: a firm none of the tests could run on (a loss-maker with no
    # total assets) is UNTESTED, which Execution scores as missing data (3.0, not 4.0)
    if not tested:
        return None, disclosures + ["earnings quality untested (no test applicable)"], cc
    verdict = "CLEAN" if not flags else "REVIEW" if len(flags) <= 2 else "LOW"
    return verdict, flags + disclosures, cc


def fade_ratio(near, far):
    """Consensus growth fade: how much of the near-term growth rate survives to the
    far year. Returns (ratio, why-not).

    Only defined for a positive near rate: a negative denominator inverts the ratio,
    scoring a company turning from decline to growth as a severe fade. Shrinking is
    already scored by the base band. Positive-to-negative still gives a negative
    ratio, correctly the worst fade."""
    if near is None or far is None:
        return None, "no consensus path"
    if near <= 0:
        return None, ("consensus near-term growth ไม่เป็นบวก — fade ไม่มีความหมาย "
                      "(การหดตัวถูกให้คะแนนที่ฐานแล้ว)")
    return far / near, None


def acquisition_intensity(acquisitions_net, revenue):
    """Cash SPENT on acquisitions as a share of revenue — the organic-growth penalty.

    `acquisitions_net` is a payment: negative means a net divestiture, which is not
    bought growth, so it reads as 0.0 (known: nothing was bought), not None.
    Returns (intensity, label)."""
    if acquisitions_net is None or not revenue:
        return None, None
    if acquisitions_net <= 0:
        return 0.0, "net divestiture — ไม่ได้ซื้อการเติบโต"
    return acquisitions_net / revenue, None


SUSTAINED_RATIO, SPIKE_RATIO, DECEL_RATIO = 0.80, 0.50, 1.30


def growth_consistency(g_1y, g_3y):
    """Is this year's growth the pace the company actually runs at?

    Compares the latest fiscal year against the 3-year CAGR ending the same year:
      3y between 80% and 130% of 1y -> the pace is genuinely sustained     +0.25
      3y <  50% of 1y               -> latest year is ~2x the run-rate     -0.5
      3y > 130% of 1y               -> DECELERATING                         0.0
    Asymmetric on purpose: a one-year spike is what misleads a band built to reward
    35%+, while deceleration is already scored by the base band on the slower year.

    Only speaks when 1-year growth is positive (a negative denominator inverts the
    comparison). Returns (adjustment, note)."""
    if g_1y is None or g_3y is None or g_1y <= 0:
        return 0.0, None
    ratio = g_3y / g_1y
    if ratio < SPIKE_RATIO:
        return -0.5, (f"3y CAGR {g_3y*100:.0f}% vs 1y {g_1y*100:.0f}% — "
                      f"ปีล่าสุดเร็วกว่าค่าเฉลี่ย {1/ratio:.1f} เท่า")
    if ratio > DECEL_RATIO:
        return 0.0, (f"3y CAGR {g_3y*100:.0f}% vs 1y {g_1y*100:.0f}% — "
                     f"ชะลอตัว (ฐานให้คะแนนปีล่าสุดไปแล้ว)")
    if ratio >= SUSTAINED_RATIO:
        return 0.25, f"3y CAGR {g_3y*100:.0f}% ~ 1y {g_1y*100:.0f}% — โตต่อเนื่องจริง"
    return 0.0, f"3y CAGR {g_3y*100:.0f}% vs 1y {g_1y*100:.0f}%"


def _r_demand(g, peer_median, acq_intensity, fade_ratio, notes, acq_label=None,
              fade_why=None, consistency_adj=0.0, consistency_note=None):
    if g is None:
        return None
    base = _band(g, [(0.35, 5.0), (0.25, 4.0), (0.15, 3.0), (0.08, 2.0), (0.0, 1.0), (-1e9, 0.0)])
    notes.append(f"D base(growth {g*100:.0f}%)={base}")
    score = base
    if acq_intensity is not None:
        pen = -1.0 if acq_intensity > 0.10 else (-0.5 if acq_intensity > 0.05 else 0.0)
        score += pen
        notes.append(f"D organic({acq_label or f'acq {acq_intensity*100:.1f}% of rev'})={pen}")
    else:
        notes.append("D organic adj=skipped(no acquisitions data)")
    if peer_median is not None:
        adj = 0.5 if g > peer_median else (-0.5 if g < peer_median * 0.8 else 0.0)
        score += adj; notes.append(f"D peer(vs {peer_median*100:.0f}%)={adj}")
    else:
        notes.append("D peer adj=skipped(no peer data)")
    if fade_ratio is not None:
        adj = -0.5 if fade_ratio < 0.4 else (0.25 if fade_ratio > 0.7 else 0.0)
        score += adj; notes.append(f"D durability(fade {fade_ratio:.2f})={adj}")
    else:
        notes.append(f"D durability adj=skipped({fade_why or 'no consensus path'})")
    if consistency_note:
        score += consistency_adj
        notes.append(f"D 3y-consistency({consistency_note})={consistency_adj}")
    else:
        notes.append("D 3y-consistency adj=skipped(<4 ปีงบ หรือ growth ไม่เป็นบวก)")
    return _clamp(_apply_budget(base, score, notes, "D"))


FCF_DURABILITY_CAGR = 2.0      # %/yr — below this in either direction reads as flat


def fcf_durability(trend_rows):
    """Does free cash flow compound across years, or was last year a good year?

    +/-0.5, needs 3+ consecutive filed years. Reads the trend strip the card draws, so
    the card and the score cannot disagree about what the cash flow did.
    Returns (adjustment, note) or (0.0, None) when there is not enough history."""
    row = next((r for r in (trend_rows or []) if r.get("key") == "fcf"), None)
    if not row or row.get("n", 0) < 3:
        return 0.0, None
    pts = [p.get("v") for p in row.get("points") or []]
    cagr = row.get("summary")
    latest = pts[-1] if pts else None
    if latest is not None and latest <= 0:
        # burning cash in the latest filed year is a fact, not a trend reading
        return -0.5, f"FCF ล่าสุดติดลบ ({row['n']}y)"
    if cagr is None:
        return 0.0, None
    if cagr > FCF_DURABILITY_CAGR:
        return 0.5, f"FCF โต {cagr:+.1f}%/ปี ({row['n']}y)"
    if cagr < -FCF_DURABILITY_CAGR:
        return -0.5, f"FCF หด {cagr:+.1f}%/ปี ({row['n']}y)"
    return 0.0, f"FCF ทรงตัว {cagr:+.1f}%/ปี ({row['n']}y)"


BEAT_MIN_QUARTERS = 3


def beat_consistency(eps_surprises):
    """Does management deliver what it told the market it would?

    An adjustment, not the Execution base (whether earnings are real comes before
    whether they beat). Asymmetric: beating is partly a guidance game (+0.25), while
    repeatedly missing is direct evidence management cannot forecast its own
    business (-0.5). 'meet' is excluded from the denominator. Needs 3+ graded
    quarters; order-independent (see pead.chronological)."""
    graded = [r.get("grade") for r in pead_mod.chronological(eps_surprises)
              if r.get("grade") in ("beat", "miss")]
    if len(graded) < BEAT_MIN_QUARTERS:
        return 0.0, None
    beats = graded.count("beat")
    rate = beats / len(graded)
    label = f"{beats}/{len(graded)} beat"
    if rate >= 0.75:
        return 0.25, f"{label} — ทำได้ตามที่บอกตลาดสม่ำเสมอ (guidance game ได้ จึงให้น้ำหนักน้อย)"
    if rate <= 0.25:
        return -0.5, f"{label} — พลาดเป้าตัวเองซ้ำ ๆ คือหลักฐานตรงว่าคาดการณ์ธุรกิจตัวเองไม่ได้"
    return 0.0, label


def _trend_roic_map(f, tax):
    """Per-year RAW ROIC map (no R&D or lease capitalization) from the trend series,
    or {} when the inputs are absent. A cyclical's years are read at their margin held
    to the peak line (returns_oi_dated, E106)."""
    try:
        return trend_mod.roic_series(returns_oi_dated(f),
                                     getattr(f, "ic_components_dated", None) or {}, tax)
    except Exception:
        return {}


def _r_execution(eq_verdict, margin_trend, inc_roic, wacc_val, notes, fcf_adj=0.0, fcf_note=None,
                 inc_src=None, skip_inc_note=False, beat_adj=0.0, beat_note=None):
    base = {"CLEAN": 4.0, "REVIEW": 3.0, "LOW": 1.5}.get(eq_verdict)
    if base is None:
        base = 3.0; notes.append("E_exec base(no earnings-quality data)=3.0")
    else:
        notes.append(f"E_exec base(EQ {eq_verdict})={base}")
    score = base
    if margin_trend:
        adj = {"up": 0.5, "flat": 0.0, "down": -0.5}.get(margin_trend, 0.0)
        score += adj; notes.append(f"E_exec margin-trend({margin_trend})={adj}")
    if inc_roic is not None and wacc_val is not None:
        inc = inc_roic - wacc_val
        adj = 1.0 if inc >= 0.10 else 0.5 if inc >= 0 else -0.5 if inc >= -0.05 else -1.0
        score += adj
        notes.append(f"E_exec incremental-ROIC(inc-spread {inc*100:.0f}%"
                     f"{', ' + inc_src if inc_src else ''})={adj}")
    elif not skip_inc_note:
        notes.append("E_exec incremental-ROIC adj=skipped(no prior op income)")
    if fcf_note:
        score += fcf_adj
        notes.append(f"E_exec FCF-durability({fcf_note})={fcf_adj}")
    else:
        notes.append("E_exec FCF-durability adj=skipped(<3 consecutive filed years)")
    if beat_note:
        score += beat_adj
        notes.append(f"E_exec beat-consistency({beat_note})={beat_adj}")
    else:
        notes.append(f"E_exec beat-consistency adj=skipped(<{BEAT_MIN_QUARTERS} graded quarters)")
    return _clamp(_apply_budget(base, score, notes, "E_exec"))


# upper bound is 1.0 on purpose: the correction may only ever lower a score
NORMALIZE_FACTOR_MIN, NORMALIZE_FACTOR_MAX = 0.6, 1.0
NORMALIZE_MIN_YEARS = 4


def normalized_roic(roic_used, roic_map):
    """Damp a one-year ROIC toward its own multi-year median before scoring it.

    Basis trap: the map is RAW ROIC while `roic_used` is R&D- and lease-adjusted, so
    the map supplies only the SHAPE (median/latest), applied to the adjusted level.

    One-sided: applied only when it lowers the score. Median normalization suits
    cyclical noise, not a monotone decline, which the ROIC-trend leg already scores.
    Factor clamped to [0.6, 1.0]; needs 4+ contiguous years.
    Returns (normalized_roic, note) or (roic_used, None)."""
    if roic_used is None or roic_used <= 0 or len(roic_map or {}) < NORMALIZE_MIN_YEARS:
        return roic_used, None
    # Contiguous years only: a median reaching back across a filing gap normalises
    # against a different business.
    _win = trend_mod._window(roic_map, years=5)
    vals = [roic_map[d]["roic"] for d in _win]
    if len(vals) < NORMALIZE_MIN_YEARS:
        return roic_used, None
    latest = vals[-1]
    if latest <= 0:
        return roic_used, None
    med = sorted(vals)[len(vals) // 2] if len(vals) % 2 else sum(sorted(vals)[len(vals) // 2 - 1:
                                                                            len(vals) // 2 + 1]) / 2
    raw = med / latest
    if raw >= 1.0 - 0.02:
        # latest year at or below its own median: nothing to damp
        return roic_used, None
    factor = max(NORMALIZE_FACTOR_MIN, min(NORMALIZE_FACTOR_MAX, raw))
    out = roic_used * factor
    return out, (f"ROIC normalized {roic_used*100:.1f}% -> {out*100:.1f}% "
                 f"(ปีล่าสุด {latest:.1f}% vs median {len(vals)}y {med:.1f}% = {factor:.2f}x)")


CAP_MIN_YEARS = 4
SECTOR_BEAT, SECTOR_LAG = 1.5, 0.7
# Cap on the NET adjustment per pillar, so stacked adjustments cannot outweigh the
# base band. 2.0 because D could already stack organic (-1.0) + peer (-0.5) + fade
# (-0.5) = -2.0; a tighter budget would silently re-rate existing answers.
ADJ_BUDGET = 2.0


def _apply_budget(base, score, notes, pillar):
    """Clamp the NET adjustment to +/-ADJ_BUDGET and say so when it binds."""
    if base is None:
        return score
    net = score - base
    if abs(net) <= ADJ_BUDGET + 1e-9:
        return score
    capped = base + (ADJ_BUDGET if net > 0 else -ADJ_BUDGET)
    notes.append(f"{pillar} adjustment budget: net {net:+.2f} capped to "
                 f"{ADJ_BUDGET if net > 0 else -ADJ_BUDGET:+.2f} (base ต้องเป็นคำตอบหลัก)")
    return capped


def competitive_advantage_period(roic_map, wacc_val, years=5):
    """How many of the last N fiscal years did the business out-earn its capital?
    The duration of the moat, next to its size.

    Uses TODAY's WACC as the hurdle for every past year, a consistent question
    rather than what each year faced. Contiguous years only.
    Returns (adjustment, note), +/-0.5."""
    if not roic_map or not wacc_val or wacc_val <= 0:
        return 0.0, None
    win = trend_mod._window(roic_map, years=years)
    if len(win) < CAP_MIN_YEARS:
        return 0.0, None
    hurdle = wacc_val * 100
    above = sum(1 for d in win if roic_map[d]["roic"] > hurdle)
    n = len(win)
    if above == n:
        return 0.5, f"{above}/{n} ปี ROIC > WACC — excess return ต่อเนื่องทุกปี"
    if above <= 1:
        return -0.5, f"{above}/{n} ปี ROIC > WACC — แทบไม่เคยชนะต้นทุนทุน"
    if above <= n // 2:
        return -0.25, f"{above}/{n} ปี ROIC > WACC — ชนะไม่ถึงครึ่ง"
    return 0.0, f"{above}/{n} ปี ROIC > WACC"


# moat -> (years at full growth / WACC, years until the stable state) in the FCFF DCF.
# Narrow is the long-standing 5 + 5. [JUDG] lengths; the card shows the value at 5 + 5.
# Wide is 7 + 5 and needs ROIC above WACC by WIDE_SPREAD in every one of the last 5
# years: on the live book (2026-11-07) a plain ROIC > WACC test with 7 + 8 rated 12 of
# 21 names wide and lifted ORCL +66%, MELI +52% (user decision: both tightened).
MOAT_PERIODS = {"none": (3, 8), "narrow": (5, 10), "wide": (7, 12)}
WIDE_SPREAD = 0.05


def moat_class(roic_map, wacc_val, years=5, asset_light=()):
    """(class, note) from the competitive advantage period: every one of the last 5
    fiscal years above today's WACC + WIDE_SPREAD = wide, 2 or fewer above WACC = none,
    else narrow. (None, None) with fewer than CAP_MIN_YEARS contiguous years.
    `asset_light`: year ends with positive operating income on zero or negative invested
    capital (trend.asset_light_years), counted as beating both hurdles (D29)."""
    if not wacc_val or wacc_val <= 0 or not (roic_map or asset_light):
        return None, None
    light = dict(asset_light or {})
    roic_map = roic_map or {}
    dates = set(roic_map) | set(light)

    def beats(d, hurdle):
        return light[d] if d in light else roic_map[d]["roic"] > hurdle * 100
    win = trend_mod._window(dates, years=years)
    if len(win) < CAP_MIN_YEARS:
        return None, None
    above = sum(1 for d in win if beats(d, wacc_val))
    wide = sum(1 for d in win if beats(d, wacc_val + WIDE_SPREAD))
    n = len(win)
    cls = "wide" if (wide == n and n >= 5) else "none" if above <= 2 else "narrow"
    hi, tot = MOAT_PERIODS[cls]
    nl = sum(1 for d in win if light.get(d))
    return cls, (f"{above}/{n} ปี ROIC > WACC, {wide}/{n} ปี > WACC + {WIDE_SPREAD * 100:.0f}%"
                 + (f" (รวม {nl} ปีที่กำไรบวกบนเงินลงทุนสุทธิ ≤ 0)" if nl else "")
                 + f" → moat {cls}: โต {hi} ปี + fade ถึงปี {tot}")


def wide_moat_margin(f, wacc_val):
    """Points between the weakest of the 5 fiscal years' ROIC and the wide hurdle (today's WACC
    + WIDE_SPREAD): how far WACC can rise before a wide moat reads narrow. None when a year
    cannot be measured."""
    roic_map = _trend_roic_map(f, f.tax_rate) or {}
    light = trend_mod.asset_light_years(returns_oi_dated(f), getattr(f, "ic_components_dated", None) or {}) or {}
    win = trend_mod._window(set(roic_map) | set(light), years=5)
    got = [roic_map[d]["roic"] for d in win if d not in light]
    return min(got) - (wacc_val + WIDE_SPREAD) * 100 if got and len(win) >= 5 else None


def sector_relative(roic_used, sector_roc):
    """Is this return good FOR ITS INDUSTRY (Damodaran's industry ROC)?

    Basis caveat: the industry figure is not lease- or R&D-adjusted, unlike our ROIC,
    so this leans harsh; hence the wide 1.5x / 0.7x thresholds.
    E142: a ROIC at or below 0 lags a positive industry ROC (-0.5): it is at or below
    0.7x of it trivially. K5 left it silent, so on ABBV's margin ladder Economics read
    0.5 at ROIC -1.6% and 0.0 from -0.8% to +4%. An industry ROC at or below 0 gives no
    yardstick: silent.

    Returns (adjustment, note)."""
    if roic_used is None or not sector_roc or sector_roc <= 0:
        return 0.0, None
    if roic_used <= 0:
        return -0.5, (f"ROIC {roic_used*100:.0f}% ≤ 0 เทียบอุตสาหกรรม ({sector_roc*100:.0f}%) — ต่ำกว่าเพื่อน")
    ratio = roic_used / sector_roc
    if ratio >= SECTOR_BEAT:
        return 0.5, f"ROIC {roic_used*100:.0f}% = {ratio:.1f}x ของอุตสาหกรรม ({sector_roc*100:.0f}%)"
    if ratio <= SECTOR_LAG:
        return -0.5, f"ROIC {roic_used*100:.0f}% = {ratio:.1f}x ของอุตสาหกรรม ({sector_roc*100:.0f}%) — ต่ำกว่าเพื่อน"
    return 0.0, f"ROIC {roic_used*100:.0f}% ~ อุตสาหกรรม ({sector_roc*100:.0f}%)"


def _r_economics(spread, roic_delta, notes, cap_adj=0.0, cap_note=None,
                 sector_adj=0.0, sector_note=None):
    """Economics pillar: the LEVEL of the ROIC-WACC spread, adjusted for its TREND.

    `roic_delta` is the caller's like-for-like FY0-vs-FY1 ROIC change (WACC cancels,
    so it equals the spread change); the headline spread is TTM and may be
    R&D-adjusted, so it must not be differenced against a prior-year spread here."""
    if spread is None:
        return None
    base = _band(spread, [(0.20, 5.0), (0.10, 4.0), (0.05, 3.0), (0.0, 2.0), (-0.05, 1.0), (-1e9, 0.0)])
    notes.append(f"E_econ base(spread {spread*100:.1f}%)={base}")
    score = base
    if roic_delta is not None:
        adj = 0.5 if roic_delta > 0.02 else (-1.0 if (roic_delta < -0.02 and spread < 0.05)
                                             else -0.5 if roic_delta < -0.02 else 0.0)
        score += adj
        notes.append(f"E_econ 1y-ROIC-trend(FY0 vs FY1, d {roic_delta*100:+.1f}pp)={adj}")
    else:
        notes.append("E_econ spread-trend adj=skipped(no like-for-like prior ROIC)")
    if cap_note:
        score += cap_adj
        notes.append(f"E_econ CAP({cap_note})={cap_adj}")
    else:
        notes.append(f"E_econ CAP adj=skipped(<{CAP_MIN_YEARS} ปีงบต่อเนื่อง)")
    if sector_note:
        score += sector_adj
        notes.append(f"E_econ sector-relative({sector_note})={sector_adj}")
    else:
        notes.append("E_econ sector-relative adj=skipped(no Damodaran industry ROC)")
    return _clamp(_apply_budget(base, score, notes, "E_econ"))


def fcf_yield_adj(trend_rows, enterprise_value, wacc_val):
    """A second, independent read on cheapness for the Price pillar: FCF / EV against
    WACC, a firm-level cash flow against a firm-level required return.

    Reads FCF off the trend strip the card draws. Deliberately harsh on a heavy
    investor; Demand and Economics credit that spending. Bounded at +/-0.5.
    Returns (adjustment, note) or (0.0, None) when it cannot be measured."""
    row = next((r for r in (trend_rows or []) if r.get("key") == "fcf"), None)
    if not row or not row.get("points") or not enterprise_value or enterprise_value <= 0:
        return 0.0, None
    if not wacc_val or wacc_val <= 0:
        return 0.0, None
    fcf = row["points"][-1]["v"]
    if fcf is None:
        return 0.0, None
    y = fcf / enterprise_value
    if y <= 0:
        return -0.5, f"FCF yield ติดลบ (FCF {fcf/1e9:.1f}B) — ราคาไม่มีกระแสเงินสดรองรับ"
    ratio = y / wacc_val
    if ratio >= 1.0:
        adj = 0.5
    elif ratio >= 0.6:
        adj = 0.25
    elif ratio >= 0.3:
        adj = 0.0
    else:
        adj = -0.25
    return adj, f"FCF yield {y*100:.1f}% vs WACC {wacc_val*100:.1f}% ({ratio:.2f}x)"


def _r_price(fv_anchor, price, notes, fcf_adj=0.0, fcf_note=None, uncertainty=None):
    if fv_anchor is None or not price or fv_anchor <= 0:
        # No point fair value: an FCF yield is still a cheapness opinion, scored
        # around neutral because the margin-of-safety half is missing.
        if fcf_note:
            score = _clamp(NEUTRAL_SCORE + fcf_adj * 2)      # +/-1.0 around neutral
            notes.append(f"P base=no point fair value; scored on cash alone "
                         f"({fcf_note})={score}")
            return score
        notes.append("P base=skipped(no point fair value, no FCF either)")
        return None
    # Margin of safety divides by VALUE, not price (dividing by price is upside and
    # skews the bands asymmetrically).
    mos = (fv_anchor - price) / fv_anchor
    b5, b4, b3, b2 = uncertainty_mod.bands(uncertainty)
    # E98's Low bands over the fair value for a cyclical at a peak are retired (E107):
    # since E105 the range is built on the capped start margin and every cyclical's MC
    # reaches its trough, so a bigger peak no longer widens it, and the switch at the
    # peak line was itself a cliff (MU with consensus: BUY just under, Accumulate over).
    rated = (uncertainty or {}).get("rating") or "Unrated"
    base = _band(mos, [(b5, 5.0), (b4, 4.0), (b3, 3.0), (b2, 2.0), (-1e9, 1.0)])
    notes.append(f"P base(margin-of-safety {mos*100:+.0f}% of value, uncertainty {rated}"
                 + f": 5 at >= {b5*100:.0f}%, 4 at >= {b4*100:.0f}%)={base}")
    score = base
    # The firm's own 5-year P/E range no longer moves P (user decision 2026-10-19):
    # Damodaran compares a multiple with fundamentals and the sector, not with the firm's
    # past, and GAAP EPS history (impairments) made acquisitive pharma look cheap. The
    # percentile is still computed for display.
    if fcf_note:
        score += fcf_adj
        notes.append(f"P FCF-yield({fcf_note})={fcf_adj}")
    else:
        notes.append("P FCF-yield adj=skipped(no FCF series or no enterprise value)")
    return _clamp(_apply_budget(base, score, notes, "P"))


NEUTRAL_SCORE = 2.5     # midpoint of the 0-5 band: "we did not find out", not "it is bad"
NO_CONSENSUS_BADGE = "ไม่มี consensus รองรับ"


_D = _decimal.Decimal


def _q2(d):
    """Half-up to two places, as a float. `round()` cannot be used: it resolves a tie by
    the binary representation, which is why 1.325 and 2.575 rounded differently on two
    machines running identical code."""
    return float(d.quantize(_D("0.01"), rounding=_decimal.ROUND_HALF_UP))


NOT_RATED = "NOT RATED"
STORY_VALUE_SHARE = 0.10             # a value under this share of the price is not a
                                     # rating: the price rests on a story the inputs lack
TERMINAL_SHARE_UNRATABLE = 100.0     # % of value in the terminal: past this the
                                     # explicit years subtract value - no rating holds
# Mirrors sources/sec_edgar.GAP_FLAG / VALUE_DRIVING_TTM: the flag text is the
# contract between the two (tests pin both ends). Parsed, not substring-matched: the
# engine's own "NOT RATED: TTM incomplete - ..." flag is persisted with the facts and
# a sporadic item (restructuring_ttm) in an older wording must not rate a row out.
_TTM_GAP_RE = re.compile(r"^TTM: quarters not contiguous \((\w+)\)$")
_VALUE_DRIVING_TTM = ("revenue", "operating_income", "net_income", "cfo", "capex")


def _ttm_gaps(f):
    """The source's TTM-gap flags on fields the fair value is built from."""
    driving = set(_VALUE_DRIVING_TTM)
    if str((getattr(f, "provenance", None) or {}).get("operating_income", "")).startswith(
            "sec-derived (EBIT = pretax + interest)"):
        driving.add("interest_expense")
    out = []
    for x in getattr(f, "flags", None) or []:
        m = _TTM_GAP_RE.match(str(x))
        if m and m.group(1) in driving:
            out.append(str(x))
    return out


REIT_SIC = 6798
HOLDING_SIC = (6719, 6799)


def unfit_for_dcf(f):
    """D33 (audit 2026-12-13): a business Damodaran does not value on FCFF, and the app
    has no model for yet: a REIT (FCFE / dividends against its property NAV) and a holding
    company (sum of the parts). The row is NOT RATED with the reason, not given a value
    from the wrong model. None when the firm fits."""
    sic = getattr(f, "sic", None)
    code = sic[0] if isinstance(sic, (list, tuple)) and sic else sic
    try:
        code = int(str(code)[:4])
    except (TypeError, ValueError):
        code = None
    ind = (getattr(f, "damodaran_industry", None) or "").lower()
    if code == REIT_SIC or ind.startswith("r.e.i.t"):
        return "REIT - valued on FCFE / dividends against property NAV, no model in the app yet"
    if code in HOLDING_SIC or ind == "diversified":
        return "holding company - valued as the sum of its parts, no model in the app yet"
    return None


def not_rated_reasons(unc, anc, f):
    """Why this row cannot carry a rating (empty = it can). Any one is enough: the
    value is under 10% of the price; the value range is Extreme; the fair value is the
    liquidation floor, not a going concern; the primary model puts over 100% of its value
    in the terminal; or a value-driving TTM field had no value because its quarters were
    not contiguous. The recommendation and the composite are withheld (B1, E125); the pillars stay shown."""
    out = []
    if (unc or {}).get("rating") == "Extreme":
        out.append("uncertainty Extreme - the value range is too wide to rate")
    method = (anc.method if anc else None) or ""
    young = method.startswith("Young-Company")
    y = (anc.ydcf if anc else None) or {}
    if young and y.get("floored"):
        out.append("fair value is the liquidation floor, not a going-concern value")
    if anc and anc.value is not None and f.price and anc.value < STORY_VALUE_SHARE * f.price:
        out.append(f"fair value ${anc.value:g} is {anc.value / f.price * 100:.0f}% of the price: the market "
                   "prices a story these inputs do not contain - check growth and margin")
    share = (y.get("terminal_share_of_value_pct") if young
             else ((anc.dcf or {}).get("terminal_share_pct") if anc and method == "FCFF DCF"
                   else None))
    if share is not None and share > TERMINAL_SHARE_UNRATABLE:
        out.append(f"terminal value is {share:g}% of the value (> {TERMINAL_SHARE_UNRATABLE:g}%)")
    unfit = unfit_for_dcf(f)
    if unfit:
        out.append(unfit)
    gaps = _ttm_gaps(f)
    if gaps:
        out.append("TTM incomplete - " + "; ".join(gaps))
    # a DCF whose Bear / Base / Bull could not be built has no measured range, so the
    # "Unrated" bands must not stand in for one: APPS (approximate facts) went NOT RATED
    # -> HOLD on a router flip whose FCFF row had no scenarios (m1)
    if (method == "FCFF DCF" or young) and (unc or {}).get("rating") in (None, "Unrated"):
        out.append("no value range - the scenarios could not be built on the primary model")
    return out


_RECO_RANK = {"SELL / AVOID": 0, "HOLD": 1, "HOLD / Accumulate": 2, "BUY": 3}


def _signal(reco):
    if reco is None or reco == NOT_RATED:
        return None
    return "BUY" if reco == "BUY" else "HOLD" if reco.startswith("HOLD") else "SELL"


class DeepV82Engine(DeepEngine):
    version = "8.2"

    def evaluate(self, facts, rf=0.045):
        """Run the valuation stages in order. Each stage appends to f.flags and to
        `notes` (the breakdown drawer) as it goes, so the call order is the order
        those lines appear on the card."""
        f, notes = facts, []
        ctype = _company_type(f)
        cap = _capital(f, rf, notes, ctype)
        _nonop_note(f, ctype)
        acq, fcff = _reinvestment(f, cap.nopat, ctype)
        gr = _growth(f, cap, acq, rf, ctype)
        dil = _dilution(f, cap.mcap)
        pv = _point_values(f, cap, gr, dil.fwd_eps)
        pi = _priced_in(f, cap, gr, rf, ctype)
        anc = _anchor(f, cap, fcff, gr, dil.rate, pv, pi, rf, ctype)
        pi = _young_priced_in(f, pi, anc, gr)
        range_low, range_high, fv_disagreement = _fv_range(f, anc)
        ex = _execution_inputs(f, cap, acq, gr, notes, ctype)
        # the value range sets how deep a discount the Price pillar asks for
        priced_in, scen = _cross_checks(f, cap, gr, ctype, rf, anc)
        _cycle_turn_verdict(f, pi.rdcf, priced_in)
        unc = uncertainty_mod.assess(
            scen, anc.ydcf,
            floor="Very High" if anc.method.startswith("Young-Company") else None)
        if _no_consensus(f, anc.value):
            # D24: no analyst revenue path - one notch more uncertainty is the only haircut
            unc = uncertainty_mod.bump(unc, "no consensus")
            if unc.get("bumped_from"):
                _add_flag(f, (f"{NO_CONSENSUS_BADGE}: uncertainty {unc['bumped_from']} -> "
                              f"{unc['rating']}, so the rating needs MoS >= "
                              f"{unc['add_min_mos']*100:.0f}% for BUY"))
        fv_scored = anc.value
        young_w = _young_uncertain_w(anc, f)
        scores = _pillars(f, cap, gr, pv, fv_scored, ex, notes, ctype,
                          young_uncertain=young_w,
                          uncertainty=unc)
        reco = _overall(f, scores, notes, unc, anc, fv_scored=fv_scored, cap=cap)

        # EVA on ONE basis: the measured return on the capital it was measured on
        # (R&D-capitalized ROIC x R&D-capitalized capital). The median-damped scoring
        # spread x raw capital mixed two bases and read ~43% low for R&D-heavy names.
        ic_basis = cap.ic_val
        eva = ((cap.roic_used - cap.wacc) * ic_basis
               if (cap.roic_used is not None and ic_basis and ic_basis > 0) else None)
        v = Valuation(
            version=self.version, **scores,
            recommendation=reco, signal=_signal(reco),
            anchor_method=anc.method, anchor_value=_round_nonzero(anc.value),
            range_low=_round_nonzero(range_low), range_high=_round_nonzero(range_high),
            fv_peg=_round_nonzero(anc.fv_peg), fv_fvp=_round_nonzero(anc.fv_fvp),
            fv_dcf=_round_nonzero((anc.dcf or {}).get("per_share")),
            fv_excess_return=_round_nonzero((anc.exret or {}).get("per_share")),
            company_type=ctype.value, dcf=anc.dcf or {}, excess_return=anc.exret or {},
            reverse_dcf=pi.rdcf, young_dcf=anc.ydcf or {},
            cost_of_equity=round(cap.ke, 4),
            eva=round(eva, 0) if eva is not None else None,
            eq_verdict=ex.eq_verdict,
            subscores={"breakdown": notes},
            key_metrics=_key_metrics(f, cap, gr, dil, pv, pi, ex, fv_disagreement, ctype, anc),
            flags=list(f.flags))
        v.priced_in, v.scenarios, v.uncertainty = priced_in, scen, unc
        v.key_metrics["labels"] = _labels(f, cap, gr, ex, unc, ctype)
        v.key_metrics["data_dates"] = data_dates(f)
        v.key_metrics["cycle_check"] = cycle_cross_check(f)
        for d in v.key_metrics["data_dates"]:
            if d["stale"]:
                v.flags.append(f"ข้อมูลเก่า: {d['label']} ณ {d['date']} ({d['age_days']} วัน, เกิน {d['max_days']} วัน)")
        fv_outlier_mod.mark(v)
        v.expected_return = _expected_return(f, cap, gr, ctype, rf, anc)
        try:
            v.verdict = _verdict(f, v)
        except Exception as e:                       # guard: never let a verdict typo/bad field crash a ticker
            v.verdict = (f"{v.recommendation or 'N/A'} - verdict unavailable ({type(e).__name__})").strip()
        return v


# D35 (audit 2026-12-13): how old each input family may be before the card says so
# (app rules): a close older than a week, a TTM period older than a 10-Q / 20-F cycle,
# a consensus older than the 30-day last-good reuse
# ERP: Damodaran posts it on the 1st of each month and the app reads it weekly (D13), so
# past 45 days the read has failed for a month: the card says so and keeps the last value
DATA_MAX_AGE = {"price": 7, "financials": 200, "consensus": 30, "erp": 45}


def data_dates(f, today=None):
    """[{key, label, date, age_days, max_days, stale}] for the price, the period the
    financials end on, the consensus read and the ERP: the card prints them, so no number
    is shown without the day it describes."""
    today = today or datetime.date.today()
    out = []

    def add(key, label, day, max_days):
        try:
            d = datetime.date.fromisoformat(str(day)[:10])
        except (TypeError, ValueError):
            return
        age = (today - d).days
        out.append({"key": key, "label": label, "date": d.isoformat(), "age_days": age,
                    "max_days": max_days, "stale": max_days is not None and age > max_days})
    m = re.search(r"(\d{4}-\d{2}-\d{2})", str((getattr(f, "provenance", None) or {}).get("price") or ""))
    add("price", "ราคาปิด", m.group(1) if m else None, DATA_MAX_AGE["price"])
    add("financials", "งบ (สิ้นงวด TTM)", getattr(f, "fiscal_year", None), DATA_MAX_AGE["financials"])
    if consensus_growth_path(f):
        add("consensus", "consensus", getattr(f, "consensus_as_of", None), DATA_MAX_AGE["consensus"])
    add("erp", "ERP (Damodaran)", f"{config.ERP_AS_OF}-01" if config.ERP_AS_OF else None,
        DATA_MAX_AGE["erp"])
    return out


def _labels(f, cap, gr, ex, unc, ctype):
    """D26 / D27: the six quality labels (domain/labels.py). Display only."""
    from domain import labels as L
    try:
        rows = (trend_mod.build(f) or {}).get("rows")
    except Exception:
        rows = None
    ebitda = ((f.operating_income or 0) + (getattr(f, "dep_amort", None) or 0)
              if f.operating_income is not None else None)
    nd = ((cap.debt_eff or 0) - (f.cash or 0)) / ebitda if (ebitda and ebitda > 0) else None
    sbc_pct = (f.sbc / f.revenue * 100) if (getattr(f, "sbc", None) and f.revenue) else None
    fin = ctype is CompanyType.FINANCIAL
    return {"moat": L.moat(None if fin else cap.moat, cap.moat_note),
            "uncertainty": L.uncertainty(unc),
            "capital": L.capital(None if fin else ex.inc_roic, cap.wacc, ex.eq_verdict, sbc_pct),
            "health": (L.health(cap.coverage, cap.debt_eff, nd) if not fin
                       else {"value": None, "text": "ธนาคาร/ประกัน: วัดด้วยเงินกองทุน ไม่ใช่ EBIT/ดอกเบี้ย", "src": "Damodaran"}),
            "growth": L.growth(gr.rev_growth_yoy, gr.actual_3y, cap.roic_used, cap.wacc),
            "trend": L.trend(rows)}


def _cross_checks(f, cap, gr, ctype, rf, anc):
    """(priced_in, scenarios) on the anchor's own model, or ({}, {}). A cross-check
    must never kill a row."""
    try:
        if anc.method == "FCFF DCF" and f.price:
            built = _dcf_inputs(f, cap, gr, ctype, rf)
            if built:
                # the DCF's own start margin without the lease add-back: Bear and the
                # Monte Carlo shift by exactly the peak line's cap (E105), or a capped
                # start read as a huge negative lease offset and sent Bear to $0
                m_adj = _lease_ebit_addback(f, cap, rf) / f.revenue
                m_raw = built[0]["margin_now"] - m_adj
                cyc = cycle_of(f) if ctype is CompanyType.CYCLICAL else None
                pi, sc = scenarios_mod.operating(built[0], f.price, _margin_history(f), m_raw,
                                                 cycle=cyc,
                                                 margin_today=f.operating_income / f.revenue + m_adj)
                if sc and cyc is not None:
                    sc["cycle_checks"] = cycle_checks(f, built[0], cyc, anc.value)
                return pi or {}, sc or {}
        if anc.method.startswith("Young-Company") and f.price:
            pi, sc = scenarios_mod.young(anc.ydcf, f.price, getattr(f, "industry_margin", None))
            return pi or {}, sc or {}
    except Exception as e:
        _add_flag(f, f"scenario cross-check unavailable ({type(e).__name__})")
    return {}, {}


def _cycle_turn_verdict(f, rdcf, priced_in):
    """A cyclical whose price pays for a margin far below today's (on today's revenue,
    scenarios.cycle_priced) is priced for the turn. The reverse DCF's growth verdict
    ("Plausible": the implied CAGR is below last year's) misreads that as cheapness,
    so the verdict is replaced and the growth label kept beside it."""
    if not (priced_in or {}).get("cycle_priced_down") or not rdcf:
        return
    rdcf["verdict_growth"] = rdcf.get("verdict")
    rdcf["verdict"] = priced_in["cycle_verdict"]
    _add_flag(f, (f"reverse DCF: {priced_in['cycle_verdict']} - on today's revenue the price "
                  f"pays for a {priced_in['margin_at_revenue_now_pct']}% margin vs "
                  f"{priced_in['margin_now_pct']}% today"))


def _expected_return(f, cap, gr, ctype, rf, anc):
    """The return the price offers on the anchor's own FCFF DCF: the implied WACC
    (return on the firm), un-mixed into the implied return on equity with today's
    weights and after-tax cost of debt, against the Ke the model asks for. {} when
    the anchor is not an FCFF DCF. A cross-check: it never moves the score."""
    if anc.method != "FCFF DCF" or not f.price:
        return {}
    try:
        built = _dcf_inputs(f, cap, gr, ctype, rf)
        if not built:
            return {}
        r, why = scenarios_mod.implied_return(built[0], f.price)
    except Exception as e:                       # a cross-check must never kill a row
        _add_flag(f, f"implied return unavailable ({type(e).__name__})")
        return {}
    out = {"basis": "WACC ที่ทำให้ FCFF DCF ของ anchor = ราคา (implied cost of capital)",
           "ke_pct": round(cap.ke * 100, 2), "wacc_pct": round(cap.wacc * 100, 2)}
    if r is None:
        return dict(out, firm_irr_pct=None, equity_irr_pct=None, note=why)
    debt = cap.debt_eff or 0.0
    v = (cap.mcap or 0.0) + debt
    if cap.kd_pre and debt > 0 and v > 0 and cap.mcap:
        wd, we = debt / v, cap.mcap / v
        ke_impl = (r - cap.kd_pre * (1 - cap.tax) * wd) / we
    else:
        ke_impl = r
    return dict(out, firm_irr_pct=round(r * 100, 2), equity_irr_pct=round(ke_impl * 100, 2),
                excess_pct=round((ke_impl - cap.ke) * 100, 2), note=None)


# --- evaluate() stages, in call order -----------------------------------------
# Every stage that does arithmetic on a fact series reads it off `f` itself
# (e.g. `ann = f.revenue_annuals or []`) rather than taking it as a parameter, so
# domain/contracts.py can see which clock each operand is on. A value handed in as
# an argument or read off a stage result is invisible to that scanner.

def _margin_history(f):
    """Operating margin by fiscal year, newest first (None where a year is missing).
    Years are matched by date and carry the same one-time add-back as TTM EBIT
    (domain/one_time.annual_addbacks), so a cyclical's normal margin is not set by an
    impairment year. Without dated series, the bare lists as before."""
    from domain.one_time import annual_addbacks
    oid = dict(f.operating_income_annuals_dated or [])
    revd = sorted(f.revenue_annuals_dated or [], reverse=True)
    if oid and revd:
        add = annual_addbacks(f)
        return [((oid[d] + add.get(d, 0.0)) / r) if (oid.get(d) is not None and r) else None
                for d, r in revd]
    oia = f.operating_income_annuals or []
    ann = f.revenue_annuals or []
    return [(o / r) if (o is not None and r) else None for o, r in zip(oia, ann)]


def _classified(f):
    return classify(getattr(f, "damodaran_industry", None), f.operating_income, f.revenue,
                    _margin_history(f), sorted(f.revenue_annuals_dated or [], reverse=True))


def _company_type(f):
    """Which model values this firm (domain/company_type.py), decided once."""
    ctype, why, cyc = _classified(f)
    if ctype is not CompanyType.STANDARD:
        _add_flag(f, f"model: {ctype.value} - {why}")
    if cyc is not None and cyc.short_window:
        _add_flag(f, (f"cyclical normal margin from {cyc.margin_years} fiscal years only "
                      f"(fewer than {NORMAL_MIN_YEARS}): one cycle may not be covered"))
    return ctype


def cycle_cross_check(f):
    """D39: a cyclical whose normal margin may not cover one cycle, shown beside the fair
    value and never in it. Damodaran uses the sector's margin when a firm's own history
    is short or broken by changes; the app has only the industry's LATEST margin, not a
    through-cycle one, so it is shown for comparison. None unless the firm is valued as a
    cyclical with a short window (< NORMAL_MIN_YEARS) or acquisition years in it."""
    cyc = cycle_of(f)
    if cyc is None:
        return None
    bought = [str(d)[:4] for d, _, b, _ in _organic_years(f)[:NORMAL_YEARS - 1] if b]
    if not (cyc.short_window or bought):
        return None
    ind = getattr(f, "industry_margin", None)
    why = []
    if cyc.short_window:
        why.append(f"margin ปกติจาก {cyc.margin_years} ปีงบ (น้อยกว่า {NORMAL_MIN_YEARS} ปี อาจไม่ครบรอบ)")
    if bought:
        why.append("ปีที่ซื้อกิจการเกิน 10% ของรายได้: " + ", ".join(bought))
    cmp_ = (f" · อุตสาหกรรมปีล่าสุด {ind*100:.1f}% (เทียบเท่านั้น ไม่ใช่ค่าเฉลี่ยตลอดรอบ)"
            if ind else "")
    text = (f"วัฏจักร: {' · '.join(why)} · ใช้ของบริษัทเอง {cyc.normal_margin*100:.1f}%{cmp_}"
            f" — FV ไม่เปลี่ยน")
    return {"years": cyc.margin_years, "short": cyc.short_window, "acq_years": bought,
            "own_normal_pct": round(cyc.normal_margin * 100, 2),
            "industry_margin_pct": round(ind * 100, 2) if ind else None, "text": text}


def cycle_of(f):
    """The firm's Cycle (domain/company_type.cycle_profile) when it is valued as a
    cyclical, else None. Pure on the facts, so every stage that normalizes (DCF base
    and margin, Bear/Bull, PEG/FVP earnings, the peers' relative point) reads the same
    one instead of re-deriving it."""
    ctype, _, cyc = _classified(f)
    return cyc if ctype is CompanyType.CYCLICAL else None


def returns_oi(f, operating_income, revenue):
    """The operating income a cyclical's RETURNS are measured on (E106): its margin
    held to the peak line, the same cap its DCF starts at (E105). Every reader of a
    ROIC level or spread (the valuation's terminal ROIC, Economics' spread, the
    competitive-advantage period, the moat class, incremental ROIC, the ROIC trend)
    reads it, so a bigger peak buys neither value nor score. Any other firm, or a
    cyclical below its line: `operating_income` unchanged."""
    cyc = cycle_of(f)
    if cyc is None or operating_income is None or not revenue or revenue <= 0:
        return operating_income
    return min(operating_income, peak_line(cyc) * revenue)


def returns_oi_dated(f):
    """operating_income_annuals_dated with each fiscal year passed through returns_oi
    on that year's revenue."""
    oid = getattr(f, "operating_income_annuals_dated", None)
    if not oid or cycle_of(f) is None:
        return oid
    rev = dict(f.revenue_annuals_dated or [])
    return [(d, returns_oi(f, o, rev.get(d))) for d, o in oid]


def _returns_oi_annuals(f):
    """operating_income_annuals passed through returns_oi, year by year."""
    oia, ann = f.operating_income_annuals or [], f.revenue_annuals or []
    return [returns_oi(f, o, ann[i] if i < len(ann) else None) for i, o in enumerate(oia)]


class _Capital(NamedTuple):
    beta: float
    tax: float
    nopat: Optional[float]
    lease: float                    # operating lease liability, counted as debt
    debt_eff: float                 # total debt + leases
    ic: float                       # invested capital: debt_eff + equity - cash
    roic: Optional[float]           # raw NOPAT / IC
    rd: Optional[tuple]             # rd_capitalize() result when R&D is capitalized
    roic_used: Optional[float]      # ROIC on valuation_oi (R&D/leases capitalized): what the valuation uses
    roic_scored: Optional[float]    # median-damped ROIC on scoring_oi: what Economics scores and the card shows
    spread: Optional[float]         # roic_scored - wacc
    roic_map: dict                  # raw per-year ROIC from the trend series
    mcap: Optional[float]
    wacc: float
    ke: float
    kd_pre: Optional[float]
    coverage: Optional[float]       # EBIT / interest the synthetic rating read (E119)
    beta_t: float                   # stable-phase beta
    wacc_term: float
    ke_term: float
    ic_val: Optional[float] = None          # capital of roic_used (R&D-capitalized when it is): EVA's basis
    roic_measured: Optional[float] = None   # TTM EBIT on capital with the whole add-back (E127)
    roic_ebit: Optional[float] = None       # scoring_oi: the EBIT roic / roic_scored read (E127)
    roic_ic: Optional[float] = None         # its capital: book + the add-back inside that EBIT (E126)
    roic_ic_addback: float = 0.0
    scoring_basis: str = "ttm"              # "normal" at w 1, "blend" for 0 < w < 1, "ttm" at w 0 (E130)
    trend_w: float = 0.0                    # E130 trend weight (trend_weight)
    trend_d: Optional[float] = None         # its d, pt (None with no year-ago quarter)
    moat: Optional[str] = None              # D5: the one moat class (moat_class), None = < 4 years
    moat_note: Optional[str] = None
    basis_ratio: float = 1.0                # roic_used / the same EBIT's raw ROIC (R&D basis)


def relevered_beta(beta_unlevered, debt, equity_mktcap, marginal_tax=None):
    """Damodaran's bottom-up beta: industry unlevered beta x (1 + (1 - t) x D/E), with
    D/E at market value and t the marginal rate the industry beta was un-levered at."""
    from sources.damodaran import MARGINAL_TAX_US
    t = MARGINAL_TAX_US if marginal_tax is None else marginal_tax
    de = (debt or 0.0) / equity_mktcap if equity_mktcap and equity_mktcap > 0 else 0.0
    return beta_unlevered * (1 + (1 - t) * max(de, 0.0))


# Below these a firm is still in its early stage: an operating margin under 5% (the
# reverse DCF's terminal-margin floor), or a small company growing revenue above 30% a
# year. It still runs on the industry beta (B2); the stage is reported, not priced.
EARLY_MARGIN, EARLY_GROWTH, EARLY_MAX_MCAP = 0.05, 0.30, 50e9


EARLY_BETA_NOTE = "single-stock regression beta {reg:.2f} too noisy, kept as cross-check"
YOUNG_BETA_NOTE = "failure risk carried by p_survival, not the discount rate"


def _early_stage(f, mcap):
    oi, rev = f.operating_income, f.revenue
    if oi is None or oi <= 0:
        return "pre-profit"
    # a thin margin marks a young firm only while it is small: a $1.4T carmaker with a
    # 4% margin is a cyclical at a trough, not an early-stage firm (TSLA). Either way
    # the industry beta is used; the stage only changes the flag and beta_source.
    if rev and oi / rev < EARLY_MARGIN and mcap and mcap < EARLY_MAX_MCAP:
        return f"operating margin {oi / rev:.1%} (barely profitable, small)"
    ann = f.revenue_annuals or []
    if len(ann) > 3 and ann[3] and ann[3] > 0 and mcap and mcap < EARLY_MAX_MCAP:
        cagr = (ann[0] / ann[3]) ** (1 / 3) - 1
        if cagr > EARLY_GROWTH:
            return f"small high-growth firm (3y revenue CAGR {cagr:.0%})"
    return None


FIN_BETA_LO, FIN_BETA_HI = 0.6, 1.6


def _financial_beta(f):
    """A bank's or insurer's equity beta. The industry unlevered beta cannot be
    re-levered here: deposits and policy reserves would count as debt, the very thing
    that makes D/E meaningless for a financial firm. The regression beta, bounded to a
    plausible range, else the market's 1.0."""
    reg = f.beta
    if reg:
        b = max(FIN_BETA_LO, min(FIN_BETA_HI, reg))
        _add_flag(f, (f"financial firm: regression beta {reg:.2f}"
                      + (f" bounded to {b:.2f}" if abs(b - reg) > 1e-9 else "")
                      + " (industry beta not re-levered: deposits are not capital)"))
        return b
    _add_flag(f, "financial firm: no regression beta - market beta 1.0 used")
    return 1.0


def _bottom_up_beta(f, notes):
    """The beta Ke runs on. Industry unlevered beta re-levered at the firm's market D/E
    when the industry is known (Damodaran: a single-stock regression beta is too noisy,
    NVO read 0.35 against a pharma industry at 0.98), early-stage firms included: their
    regression beta too noisy to use; the regression beta when no industry is known;
    1.0 when neither exists. Debt includes capitalized operating leases, the same D
    the WACC weights use."""
    reg = f.beta
    bu = f.beta_unlevered_industry
    mcap = f.market_cap or ((f.price or 0) * (f.shares_diluted or 0)) or None
    if bu and mcap:
        debt = (f.total_debt or 0.0) + (f.operating_leases or 0.0)
        b = relevered_beta(bu, debt, mcap)
        why = (f"beta bottom-up {b:.2f} = {f.beta_industry or 'industry'} unlevered "
               f"{bu:.2f} re-levered at D/E {debt / mcap:.0%}")
        # An early-stage firm keeps the industry beta too: its regression beta is the
        # noisiest of all. Where young_dcf values it, failure risk is carried by
        # p_survival (_young_company_anchor says so); FCFF-valued, it is not modelled.
        stage = _early_stage(f, mcap)
        if stage and reg:
            _add_flag(f, why + f" - {stage}: {EARLY_BETA_NOTE.format(reg=reg)}")
            return b
        _add_flag(f, why + (f" (regression beta {reg:.2f} kept as a cross-check)" if reg else ""))
        return b
    return reg or 1.0


def _capital(f, rf, notes, ctype=CompanyType.STANDARD):
    """Returns on capital (leases, and R&D where possible, capitalized) and the cost
    of capital today and in the stable phase."""
    tax = f.tax_rate
    fin = ctype is CompanyType.FINANCIAL
    beta = _financial_beta(f) if fin else _bottom_up_beta(f, notes)
    erp_age = erp_months_old()
    if erp_age > config.ERP_STALE_MONTHS:
        _add_flag(f, (f"ERP {config.ERP*100:.2f}% as-of {config.ERP_AS_OF} is {erp_age}mo old "
                      f"- refresh (Assumptions form / config.ERP)"))
    crp = getattr(f, "crp", None) or 0.0
    if crp > 0:
        _add_flag(f, (f"country risk premium +{crp*100:.2f}% ({getattr(f, 'crp_basis', None) or 'country'}) "
                      f"- Ke = Rf + beta x (ERP + CRP)"))
    if fin:
        return _financial_capital(f, rf, beta, tax, crp)

    nopat = f.operating_income * (1 - tax) if f.operating_income is not None else None
    # operating lease liability is debt (Damodaran): inside WACC weights, IC and EV
    lease = getattr(f, "operating_leases", None) or 0
    debt_eff = (f.total_debt or 0) + lease
    # A charge added back to EBIT as one-time already cut book equity when it was
    # expensed; capital gets it back too (Damodaran on write-offs), or ROIC counts the
    # earnings without the capital that earns them. CELH: 41.5% -> 27.1%.
    # Round 2 (review C11): cross holdings are in book equity but earn nothing in EBIT;
    # Damodaran takes them out of invested capital when the bridge adds them back at
    # book, or they would both lower sales-to-capital and ROIC and be valued again
    # (MSFT: s2c 0.690 -> 0.744). Zero for an exempt firm (_nonop), as in the bridge.
    # The yearly ROIC history (ic_components_dated) has no dated holdings and is as filed.
    # Noncontrolling interest and redeemable preferred are the same rule from the other
    # side: the bridge deducts them, so the capital that earned the EBIT holds them.
    beside = getattr(f, "capital_beside_equity", None) or 0
    ic = (debt_eff + (f.equity or 0) + beside - (f.cash or 0) + f.one_time_addback - _nonop(f))
    if beside:
        notes.append(f"invested capital holds ${beside/1e9:.2f}B of noncontrolling interest, redeemable "
                     f"preferred and contingent consideration (outside stockholders' equity, inside the EBIT)")
    if f.one_time_addback:
        _add_flag(f, f"one-time add-back ${f.one_time_addback/1e9:.2f}B added to invested "
                     f"capital as well as EBIT")
    if lease:
        _add_flag(f, f"operating leases ${lease/1e9:.1f}B capitalized into debt+IC (S5)")
    # Two ROICs, each on its own EBIT and the capital that EBIT implies (E126, E127):
    # - valuation (roic_used: terminal ROIC, growth cap, EVA) on the operating income the
    #   DCF values (E119, valuation_oi): a cyclical's held to its peak line (E106, E113),
    #   a trough the DCF reverts away from lifted to the DCF's normal;
    # - scoring (roic, roic_scored: Economics, the card) on scoring_oi: that normal only
    #   while the newest quarter is above the same quarter a year earlier, else the TTM.
    # NOPAT itself stays as measured (EPS, reinvestment and FCFF read it).
    ic_book = ic - f.one_time_addback
    oi_r, in_r = roic_basis(f, ctype, valuation_oi)
    oi_s, in_s = roic_basis(f, ctype, scoring_oi)
    trend = trend_weight(f, ctype)
    ic_r, ic_s = ic_book + in_r, ic_book + in_s
    if oi_r is not None and f.operating_income is not None and oi_r < f.operating_income - 1e-6:
        _add_flag(f, (f"cyclical at a peak: ROIC measured on EBIT ${oi_r/1e9:.2f}B (margin held "
                      f"to {CYCLE_PEAK_MARGIN_X}x normal), not today's ${f.operating_income/1e9:.2f}B"))
    elif oi_r is not None and f.operating_income is not None and oi_r > f.operating_income + 1e-6:
        _add_flag(f, trend_flag(f, trend, oi_s, oi_r))
    elif trend.reason == "no_quarters" and ctype is not CompanyType.FINANCIAL:
        # E133: a 20-F/40-F filer files no quarters; say so even when the TTM is its normal
        _add_flag(f, NO_QUARTERS_FLAG)
    nopat_r = oi_r * (1 - tax) if oi_r is not None else None
    nopat_s = oi_s * (1 - tax) if oi_s is not None else None
    roic_v = (nopat_r / ic_r) if (nopat_r is not None and ic_r and ic_r > 0) else None
    roic = (nopat_s / ic_s) if (nopat_s is not None and ic_s and ic_s > 0) else None
    rd_v = rd_capitalize(f.rnd_annuals, oi_r, ic_r, tax)
    rd = rd_capitalize(f.rnd_annuals, oi_s, ic_s, tax)
    if rd:
        notes.append(f"R&D-capitalized ROIC {rd[2]*100:.1f}%")
    roic_used = rd_v[2] if rd_v else roic_v
    # a measured ROIC: the TTM EBIT (a cyclical's held to its line) on the capital
    # carrying the whole add-back, R&D capitalized like the headline
    oi_m = returns_oi(f, f.operating_income, f.revenue)
    rd_m = rd_capitalize(f.rnd_annuals, oi_m, ic, tax) if rd else None
    roic_measured = (rd_m[2] if rd_m else (oi_m * (1 - tax) / ic if (oi_m is not None and ic and ic > 0)
                                          else None))
    oi_cov = oi_s if COVERAGE_ON == "scoring" else oi_r

    # Prefer the REPORTED market cap: for a depositary listing price x SEC share
    # count is in the wrong unit.
    mcap = getattr(f, "market_cap", None) or (
        (f.price * f.shares_diluted) if (f.price and f.shares_diluted) else None)
    # E113: the synthetic rating's interest coverage reads the same peak-line EBIT as
    # the returns: on raw EBIT a bigger peak lowered a levered cyclical's Kd and WACC
    # and raised its fair value above the line (APPS x1.25 -> x3.0: WACC 12.5% -> 10.6%)
    w, ke, kd_pre, wacc_note = wacc_true(rf, beta, mcap, debt_eff or None, f.cash, tax,
                                         f.interest_expense, oi_cov, crp=crp)
    coverage = (oi_cov / f.interest_expense if (oi_cov is not None and f.interest_expense
                                                and f.interest_expense > 0) else None)
    if ("default spread" in wacc_note and debt_eff) or "no debt/weights" in wacc_note:
        _add_flag(f, "WACC: " + wacc_note)              # every degraded-WACC path
    # terminal WACC: same capital structure and Kd, Ke at a stable-growth beta
    beta_t = terminal_beta(beta)
    w_term, ke_term, _, _ = wacc_true(rf, beta, mcap, debt_eff or None, f.cash, tax,
                                      f.interest_expense, oi_cov,
                                      beta_override=beta_t, crp=crp)
    d_ind, kd_spread = getattr(f, "industry_debt_ratio", None), getattr(f, "industry_kd_spread", None)
    wd_firm = ((debt_eff or 0) / (mcap + (debt_eff or 0))) if mcap else None
    if (d_ind is not None and kd_spread is not None and 0 <= d_ind < 1
            and wd_firm is not None and wd_firm > d_ind):
        # D23 / D28 (audit 2026-12-12): a firm MORE levered than its industry moves to
        # the industry's financing in the stable phase (debt weight and cost of debt,
        # Damodaran wacc.html, taxed at the marginal rate; Ke keeps the stable beta). A
        # firm below it keeps its own: no value is credited for debt it never carried.
        w_term = ke_term * (1 - d_ind) + (rf + kd_spread) * (1 - _MARGINAL_TAX) * d_ind
    elif d_ind is None:
        _add_flag(f, "terminal WACC: no Damodaran industry debt ratio - today's capital "
                     "structure and cost of debt carried into the stable phase")
    if abs(beta_t - beta) > 0.4:
        _add_flag(f, (f"terminal beta {beta:.2f} -> {beta_t:.2f} (stable-phase risk fade) - "
                      f"FV leans on this assumption"))

    # `roic_scored` (median-damped) is what Economics scores AND what the card
    # shows, so spread == displayed ROIC - WACC (invariant I2). The valuation keeps
    # the measured `roic_used`: damping is prudence in scoring a moat, not a claim
    # about the returns the business earns.
    roic_map = _trend_roic_map(f, tax)
    roic_scored, norm_note = normalized_roic(rd[2] if rd else roic, roic_map)
    if norm_note:
        _add_flag(f, norm_note + " — คะแนน Economics และ ROIC บนการ์ดใช้ค่าที่ normalize แล้ว "
                                 "(การประเมินมูลค่ายังใช้ค่าที่วัดได้จริง)")
    spread = (roic_scored - w) if roic_scored is not None else None
    moat, moat_note = moat_class(roic_map, w, asset_light=trend_mod.asset_light_years(
        returns_oi_dated(f), getattr(f, "ic_components_dated", None) or {}))
    if moat == "wide" and float_funded(f):
        # D31 (audit 2026-12-13): an insurance carrier's ROIC is high because customer
        # premiums (float) fund its assets, not because rivals cannot compete: the
        # ROIC test cannot show a wide moat here, so it is capped at narrow.
        moat = "narrow"
        hi, tot = MOAT_PERIODS[moat]
        moat_note = ((moat_note or "").split(" → ")[0] + f" → บริษัทประกัน: ROIC สูงจากเงินลูกค้า "
                     f"(float) จำกัด moat ไว้ที่ narrow: โต {hi} ปี + fade ถึงปี {tot}")
        _add_flag(f, "moat capped at narrow: insurance carrier (SIC 63xx), ROIC is lifted by float")
    moat = _MOAT_READ_AS.get() or moat
    return _Capital(beta=beta, tax=tax, nopat=nopat, lease=lease, debt_eff=debt_eff, ic=ic,
                    roic=roic, rd=rd, roic_used=roic_used, roic_scored=roic_scored,
                    spread=spread, roic_map=roic_map, mcap=mcap, wacc=w, ke=ke,
                    basis_ratio=_basis_ratio(f, roic_map, tax) if rd_v else 1.0,
                    kd_pre=kd_pre, coverage=coverage, beta_t=beta_t, wacc_term=w_term, ke_term=ke_term,
                    ic_val=(rd_v[1] if rd_v else ic_r), roic_measured=roic_measured,
                    roic_ebit=oi_s, roic_ic=ic_s, roic_ic_addback=in_s,
                    scoring_basis=_scoring_basis(oi_s, oi_m, oi_r),
                    trend_w=trend.w, trend_d=trend.d_pts, moat=moat, moat_note=moat_note)


def _financial_capital(f, rf, beta, tax, crp):
    """A financial firm's "capital" is its book equity and its cost of capital is Ke:
    debt is raw material (deposits, float), so WACC, invested capital and leases do not
    apply. The return measured is ROE on beginning-of-year equity."""
    eq = f.equity
    base = f.equity_prior if (f.equity_prior and f.equity_prior > 0) else eq
    roe = (f.net_income / base) if (f.net_income is not None and base and base > 0) else None
    ke = cost_of_equity(rf, beta, crp)
    beta_t = terminal_beta(beta)
    ke_term = cost_of_equity(rf, beta_t, crp)
    mcap = getattr(f, "market_cap", None) or (
        (f.price * f.shares_diluted) if (f.price and f.shares_diluted) else None)
    _add_flag(f, "financial firm: ROE vs cost of equity replaces ROIC vs WACC "
                 "(debt is raw material, not capital)")
    return _Capital(beta=beta, tax=tax, nopat=f.net_income, lease=0.0, debt_eff=0.0,
                    ic=eq or 0.0, roic=roe, rd=None, roic_used=roe, roic_scored=roe,
                    spread=(roe - ke) if roe is not None else None, roic_map={}, mcap=mcap,
                    wacc=ke, ke=ke, kd_pre=None, coverage=None, beta_t=beta_t, wacc_term=ke_term,
                    ke_term=ke_term, ic_val=eq or 0.0, roic_measured=roe, roic_ebit=None,
                    roic_ic=None, roic_ic_addback=0.0, scoring_basis="roe")


def _reinvestment(f, nopat, ctype=CompanyType.STANDARD):
    """Reinvestment = capex + acquisitions + dWC - D&A, and the FCFF it leaves.
    Returns (acquisitions counted, fcff). A financial firm has no FCFF."""
    if ctype is CompanyType.FINANCIAL:
        return 0.0, None
    # acquisitions_net is a PAYMENT: negative is a divestiture, floored at 0 rather
    # than credited as negative reinvestment (which would flatter FCFF).
    acq = max(0.0, f.acquisitions_net) if f.acquisitions_net is not None else 0.0
    dwc, dwc_label = working_capital_change(f)
    # Floored at 0 but no ceiling: reinvesting more than NOPAT is a real state and
    # must show as negative FCFF.
    reinvest = 0.0
    if nopat and nopat > 0 and f.capex is not None and f.dep_amort is not None:
        reinvest = max(0.0, (f.capex + acq + (dwc or 0.0) - f.dep_amort) / nopat)
    fcff = nopat * (1 - reinvest) if nopat is not None else None
    if reinvest > 1.0:
        _add_flag(f, (f"reinvestment {reinvest*100:.0f}% of NOPAT (capex+M&A+dWC-D&A) - "
                      f"consuming more cash than it earns; FCFF negative"))
    if dwc and f.revenue and abs(dwc) / f.revenue > 0.02:
        _add_flag(f, (f"working capital {'absorbed' if dwc > 0 else 'released'} "
                      f"${abs(dwc)/1e9:.1f}B ({abs(dwc)/f.revenue*100:.1f}% of revenue) - "
                      f"counted as reinvestment ({dwc_label})"))
    return acq, fcff


class _Growth(NamedTuple):
    roic_term: float                # stable-phase ROIC
    roic_high: float                # high-growth ROIC: the firm's own, else roic_term
    growth: float                   # consensus growth, capped at g <= ROIC
    rev_growth_yoy: Optional[float]  # FY0 over FY1 revenue growth
    actual_3y: Optional[float]      # 3-year revenue CAGR ending FY0
    eps0: Optional[float]           # trailing GAAP EPS
    ke_stable: float
    g_stable: float


def _basis_ratio(f, roic_map, tax):
    """R&D-capitalized / raw ROIC on the LATEST FILED year (not the TTM), so the factor
    that puts the history on the valuation's basis does not move with a peak quarter."""
    if not roic_map:
        return 1.0
    d = max(roic_map)
    row = roic_map[d]
    if not row.get("ic") or row.get("roic") is None or row["roic"] <= 0:
        return 1.0
    oi = row["nopat"] / (1 - tax) if tax < 1 else None
    rd = rd_capitalize(f.rnd_annuals, oi, row["ic"], tax)
    return rd[2] / (row["roic"] / 100) if (rd and rd[2] and rd[2] > 0) else 1.0


def _own_median_roic(roic_map, basis_ratio=1.0):
    """The firm's 5-year median ROIC from its filed years, put on the valuation's basis
    (R&D capitalized where the valuation capitalizes it: basis_ratio = the TTM's adjusted
    / raw ROIC at the same EBIT). It reads the history only, so a peak or a trough TTM
    cannot move it (E106: the terminal return is flat above a cyclical's line). None
    with < 4 contiguous years."""
    if not roic_map:
        return None
    win = trend_mod._window(roic_map, years=5)
    vals = [roic_map[d]["roic"] for d in win]
    if len(vals) < NORMALIZE_MIN_YEARS:
        return None
    srt = sorted(vals)
    n = len(srt)
    med = srt[n // 2] if n % 2 else (srt[n // 2 - 1] + srt[n // 2]) / 2
    return med / 100 * (basis_ratio or 1.0) if med > 0 else None


FLOAT_SIC = range(6300, 6400)     # insurance carriers (health plans 6324 included)


def float_funded(f):
    """An insurance carrier valued as an operating firm (managed care: Damodaran files it
    under Healthcare Support Services, not a financial industry), read from the SEC SIC.
    Banks and the insurance industries proper are CompanyType.FINANCIAL already."""
    sic = getattr(f, "sic", None)
    code = sic[0] if isinstance(sic, (list, tuple)) and sic else sic
    try:
        return int(str(code)[:4]) in FLOAT_SIC
    except (TypeError, ValueError):
        return False


def _growth(f, cap, acq, rf, ctype=CompanyType.STANDARD):
    """Terminal ROIC, the growth the valuation may assume, realised revenue growth,
    trailing EPS, and the stable-phase Ke and growth."""
    # Terminal ROIC comes first: it is also the fallback for the growth cap and the
    # high-growth ROIC when the firm's own ROIC is unmeasurable.
    own_roic = cap.roic_used if (cap.roic_used and cap.roic_used > 0) else None
    # an industry return on capital is no ceiling for a bank's return on equity
    sector_roic = (None if ctype is CompanyType.FINANCIAL
                   else getattr(f, "terminal_roic_sector", None))
    # floored at the STABLE-phase cost of capital, the rate the terminal value is
    # discounted at: today's higher WACC as the floor handed a high-beta firm excess
    # returns forever (TSLA: terminal ROIC 13.9% against a 10.6% stable WACC)
    roic_term = terminal_roic(own_roic, cap.wacc_term, sector_roic,
                              moat=None if ctype is CompanyType.FINANCIAL else (cap.moat or "narrow"),
                              own_median=_own_median_roic(cap.roic_map, cap.basis_ratio))
    durable = config.MOAT_EXCESS_CAP.get(cap.moat or "narrow")
    if (durable is not None and ctype is not CompanyType.FINANCIAL and cap.moat != "none"
            and abs(roic_term - cap.wacc_term - durable) < 1e-9):
        _add_flag(f, f"terminal ROIC {roic_term*100:.1f}% held to WACC + {durable*100:.1f}% (what a "
                     f"{cap.moat or 'narrow'} moat's new capital has earned in years 8-10)")
    elif sector_roic and abs(roic_term - sector_roic) < 1e-9 and roic_term > cap.wacc_term:
        _add_flag(f, f"terminal ROIC {roic_term*100:.1f}% set by industry ceiling (Damodaran ROC)")

    g_cap = sustainable_growth_cap(cap.roic_used, roic_fallback=roic_term)
    if own_roic is None:
        why = ("negative operating profit" if (cap.ic and cap.ic > 0) else
               "negative or zero invested capital")
        _add_flag(f, (f"ROIC unmeasurable ({why}) - high-growth "
                      f"ROIC and growth cap both fall back to the terminal {roic_term*100:.1f}%, "
                      f"not the old 15%/30% defaults"))
    # a measured 0% growth is not missing (`is not None`, never `or 0.08`)
    g_lt = f.growth_lt if f.growth_lt is not None else 0.08
    # The high-growth years are discounted at today's Ke, unfloored (risk fades only
    # in the perpetuity, via terminal_beta). The stable-phase floor is a numerical
    # guard on (Ke - g), since g_stable is derived from it, not a risk view.
    ke_stable = max(cap.ke_term, rf + 0.035)
    # The ONE g_stable: every consumer (FCFF DCF, young DCF, PEG, exit PE, excess
    # return, reverse DCF) reads gr.g_stable, never rf, so none can bypass the guard.
    g_stable = min(rf, ke_stable - 0.03, cap.wacc_term - WACC_G_MIN_SPREAD)
    if g_stable < rf - 1e-9:
        _add_flag(f, (f"stable growth {g_stable*100:.1f}% (not rf {rf*100:.1f}%): kept "
                      f"{WACC_G_MIN_SPREAD*100:.0f}pp under the stable WACC "
                      f"{cap.wacc_term*100:.1f}% / Ke {ke_stable*100:.1f}%"))
    if ctype is CompanyType.CYCLICAL and cycle_of(f) is not None:
        # trough-to-peak history is the cycle, not growth (MU FY2023 -> FY2026: 36.9%);
        # a consensus long-term rate is the same peak seen forward (E93)
        g_c, g_src = cycle_growth(f, g_stable)
        # name what is replaced: TSLA's 13.3% is the consensus path, not history (m4)
        src = str((getattr(f, "provenance", None) or {}).get("growth_lt") or "")
        kind = "consensus" if "consensus" in src or src.startswith(("fmp", "yahoo")) else "historical"
        _add_flag(f, (f"cyclical growth for PEG / FV-P: {g_src} replaces the {kind} "
                      f"{g_lt*100:.1f}%" + ("; the FCFF DCF keeps the consensus revenue path"
                                           if kind == "consensus" and consensus_growth_path(f) else "")))
        g_lt = g_c
    growth_raw = _clamp(g_lt, 0.0, GROWTH_CAP)
    growth = min(growth_raw, g_cap)
    if growth_raw > growth + 1e-9:
        _add_flag(f, (f"growth capped {growth_raw*100:.0f}% -> {growth*100:.0f}% "
                      f"(g <= ROIC: faster needs outside capital)"))
    ann = f.revenue_annuals or []
    rev_1y = ann[1] if len(ann) > 1 else None
    rev_3y = ann[3] if len(ann) > 3 else None
    rev_growth_yoy = (ann[0] / rev_1y - 1) if (ann and rev_1y) else None
    actual_3y = ((ann[0] / rev_3y) ** (1 / 3) - 1) if (ann and rev_3y) else None

    nopat = cap.nopat
    eps0 = None
    ni = f.net_income
    if ctype is not CompanyType.FINANCIAL:
        ni, nonop = core_net_income(f)
        if nonop is not None:
            _add_flag(f, (f"non-operating gains ${nonop/1e9:+.1f}B "
                          f"({nonop / abs(f.operating_income) * 100:+.0f}% of EBIT) stripped "
                          f"from net income for EPS and earnings quality "
                          f"(core ${ni/1e9:.1f}B vs reported ${f.net_income/1e9:.1f}B)"))
    # the one-time charges taken out of EBIT (domain/one_time) come out of net
    # income too, after tax, or PEG/FVP value PFE on an impairment-laden EPS while the
    # DCF beside them does not
    if ni is not None and f.one_time_addback and ctype is not CompanyType.FINANCIAL:
        from domain.one_time import ADDBACK_TAX_RATE
        ni = ni + f.one_time_addback * (1 - ADDBACK_TAX_RATE)
    # break-even net income (0.0) is a measurement, not a gap
    if ni is not None and f.shares_diluted:
        earn = min(ni, nopat) if (nopat and ni > nopat) else ni
        eps0 = earn / f.shares_diluted
    elif f.eps_gaap is not None:
        eps0 = f.eps_gaap

    g_fund = fundamental_growth(f.capex, f.dep_amort, nopat, cap.roic_used, acquisitions=acq)
    if (ctype is not CompanyType.FINANCIAL and g_fund is not None and growth > 0.02
            and growth > 2 * max(g_fund, 0.0)):
        _add_flag(f, (f"growth {growth*100:.0f}% vs fundamental growth {g_fund*100:.1f}% "
                      f"(reinvest x ROIC) - unfunded by physical reinvestment"
                      + ("; asset-light? R&D not counted" if g_fund < 0.01 else "")))
    return _Growth(roic_term=roic_term,
                   roic_high=own_roic if own_roic is not None else roic_term,
                   growth=growth, rev_growth_yoy=rev_growth_yoy, actual_3y=actual_3y,
                   eps0=eps0, ke_stable=ke_stable, g_stable=g_stable)


class _Dilution(NamedTuple):
    rate: Optional[float]           # annual share-count growth charged
    label: Optional[str]
    fwd_eps: Optional[float]        # forward EPS after dilution


def _dilution(f, mcap):
    """Dilution is charged only to an EPS that does not already carry SBC: the
    consensus forward EPS is non-GAAP (SBC added back), while eps0 (FVP) and a
    SEC-derived forward EPS are GAAP, already expensed. No double counting."""
    rate, label = dilution_rate(f, mcap)
    fwd_is_gaap = str((getattr(f, "provenance", None) or {}).get("forward_eps", "")).startswith("sec-derived")
    fwd_eps = f.forward_eps if fwd_is_gaap else dilute(f.forward_eps, rate, years=1)
    if rate and rate >= SBC_DILUTION_FLAG_AT and not fwd_is_gaap:
        if f.forward_eps is None or fwd_eps is None:
            _add_flag(f, (f"share-count dilution {rate*100:.1f}%/yr NOT charged — "
                          f"ไม่มี forward EPS ให้หัก (source: {label})"))
        else:
            _add_flag(f, (f"share-count dilution {rate*100:.1f}%/yr charged to the "
                          f"non-GAAP forward EPS ({f.forward_eps} -> "
                          f"{round(fwd_eps, 2)}); source: {label}"))
    elif fwd_is_gaap and rate:
        _add_flag(f, "forward EPS is SEC/GAAP-derived - SBC already expensed, "
                     "no dilution charged (would double-count)")
    return _Dilution(rate=rate, label=label, fwd_eps=fwd_eps)


class _PointValues(NamedTuple):
    fv_peg: Optional[float]         # Fundamental PEG on consensus growth
    peg_detail: Optional[dict]
    g_realised: Optional[float]
    fv_peg_realised: Optional[float]  # Fundamental PEG on realised growth
    growth_fv_x: Optional[float]    # fv_peg / fv_peg_realised
    growth_unreconciled: bool
    fv_fvp: Optional[float]         # Future Value Projection


def cycle_earnings_factor(f, cyc):
    """Normalized over current operating income for a cyclical (Damodaran: value a
    cyclical on normalized earnings): its normal margin over today's, both on today's
    revenue (E92). None when today's EBIT is not positive."""
    m_now = (f.operating_income / f.revenue) if (f.operating_income and f.revenue) else None
    if cyc is None or not m_now or m_now <= 0:
        return None
    return cyc.normal_margin / m_now


def _point_values(f, cap, gr, fwd_eps):
    """The two point fair values (Fundamental PEG, Future Value Projection), plus the
    PEG on realised growth to show how much the value rests on consensus. A cyclical's
    EPS (trailing and forward) is scaled to its normalized operating income first,
    the same base its DCF reverts to."""
    k = cycle_earnings_factor(f, cycle_of(f))
    if k is not None and abs(k - 1) > 1e-9:
        _add_flag(f, (f"cyclical EPS normalized x{k:.2f} for PEG / FVP (normal margin on "
                      f"today's revenue): trailing "
                      f"{gr.eps0 and round(gr.eps0, 2)} -> {gr.eps0 and round(gr.eps0 * k, 2)}"))
        gr = gr._replace(eps0=gr.eps0 * k if gr.eps0 is not None else None)
        fwd_eps = fwd_eps * k if fwd_eps is not None else None
    fv_peg, peg_d = fundamental_peg_price(gr.growth, gr.g_stable, cap.ke, gr.roic_high, gr.roic_term,
                                          fwd_eps, ke_stable=gr.ke_stable)
    if peg_d and peg_d.get("pe_clamped"):
        _add_flag(f, (f"fundamental PE clamped to [{PE_FLOOR:.0f}, {PE_CEIL:.0f}] "
                      f"(raw {peg_d.get('fair_pe_raw')}) - FV is a boundary, not an estimate"))

    # The fair value runs on consensus growth while Demand scores realised growth,
    # so value the PEG on both. Realised = the more conservative of the 1y and 3y
    # rates, floored at 0 (no valuing on negative compounding).
    real = [g for g in (gr.rev_growth_yoy, gr.actual_3y) if g is not None]
    g_realised = max(0.0, min(real)) if real else None
    fv_peg_realised, growth_fv_x = None, None
    if g_realised is not None:
        fv_peg_realised, _ = fundamental_peg_price(g_realised, gr.g_stable, cap.ke,
                                                   gr.roic_high, gr.roic_term, fwd_eps,
                                                   ke_stable=gr.ke_stable)
    # One-sided: fires only when consensus FLATTERS the fair value. Consensus below
    # realised growth means the row is cheap even on the conservative story.
    if fv_peg and fv_peg_realised and fv_peg_realised > 0:
        growth_fv_x = round(fv_peg / fv_peg_realised, 2)
    growth_unreconciled = bool(growth_fv_x and growth_fv_x >= GROWTH_FV_DISAGREE)
    if growth_unreconciled:
        _add_flag(f, (
            f"valuation ใช้ growth {gr.growth*100:.1f}% (consensus) แต่บริษัททำได้จริง "
            f"{g_realised*100:.1f}% → FV ${round(fv_peg, 2)} vs ${round(fv_peg_realised, 2)} "
            f"({growth_fv_x}x) — Price pillar ถูกจำกัดไว้ที่กลาง ๆ เพราะ 'ถูกหรือแพง' "
            f"ขึ้นกับว่าเชื่อ growth ของใคร ไม่ใช่สิ่งที่วัดได้"))

    # The exit multiple is stable-phase, so built at the stable-phase Ke; the five
    # high-growth years are discounted at today's Ke. eps0 is GAAP: not diluted.
    exit_pe = stable_exit_pe(gr.g_stable, gr.ke_stable, gr.roic_term)
    payout_h = max(0.0, 1 - gr.growth / gr.roic_high) if gr.roic_high else 0.0
    fv_fvp = future_value_projection(gr.eps0, gr.growth, cap.ke, exit_pe, payout=payout_h)
    return _PointValues(fv_peg=fv_peg, peg_detail=peg_d, g_realised=g_realised,
                        fv_peg_realised=fv_peg_realised, growth_fv_x=growth_fv_x,
                        growth_unreconciled=growth_unreconciled, fv_fvp=fv_fvp)


class _PricedIn(NamedTuple):
    tmargin: Optional[float]        # terminal operating margin (None: financial firm)
    tm_label: str
    tm_anchored: bool               # derived from the firm's own margin
    rdcf: dict                      # reverse_dcf() result
    young: tuple = (None, "", False)  # terminal_margin(): (margin, label, anchored), the young path's (E136)


def _priced_in(f, cap, gr, rf, ctype=CompanyType.STANDARD):
    """Terminal margin and the reverse DCF: what growth the market prices in. Not run
    for a financial firm, which has no operating margin or FCFF to reverse."""
    if ctype is CompanyType.FINANCIAL:
        return _PricedIn(tmargin=None, tm_label="n/a (financial firm)", tm_anchored=False, rdcf={})
    young = terminal_margin(
        f.ticker, f.operating_income, f.revenue,
        industry_margin=getattr(f, "industry_margin", None),
        industry=getattr(f, "damodaran_industry", None), own_margin=_normal_margin(f))
    ann = f.revenue_annuals or []
    rev_1y = ann[1] if len(ann) > 1 else None
    # debt_eff (leases included) and the resolved market cap, so the reverse DCF
    # values the same firm the WACC priced; today's margin so the path ramps.
    m_now = (f.operating_income / f.revenue) if (f.operating_income is not None and f.revenue) else None
    built = (_dcf_inputs(f, cap, gr, ctype, rf)
             if (cap.mcap and m_now is not None and m_now > 0) else None)
    if str((getattr(f, "provenance", None) or {}).get("operating_income", "")).startswith("sec-derived"):
        _add_flag(f, "EBIT derived (pretax + interest) - filer tags no operating income")
    if built:
        # E136 (V3): the ginzu reverse DCF solves the FCFF DCF's own inputs, so the
        # margin it runs to is the DCF's margin_target. terminal_margin() is not read on
        # this path: its CAPPED/FLOORED flags described a number no model used (ELV's
        # "FLOORED 4% -> 5%" while the reverse DCF ran at 4.2%, MU "CAPPED 75% -> 71%" at 27.5%).
        tmargin = built[0]["margin_target"]
        tm_label = f"terminal margin {tmargin*100:.1f}% (the FCFF DCF's target margin: {built[1].get('margin_target')})"
        tm_anchored = True
        ev = _enterprise_value(f, cap)
        rdcf = reverse_dcf_ginzu(built[0], ev, actual_growth=gr.rev_growth_yoy,
                                 roic_term=gr.roic_term)
    else:
        tmargin, tm_label, tm_anchored = young
        # E182 (F42): a loss-making firm whose FCFF DCF has a target margin is priced on
        # that margin, not on the industry or generic one (HOG: DCF 13.5%, reverse DCF ran
        # at a generic 25%). terminal_margin() stays for a firm the DCF cannot build.
        # read-only here: the flags _dcf_inputs writes belong to the model that values the row
        saved = list(f.flags)
        dcf_kw = (_dcf_inputs(f, cap, gr, ctype, rf) if (cap.mcap and m_now is not None) else None)
        f.flags[:] = saved
        if dcf_kw and (dcf_kw[0].get("margin_target") or 0) > 0:
            tmargin = dcf_kw[0]["margin_target"]
            tm_label = (f"terminal margin {tmargin*100:.1f}% (the FCFF DCF's target margin: "
                        f"{dcf_kw[1].get('margin_target')})")
            tm_anchored = True
        # "anchored" does not mean the firm's own margin survived the clamp
        elif "CAPPED" in tm_label or "FLOORED" in tm_label:
            _add_flag(f, tm_label)
        # a pre-profit firm has no margin of its own for the forward model to hold
        rdcf = reverse_dcf(price=f.price, shares=f.shares_diluted, revenue=f.revenue, rev_1y=rev_1y,
                           total_debt=cap.debt_eff or None, cash=f.cash, wacc_val=cap.wacc,
                           g=gr.g_stable, senior_claims=claims_before_common(f),
                           nonoperating_assets=_nonop(f),
                           tax=cap.tax, margin=tmargin, wacc_term=cap.wacc_term,
                           roic_term=gr.roic_term, market_cap=cap.mcap, margin_now=m_now,
                           # FY over FY, the rate Demand scores (not TTM over FY-2)
                           actual_growth=gr.rev_growth_yoy, roic_now=gr.roic_high)
    if rdcf.get("triggered") and rdcf.get("model") != "ginzu" and m_now is not None \
            and abs(m_now - tmargin) > 0.10:
        _add_flag(f, (f"RevDCF margin ramps {m_now*100:.0f}% -> {tmargin*100:.0f}% over "
                      f"{REVERSE_HORIZON}y (was held flat at the terminal margin from year 1)"))
    if rdcf.get("triggered") and rdcf.get("model") != "ginzu" and not tm_anchored:
        _add_flag(f, tm_label + " - RevDCF verdict approximate")
    if (rdcf.get("funding_ratio") or 0) >= 2.0:
        _add_flag(f, (f"market prices {rdcf.get('implied_cagr_pct')}%/yr growth against a terminal "
                      f"ROIC of {rdcf.get('roic_terminal_pct')}% ({rdcf.get('funding_ratio')}x) - "
                      f"far beyond self-funding; the gap has to come from outside capital"))
    if rdcf.get("out_of_band"):
        _add_flag(f, "reverse DCF: " + (rdcf.get("verdict") or "no implied growth"))
    return _PricedIn(tmargin=tmargin, tm_label=tm_label, tm_anchored=tm_anchored, rdcf=rdcf,
                     young=young)


class _Anchor(NamedTuple):
    method: str
    value: Optional[float]          # the fair value the Price pillar tests
    fv_peg: Optional[float]         # point values after the FVP sanity check and unit gate
    fv_fvp: Optional[float]
    ydcf: Optional[dict]            # young_dcf.evaluate() result, pre-profit only
    dcf: Optional[dict] = None      # fcff_dcf.value() result, operating companies
    exret: Optional[dict] = None    # financial.value() result, banks and insurers


# Damodaran's marginal tax rate for the stable phase (the US federal + state rate his
# industry betas are un-levered at).
CYCLICAL_MARGIN_YEARS = 3       # years for a cyclical's margin to revert to its median
# E93 (user decision 2026-11-28): a cyclical's consensus is used for its first two years
# only (at today's margin); after that margin and growth return to the cycle's normal.
CYCLE_CONSENSUS_YEARS = 2
# E124 (user decision 2026-11-29, option ก): a cyclical at its peak takes consensus REVENUE
# for year 1 only; from year 2 growth is the through-cycle rate (held at the stable). Its
# margin keeps the CYCLE_CONSENSUS_YEARS hold. With two years, MU's +100% then +16%
# (Bigdata.com import, FY27 $277B) compounded a peak quarter into FV $851.92 vs $440.32
# without consensus.
CYCLE_CONSENSUS_REVENUE_YEARS = 1
CYCLE_CONSENSUS_NOTE = "รายได้ใช้ consensus ปีที่ 1 แล้วโตตามรอบ; margin ถือถึงปีที่ 2 แล้วกลับสู่ค่าปกติของรอบ"
DCF_TERMINAL_HEAVY = 85.0       # % of firm value in the terminal value worth a flag
S2C_DEFAULT = 1.5               # sales-to-capital when neither the firm nor industry has one
S2C_BAND = (0.4, 6.0)           # plausible range for a firm's own sales-to-capital
QUOTE_SHARES_TOLERANCE = 0.15   # filing vs quote share count before we trust the quote


def _quote_shares(f, cap):
    """The share count per-share values are divided by, in the QUOTE's unit. A
    depositary listing (one ADR = several ordinary shares) files ordinary shares while
    the price is per ADR; market cap / price recovers the ADR count."""
    sh = share_count(f)
    if cap.mcap and f.price:
        implied = cap.mcap / f.price
        if not sh or abs(sh / implied - 1) > QUOTE_SHARES_TOLERANCE:
            _add_flag(f, (f"intrinsic value per share uses market cap / price "
                          f"({implied/1e6:,.0f}M shares) - the filed count "
                          f"{(sh or 0)/1e6:,.0f}M is in a different unit"))
            return implied
    return sh


def _dcf_sales_to_capital(f, cap):
    """Marginal sales-to-capital: the firm's own revenue / invested capital, held
    inside [0.5x, 2x] of its Damodaran industry's (else a plausible band). Returns
    (ratio, label)."""
    ind = getattr(f, "industry_sales_to_capital", None)
    own = (f.revenue / cap.ic) if (f.revenue and cap.ic and cap.ic > 0) else None
    if own is not None:
        lo, hi = (0.5 * ind, 2.0 * ind) if ind else S2C_BAND
        s2c = _clamp(own, lo, hi)
        if abs(s2c - own) > 1e-9:
            return s2c, (f"own {own:.2f} held to {s2c:.2f} "
                         f"({'industry ' + format(ind, '.2f') + ' x0.5-2' if ind else 'band'})")
        return s2c, f"own {own:.2f}"
    if ind:
        return ind, f"industry {ind:.2f}"
    return S2C_DEFAULT, f"default {S2C_DEFAULT}"


# A consensus year counts only with enough analysts behind it: three for the two years
# every broker models, ten for years 3-5, whose coverage thins out. The old rule averaged
# year 2 with the LAST row whatever its coverage (MSFT's year-5 30.1% held its DCF
# growth at 24.9% for five years).
# D4 (audit 2026-12-12): consensus drives years 1-2 only; the DCF fades from there to the
# stable rate by the end of the moat's growth period. The analysts' own years 3-5, read
# under the old coverage rules, are a CEILING on that fade, never a floor: dropping a
# decelerating out-year must not let the extrapolation run above what analysts forecast
# (NVDA: consensus 18%, 9%, 7% in years 3-5 against a 30% fade start).
PATH_MIN_ANALYSTS_NEAR, PATH_MIN_ANALYSTS_FAR, PATH_MAX_YEARS = 3, 10, 2
OUTYEAR_CEILING_YEARS = 5
# An out-year (3-5) that re-accelerates by more than this over the year before is a
# provider artefact, not a forecast: FMP's TSLA FY2029 row read +54% after +19% (the
# quarterly sum is about +15%), MSFT's FY2031 +30% after +17%. Held at the year before.
PATH_MAX_REACCEL = 0.10
# Consensus years are used as reported (round 8, user decision 2026-10-21): the 30%
# GROWTH_CAP held AVGO's 66%/64% consensus (40-49 analysts, matching published FY26-27
# estimates) at 30%. It now bounds the years the DCF EXTRAPOLATES past the consensus
# (the fade starts from at most 30%); this ceiling only catches broken rows.
CONSENSUS_SANITY_CAP = 1.0
# a fiscal year whose M&A spend exceeds this share of the prior year's revenue bought
# its growth; it is left out of the organic rate
INORGANIC_ACQ_SHARE = 0.10
NO_ACQUISITION_DATA = "ไม่มีข้อมูลการซื้อกิจการ — growth อาจรวม M&A"


NTM_REBASE_NO_ANNUAL = ("consensus growth not re-cut to the TTM clock: no dated annual report "
                        "to measure how far TTM runs past the fiscal year - year-1 growth may "
                        "double-count growth already inside TTM")


def _rebase_fraction(f):
    """How far into the next fiscal year the TTM base reaches, in years (0-1): the
    latest reported period end against the last fiscal-year end. None when it cannot
    be measured (no dated annual revenue, no period end), which is not the same as 0
    (TTM IS the fiscal year)."""
    ann = sorted(f.revenue_annuals_dated or [], reverse=True)
    if not ann or not ann[0][1] or not f.fiscal_year:
        return None
    try:
        fy0 = datetime.date.fromisoformat(str(ann[0][0])[:10])
        last = datetime.date.fromisoformat(str(f.fiscal_year)[:10])
    except ValueError:
        return None
    return max(0.0, min(1.0, (last - fy0).days / 365.25))


def ntm_rebase(f, rows):
    """Consensus fiscal-year growth re-cut to the DCF's clock. The DCF starts from TTM
    revenue; the consensus rows grow fiscal year over fiscal year from the last annual
    report. Halfway through a year TTM already holds half of year 1's growth, and
    applying the whole of it again overstated revenue (LLY TTM is 1.22x FY2025, then
    +36% on top). Each year's revenue level is interpolated (geometrically) at the
    TTM's offset, and growth is measured from the TTM itself. Analyst counts are kept.
    Without a dated annual report the offset cannot be measured: the rows go through
    as reported and the card says so (A8), instead of reading "unmeasured" as "aligned"."""
    if not rows or not f.revenue:
        return rows
    frac = _rebase_fraction(f)
    if frac is None:
        _add_flag(f, NTM_REBASE_NO_ANNUAL)
        return rows
    if frac < 0.05:
        return rows
    ann = sorted(f.revenue_annuals_dated or [], reverse=True)
    if any(g is None for g, _ in rows):
        rows = rows[:next(i for i, (g, _) in enumerate(rows) if g is None)]
        if not rows:
            return rows
    lv = [ann[0][1]]
    for g, _ in rows:
        lv.append(lv[-1] * (1 + g))

    def level(s):
        i = int(s)
        if i >= len(lv) - 1:
            return lv[-1] * (1 + rows[-1][0]) ** (s - (len(lv) - 1))
        return lv[i] ** (1 - (s - i)) * lv[i + 1] ** (s - i)
    out, prev = [], f.revenue
    for k in range(1, len(rows) + 1):
        nxt = level(frac + k)
        out.append([round(nxt / prev - 1, 4), rows[k - 1][1]])
        prev = nxt
    return out


def consensus_growth_path(f, held=None, rebase=True, max_years=None):
    """Consensus revenue growth year by year: [g1, g2, ...], as reported up to
    CONSENSUS_SANITY_CAP (GROWTH_CAP bounds only the extrapolated years, in fcff_dcf).
    Years 1-2 need PATH_MIN_ANALYSTS_NEAR or the path stops there. Years 3-5 with
    PATH_MIN_ANALYSTS_FAR are taken as reported; with fewer they are held at or below
    the year before; any out-year jumping more than PATH_MAX_REACCEL above the year
    before is held there too, and `held` (a list) collects those years. [] when there
    is no usable consensus."""
    rows = f.rev_growth_path or []
    if not rows and f.fwd_growth_y1 is not None:     # facts stored before the path field
        rows = [[f.fwd_growth_y1, f.n_analysts or 0]]
        if f.fwd_growth_near is not None:
            rows.append([f.fwd_growth_near, f.n_analysts_y2 or 0])
    if rebase:
        rows = ntm_rebase(f, rows)
    path = []
    for i, (g, n) in enumerate(rows[:(max_years or PATH_MAX_YEARS)]):
        if g is None:
            break
        g = _clamp(g, -0.05, CONSENSUS_SANITY_CAP)
        if i < 2:
            if (n or 0) < PATH_MIN_ANALYSTS_NEAR:
                break
        elif (n or 0) < PATH_MIN_ANALYSTS_FAR:
            # a thinly covered out-year may slow growth but never re-accelerate it
            # (user decision 2026-10-19: >= 10 analysts are taken as reported)
            g = min(g, path[-1])
        if i >= 2 and g > path[-1] + PATH_MAX_REACCEL:
            if held is not None:
                held.append(f"year {i + 1} {g*100:.0f}% held at {path[-1]*100:.0f}%")
            g = path[-1]
        path.append(g)
    return path


def _organic_years(f):
    """[(fiscal year end, annual revenue growth, bought, years)] newest first, one row per
    step between consecutive observations: `years` is the real span (TSLA's series skips
    FY2019-20, so 2018 -> 2021 is 3 years at +36%/yr, not one year at +151%, E101) and the
    growth is annualized over it. bought when that year's M&A spend exceeded
    INORGANIC_ACQ_SHARE of the year before's revenue. The one rule for "an acquisition
    year", read by organic_growth and through_cycle_growth."""
    from domain.company_type import _years_between
    rev = sorted(f.revenue_annuals_dated or [], reverse=True)
    acq = {d: v for d, v in (f.acquisitions_annuals_dated or [])}
    out = []
    for (d0, r0), (d1, r1) in zip(rev, rev[1:]):
        if not (r1 and r1 > 0 and r0 and r0 > 0):
            continue
        n = max(1, round(_years_between(d0, d1)))
        out.append((d0, (r0 / r1) ** (1 / n) - 1, (acq.get(d0) or 0) / r1 > INORGANIC_ACQ_SHARE, n))
    return out


def through_cycle_growth(f):
    """(growth, note): a cyclical's organic revenue growth across its cycle window (up to
    NORMAL_YEARS fiscal years, the margin's window): the geometric mean of the years
    _organic_years does not mark as acquisitions. None when no clean year exists."""
    import math
    years = _organic_years(f)[:NORMAL_YEARS - 1]
    clean = [(g, n) for _, g, bought, n in years if not bought and g > -1]
    if not clean:
        return None, "no clean fiscal year in the cycle window"
    g = math.prod((1 + x) ** n for x, n in clean) ** (1 / sum(n for _, n in clean)) - 1
    bought = [d for d, _, b, _ in years if b]
    return g, (("acquisition years " + ", ".join(bought) + " left out") if bought else None)


def cycle_growth(f, g_stable):
    """(growth, source) for a cyclical's years after any consensus (E92-E94): its
    through-cycle organic growth, never above the stable rate. From a normalized base a
    faster rate needs an analyst to say the cycle changed; the recent rate is a phase of
    the cycle (MU FY23 -> FY26 +103%/yr, FY17 -> FY26 +23%/yr)."""
    g_tc, note = through_cycle_growth(f)
    n = sum(y[3] for y in _organic_years(f)[:NORMAL_YEARS - 1])
    if g_tc is None:
        return g_stable, f"stable {g_stable*100:.1f}%/yr ({note})"
    g = _clamp(min(g_tc, g_stable), -0.05, GROWTH_CAP)
    held = f", held at the stable {g_stable*100:.1f}%" if g_tc > g_stable else ""
    # an empty series is "not read", not "no deals": the scout's SEC part carries none,
    # and a filer may tag its deals under a concept ACQUISITION_TAGS does not list (E102)
    no_acq = "" if f.acquisitions_annuals_dated else f"; {NO_ACQUISITION_DATA}"
    return g, (f"through-cycle organic {g_tc*100:.1f}%/yr over {n} years{held}"
               + (f" ({note})" if note else "") + no_acq)


def organic_growth(f):
    """(growth, note): realised revenue growth with acquisition years left out. The
    latest fiscal year whose M&A spend stayed under INORGANIC_ACQ_SHARE of the year
    before's revenue, looking back three years, and never above the clean 3-year CAGR
    when all three years are clean. None when no clean year exists."""
    rev = sorted(f.revenue_annuals_dated or [], reverse=True)
    years = _organic_years(f)[:3]
    if not years:
        return None, None
    clean = [g for _, g, bought, _ in years if not bought]
    bought = [d for d, _, b, _ in years if b]
    if not clean:
        return None, "every recent year was acquisition-driven"
    g = clean[0]
    if len(clean) == 3 and len(rev) > 3 and rev[3][1] > 0:
        g = min(g, (rev[0][1] / rev[3][1]) ** (1 / 3) - 1)
    note = ("organic: acquisition years " + ", ".join(bought) + " left out") if bought else None
    return g, note


def peak_weight(cyc, margin):
    """How far a cyclical's start margin (raw, already held to the peak line) sits
    between its normal margin (0) and the peak line (1), linear between (E107). The
    peak treatment of consensus (E93) applies in that proportion, so nothing in the
    fair value switches when the margin crosses the line or the normal."""
    lo, hi = cyc.normal_margin, peak_line(cyc)
    return _clamp((margin - lo) / (hi - lo), 0.0, 1.0) if hi > lo else 0.0


def _faded_path(path, g_stable, total_years, fade_start_cap, years=fcff_dcf.HIGH_YEARS):
    """`path` extended to `years` with fcff_dcf's own fade to g_stable, so fcff_dcf
    values the extended path exactly as it values `path` (the fade is linear in the
    year, so it restarts on the same line)."""
    if len(path) >= years:
        return list(path)
    k, start = len(path), min(path[-1], fade_start_cap)
    return list(path) + [start + (g_stable - start) * (t - k) / (total_years - k)
                         for t in range(k + 1, years + 1)]


# After the consensus years, with no analysts' years 3-5 to cap the fade: growth closes 40%
# of its distance to 5% a year, then to g_stable. The rule and both numbers come from the
# locked test of 2026-12-27 (8,528 company-years; revenue error -22% against the linear fade).
TESTED_FADE_KEEP, TESTED_FADE_TOWARD, TESTED_FADE_YEARS = 0.6, 0.05, 5


def _tested_fade(path, g_stable, total_years):
    k, start = len(path), min(path[-1], GROWTH_CAP)
    out = list(path)
    for t in range(k + 1, total_years):
        toward = TESTED_FADE_TOWARD
        if t > TESTED_FADE_YEARS:
            toward += (g_stable - toward) * (t - TESTED_FADE_YEARS) / (total_years - TESTED_FADE_YEARS)
        out.append(toward + (start - toward) * TESTED_FADE_KEEP ** (t - k))
    return out


def consensus_fade(f, path, g_stable, total_years, cyclical=True):
    """D4: the analysts' years 1-2 as reported, then a fade to g_stable; the analysts'
    own years 3-5 (OUTYEAR_CEILING_YEARS) cap the fade where they are lower, and the
    fade restarts from where the capped path ended. A firm that is not cyclical and has no
    analysts' year beyond `path` takes _tested_fade instead (user decision 2026-12-29:
    ASML on Yahoo's two years alone was $1,523 against $850 with five). (path, note)."""
    full = _faded_path(path, g_stable, total_years, GROWTH_CAP, years=total_years - 1)
    ceil = consensus_growth_path(f, max_years=OUTYEAR_CEILING_YEARS)
    if not cyclical and len(ceil) <= len(path) and total_years > TESTED_FADE_YEARS:
        return (_tested_fade(path, g_stable, total_years),
                "; no analysts' years 3-5, so growth closes 40% of the way to 5% each year")
    capped = list(path)
    for i in range(len(path), len(ceil)):
        capped.append(min(full[i], ceil[i]))
    capped = _faded_path(capped, g_stable, total_years, GROWTH_CAP, years=total_years - 1)
    note = (f"; analysts' years {len(path) + 1}-{len(ceil)} cap the fade"
            if any(c < g - 1e-9 for c, g in zip(capped, full)) else "")
    return capped, note


def _dcf_revenue_growth(f, gr, cyc=None, weight=0.0, total_years=fcff_dcf.TOTAL_YEARS):
    """Revenue growth path for the explicit years and where it came from:
    (path, source, basis). basis is "consensus", or "historical" when no analyst path
    exists (the Price pillar then refuses to rate above neutral). After the path,
    fcff_dcf fades linearly to the stable growth rate by year 10. A cyclical at its
    peak line (weight 1) takes CYCLE_CONSENSUS_REVENUE_YEARS of consensus, then its
    cycle_growth (E93); at or below its normal margin (weight 0) the analyst path is
    read like any firm's (E100); between, the two paths year by year in proportion
    (E107). Without consensus, cycle_growth from today's revenue (E92), never the
    trough-to-peak CAGR."""
    held = []
    path = consensus_growth_path(f, held)
    if held:
        _add_flag(f, "consensus out-year re-accelerates past +10pp - provider artefact: "
                     + "; ".join(held))
    if cyc is not None and not path:
        g_c, g_src = cycle_growth(f, gr.g_stable)
        return [g_c], g_src + "; no consensus", "historical"
    if cyc is not None:
        src = f.provenance.get("rev_growth_path") or "consensus"
        full = consensus_fade(f, path, gr.g_stable, total_years)[0]
        if weight <= 0:
            return full, f"consensus revenue growth ({src}, {len(path)}y)", "consensus"
        # consensus past year 1 is the peak seen forward (E93, E124)
        g_c, g_src = cycle_growth(f, gr.g_stable)
        used = path[:CYCLE_CONSENSUS_REVENUE_YEARS]
        peak = used + [g_c] * max(0, fcff_dcf.HIGH_YEARS - len(used))
        out = [(1 - weight) * a + weight * b for a, b in zip(full, peak)]
        _add_flag(f, (f"{CYCLE_CONSENSUS_NOTE}: consensus {', '.join(f'{x*100:+.0f}%' for x in used)} "
                      f"at the start margin, then margin to its normal and growth {g_src}"
                      + (f" ({len(path) - len(used)} later consensus year(s) not used)"
                         if len(path) > len(used) and weight >= 1 else "")
                      + (f"; {weight*100:.0f}% of the way from normal to the peak line, so the "
                         f"path is that share of this and the rest the full consensus"
                         if weight < 1 else "")))
        return (out, f"consensus revenue growth ({src}, {len(used)}y), then {g_src}"
                + (f" (peak weight {weight:.2f})" if weight < 1 else ""), "consensus")
    if path:
        src = f.provenance.get("rev_growth_path") or "consensus"
        capped, note = consensus_fade(f, path, gr.g_stable, total_years, cyclical=False)
        return capped, (f"consensus revenue growth ({src}, {len(path)}y), then a fade to "
                        f"{gr.g_stable*100:.1f}%{note}"), "consensus"
    path, src = _historical_growth(f, gr)
    return path, src, "historical"


def _historical_growth(f, gr):
    """(path, source): the firm's own realised revenue growth, acquisition years left
    out, as a one-rate path that fcff_dcf fades to the stable rate. The DCF's growth
    without consensus, and the "history" value-driver source beside it."""
    g, note = organic_growth(f)
    if g is None:
        real = [x for x in (gr.rev_growth_yoy, gr.actual_3y) if x is not None]
        if real:
            g, note = min(real), note
        else:
            return [_clamp(gr.growth, -0.05, GROWTH_CAP)], "EPS growth (no revenue history)"
    src = "historical revenue growth, fading (no consensus)" + (f"; {note}" if note else "")
    return [_clamp(g, -0.05, GROWTH_CAP)], src


CYCLE_CHECK_NEUTRAL = "ค่าเทียบรอบวัฏจักร"


def _cycle_check_label(value, fv, body):
    """A check is a Bear only when it sits below the fair value; above it (TSLA under its
    trend, $42 vs a $26 FV) it is a neutral comparison (E101)."""
    below = fv is None or value <= fv
    return (f"Bear cross-check: {body}" if below
            else f"{CYCLE_CHECK_NEUTRAL} (สูงกว่า FV): {body}")


def cycle_checks(f, kw, cyc, fv=None):
    """Cross-checks for a cyclical, shown beside the fair value `fv` and never in it
    (E92), labelled Bear only when below it. Both rest on the log-linear revenue trend through the cycle window, whose
    slope the newest (peak) year sets largely, which is why it left the primary path:
      trend_revenue  revenue converges to the trend over CYCLICAL_MARGIN_YEARS while the
                     margin reverts, then grows at the trend's slope (the old primary)
      average_ebit   the window's average EBIT as a constant margin on the trend revenue,
                     growing at the slope (Damodaran's absolute average)
    [{name, value, label}] on the anchor's own kw; [] without a trend."""
    revd = sorted(f.revenue_annuals_dated or [], reverse=True)[:NORMAL_YEARS]
    trend, slope = revenue_trend(revd)
    if not trend or not f.revenue:
        return []
    try:
        from domain.company_type import _years_between
        dt = max(0.0, _years_between(f.fiscal_year, revd[0][0]))
    except (TypeError, ValueError):
        dt = 0.0
    base, g, n = trend * (1 + slope) ** dt, _clamp(slope, -0.05, GROWTH_CAP), CYCLICAL_MARGIN_YEARS
    lease = kw["margin_target"] - cyc.normal_margin
    out = []
    g_conv = (base * (1 + g) ** n / f.revenue) ** (1 / n) - 1
    v = fcff_dcf.value(**dict(kw, growth_path=[g_conv] * n + [g] * (fcff_dcf.HIGH_YEARS - n),
                              g_high=g_conv, margin_years=n, margin_hold=0))
    if v:
        out.append({"name": "trend_revenue", "value": round(v["per_share"], 2),
                    "label": _cycle_check_label(v["per_share"], fv, (
                        f"รายได้กลับเข้าเส้น trend ${base/1e9:.1f}B ใน {n} ปี "
                        f"แล้วโต {g*100:.1f}%/ปี (log-linear {len(revd)} ปีงบ ความชันมาจากปีล่าสุด "
                        f"จึงไม่ใช้เป็น FV)"))})
    rev_list = ([r for _, r in revd] if (f.operating_income_annuals_dated and revd)
                else list(f.revenue_annuals or [])[:NORMAL_YEARS])
    ebit = [m * r for m, r in zip(_margin_history(f)[:NORMAL_YEARS], rev_list)
            if m is not None and r]
    if ebit:
        avg = sum(ebit) / len(ebit)
        m_avg = avg / base + lease
        v = fcff_dcf.value(**dict(kw, revenue=base, margin_now=m_avg, margin_target=m_avg,
                                  growth_path=[g] * fcff_dcf.HIGH_YEARS, g_high=g, margin_hold=0))
        if v:
            out.append({"name": "average_ebit", "value": round(v["per_share"], 2),
                        "label": _cycle_check_label(v["per_share"], fv, (
                            f"EBIT เฉลี่ย {len(ebit)} ปีงบ ${avg/1e9:.1f}B "
                            f"บนรายได้ trend ${base/1e9:.1f}B (Damodaran: absolute average)"))})
    return out


def _lease_ebit_addback(f, cap, rf):
    """Interest on operating leases to add back to EBIT. The lease liability is debt
    in the DCF (cap.debt_eff) and capital in sales-to-capital, so EBIT must stop
    charging its financing cost (Damodaran). Under US GAAP the whole lease cost sits
    in EBIT; under IFRS 16 the interest is already below EBIT, so nothing to add."""
    if not cap.lease or getattr(f, "accounting_standard", None) == "ifrs":
        return 0.0
    return cap.lease * (cap.kd_pre if cap.kd_pre else rf + DEFAULT_KD_SPREAD)


def _normal_margin(f):
    """Median operating margin of the last five fiscal years (one-time add-backs
    applied, _margin_history), or None with fewer than three. Damodaran sets the
    target margin from the firm's sustainable margin, not one year: on TTM alone the
    2026 managed-care trough was valued forever (ELV 2.8% vs a 5.2% median)."""
    return own_normal_margin(_margin_history(f))


COVERAGE_WARN_BELOW = 1.5     # E190: TTM EBIT / interest under this warns
COVERAGE_TTM_WARN = ("ความสามารถชำระดอกเบี้ยจริงวันนี้ต่ำ: EBIT TTM ÷ ดอกเบี้ย = {ttm}× "
                     "(ต่ำกว่า 1.5×; ติดลบหรือเป็นศูนย์ = EBIT TTM ไม่พอจ่าย) "
                     "Kd และ WACC ใน DCF ยังใช้ EBIT ที่ margin ปกติ {dcf}×")
COVERAGE_DCF_WARN = ("ความสามารถชำระดอกเบี้ยต่ำแม้ที่ margin ปกติ: EBIT ของ DCF ÷ ดอกเบี้ย = {dcf}× "
                     "(ต่ำกว่า 1.5×; EBIT TTM ÷ ดอกเบี้ย = {ttm}×)")


def _coverage_display(f, cap):
    """kd_coverage_ttm_x: TTM EBIT / interest. kd_coverage_shown_x: the lower of that and
    the DCF's coverage, so the chip never jumps (K10 showed 0x at EBIT 0 and 131x at EBIT
    +$1). kd_coverage_warn when the TTM figure is below COVERAGE_WARN_BELOW (AXON 0.6x).
    Display only: Kd/WACC keep the DCF's coverage (E131, E180, E190)."""
    oi, ie = f.operating_income, f.interest_expense
    ttm = (oi / ie) if (oi is not None and ie and ie > 0) else None
    dcf = cap.coverage
    vals = [x for x in (ttm, dcf) if x is not None]
    shown = min(vals) if vals else None
    fmt = lambda x: f"{x:.1f}" if x is not None else "–"
    if ttm is not None and ttm < COVERAGE_WARN_BELOW:
        warn = COVERAGE_TTM_WARN.format(ttm=fmt(ttm), dcf=fmt(dcf))
    elif dcf is not None and dcf < COVERAGE_WARN_BELOW:
        # E197 (K10b verify 4): the chip shows the DCF figure below 1.5x, so it warns too
        warn = COVERAGE_DCF_WARN.format(ttm=fmt(ttm), dcf=fmt(dcf))
    else:
        warn = None
    return {"kd_coverage_ttm_x": round(ttm, 2) if ttm is not None else None,
            "kd_coverage_shown_x": round(shown, 2) if shown is not None else None,
            "kd_coverage_warn": warn}


# E127/E131: the synthetic rating's coverage reads the scoring EBIT ("scoring") or the DCF's
# normal ("valuation"). E131 (N2): "valuation", as in E119: the DCF values the normal, so
# its discount rate reads the same EBIT; on "scoring" each trend-weight step moved FV
# (AMCX $41.41 <-> $78.76, MOH $272.52 <-> $566.22). See SPEC R96.
COVERAGE_ON = "valuation"


def _dcf_target_margin(f, m_now, own=None, m_adj=0.0, moat=None):
    """Where the FCFF DCF's margin goes, by the measured moat (D3, audit 2026-12-12):
        own'  = max(today, own 5-year median) (today with no median; the lease add-back
                `m_adj` is added to the median like to today's)
        none   -> the industry margin: excess margins are competed away, a thin one
                  rises to what the industry earns (both directions)
        narrow -> halfway between own' and the industry margin
        wide   -> own': a durable advantage holds the firm's own margin
    With no industry margin the target is own'. An unmeasured moat (< 4 years) reads
    as narrow, like the DCF's length. Returns (margin, label)."""
    ind = getattr(f, "industry_margin", None)
    moat = moat or "narrow"
    ownp = max(m_now, own + m_adj) if own is not None else m_now
    if not ind or ind <= 0:
        if own is not None and ownp > m_now + 1e-12:
            return ownp, (f"5y median {ownp*100:.1f}% (today's {m_now*100:.1f}% is below the "
                          f"firm's own normal; no industry margin)")
        return ownp, f"own margin {ownp*100:.1f}% (no industry margin)"
    if moat == "none":
        return ind, (f"industry margin {ind*100:.1f}% (moat none: own {ownp*100:.1f}% "
                     f"converges to the industry)")
    if moat == "wide":
        return ownp, f"own margin {ownp*100:.1f}% held (moat wide; industry {ind*100:.1f}%)"
    t = (ownp + ind) / 2
    return t, (f"halfway {t*100:.1f}%: own {ownp*100:.1f}% and industry {ind*100:.1f}% "
               f"(moat narrow)")


class _MarginPlan(NamedTuple):
    start: float                    # the margin the DCF starts at (a cyclical's held to its line)
    target: float                   # where it reverts
    label: str
    years: int                      # years to revert
    weight: float                   # a cyclical's peak weight (0 otherwise)
    cyc: Optional[object]           # the Cycle, cyclicals only


def _margin_plan(f, ctype, m_adj=0.0, oi=None, moat=None):
    """The FCFF DCF's margin path, start and target, from facts alone (no capital):
    the DCF reads it with the lease add-back `m_adj`, the cost of debt and the terminal
    ROIC with none (valuation_oi), so both see the same normalization. A cyclical starts
    at today's margin held to its peak line and reverts to its own multi-year median;
    any other firm keeps its own (_dcf_target_margin), or its 5-year median when today
    sits below it. None when a loss-making firm has no positive median to revert to.
    `oi` replaces the TTM operating income (the ROIC basis reads it without the add-back)."""
    m_now = (f.operating_income if oi is None else oi) / f.revenue + m_adj
    cyc = cycle_of(f) if ctype is CompanyType.CYCLICAL else None
    if cyc is not None:
        norm = cyc.normal_margin
        target, t_label = norm + m_adj, f"normalized median {norm*100:.1f}% ({cyc.margin_years}y)"
        # D39 (2026-12-14): D3 is NOT applied to a cyclical. Its target stays its own
        # through-cycle median (Damodaran's normalized margin: own average margin x current
        # revenue); moat already enters through the terminal ROIC and the growth length
        # (D2/D30, as Morningstar's Stage II), so a moat-driven margin counts it twice
        # (MU with an import $785 -> $1,059). A short or acquisition-broken window is
        # shown beside the value (cycle_cross_check), never in it.
        # E105: ONE fair value. Above the peak line the DCF starts at the line, so a
        # bigger peak never raises the value (MU OI x0.6..x2.0: $440.32 throughout),
        # and at the line the start is today's margin, so the value is continuous.
        start = min(m_now, peak_line(cyc) + m_adj)
        return _MarginPlan(start, target, t_label,
                           CYCLICAL_MARGIN_YEARS, peak_weight(cyc, start - m_adj), cyc)
    norm = _normal_margin(f)
    # a profitable firm with a TTM loss (E112, classify) reverts to its own 5-year
    # median below; with no such median there is nothing to revert to
    if m_now <= 0 and (norm is None or norm <= 0):
        return None
    target, t_label = _dcf_target_margin(f, m_now, norm, m_adj, moat)
    return _MarginPlan(m_now, target, t_label, 5, 0.0, None)


def valuation_oi(f, ctype, oi=None):
    """The operating income the cost of debt (synthetic rating) and the terminal ROIC
    read (E119): the DCF's start margin (a cyclical's held to its peak line, E113) or,
    when the DCF reverts upward, its target, times today's revenue. A trough TTM the
    DCF does not value is not the firm's debt capacity or its stable-phase return.
    Lease add-back excluded on both sides: interest_expense excludes lease interest.
    Other firms, and any without a margin plan: returns_oi as before. `oi` replaces
    the TTM operating income (E126: the same EBIT without the one-time add-back)."""
    oi = f.operating_income if oi is None else oi
    oi_r = returns_oi(f, oi, f.revenue)
    if (ctype not in (CompanyType.STANDARD, CompanyType.CYCLICAL) or oi_r is None
            or not f.revenue or f.revenue <= 0):
        return oi_r
    if ctype is CompanyType.CYCLICAL:
        plan = _margin_plan(f, ctype, oi=oi)
        return oi_r if plan is None else max(oi_r, plan.target * f.revenue)
    # T1-04 (audit 2026-12-12): one normalized EBIT, the firm's OWN normal: a trough
    # TTM is lifted to its 5-year median margin, never to a story target (an industry
    # margin is where the DCF goes, not what the firm earns today)
    norm = _normal_margin(f)
    return max(oi_r, norm * f.revenue) if (norm is not None and norm > 0) else oi_r


# E130: the trend weight's two ramps, in percentage points of margin. w rises from 0 at
# d = 0 to 1 at d = TREND_FULL_D (the newest quarter's one-time-adjusted margin over the
# same quarter a year earlier), times a ramp from 0 at a 0% newest margin to 1 at
# TREND_FULL_M (a quarter at a loss is never "up"). K3's switch flipped on ELV's 0.09 pt.
TREND_FULL_D, TREND_FULL_M = 2.0, 1.0


class Trend(NamedTuple):
    w: float                        # weight of the DCF's normal in the scoring EBIT, 0..1
    d_pts: Optional[float]          # newest adjusted margin minus the trend base, pt
    m_last: Optional[float]         # newest quarter's adjusted margin (decimal)
    m_prior: Optional[float]        # the year-ago quarter's (decimal)
    last: Optional[str]
    prior: Optional[str]
    reason: str                     # "ok" | "no_quarters" | "no_year_ago"
    m_base: Optional[float] = None  # E135: max(year-ago, median of the 4 quarters before the newest)
    w_trend: float = 0.0            # clamp(d / 2pt, 0, 1)
    w_level: float = 0.0            # E135: clamp((newest - TTM) / (normal - TTM), 0, 1)
    level: Optional[float] = None   # the unclamped level, None when normal <= TTM
    m_ttm: Optional[float] = None   # the TTM margin the level reads (decimal)
    m_norm: Optional[float] = None  # the DCF's normal margin the level reads (decimal)
    season: float = 0.0             # E140: seasonal strength s in [0, 1] (seasonal_strength)


# E140: seasonality is a strength, not a switch. A quarter's offset is its adjusted margin
# less the median of the four quarters around it (one before, two after), over the last
# SEASON_QUARTERS quarters (the newest takes no part). Per slot (the quarter's end month)
# with 2+ offsets: the median offset, centred on the mean over the slots (a margin that
# rises every quarter, whose offsets share one sign in every slot, is not seasonal).
# A^2 = the mean square of the centred slot medians (the pattern), N^2 = the mean over
# the slots of the mean square distance of an offset from its slot's median (how far a
# year strays; a charge in one year counts in full, so GILD's -36 pt Q1 2024 or HOG's
# -77 pt Q4 2025 weigh against the pattern):
#     s = A^2 / (A^2 + (SEASON_K x N)^2 + SEASON_FLOOR^2)
# s is continuous in every quarter: K5's switch (3 same-sign offsets, the largest at
# most 3x the smallest, 2 such slots) moved CMCSA's w 0 -> 1 when its June 2025 quarter
# moved 0.25 pt, and flagged 17 of the 180 cached filers, not the 2 its comment named.
# SEASON_K 0.75 (tried 0.5-2 on CMCSA, LYV, PEP, DRS, ELV, GILD, UNH, HOG, BIIB, F): the
# largest move of w from a 0.25 pt shift in an old quarter is 0.09 (PEP), LYV's Q3
# scores w 0.08 (its level, blended at s 0.90), GILD 0.14, UNH 0.11.
SEASON_QUARTERS, SEASON_K, SEASON_FLOOR = 17, 0.75, 0.005


def _slot(d):
    from datetime import timedelta
    return (_qdate(d) - timedelta(days=7)).month


def seasonal_strength(adj, ds):
    """s in [0, 1]: how consistently each fiscal quarter's offset repeats (E140).
    `adj` {quarter: adjusted margin}, `ds` its quarters oldest first. 0 with fewer than
    three slots of 2+ offsets."""
    import math
    import statistics
    hist = ds[-SEASON_QUARTERS:-1]
    offs = {}
    for i in range(1, len(hist) - 2):
        win = hist[i - 1:i + 3]
        if (_qdate(win[-1]) - _qdate(win[0])).days > 300:
            continue
        offs.setdefault(_slot(hist[i]), []).append(adj[hist[i]] - statistics.median(adj[d] for d in win))
    slots = {k: v for k, v in offs.items() if len(v) >= 2}
    if len(slots) < 3:
        return 0.0
    med = {k: statistics.median(v) for k, v in slots.items()}
    mu = sum(med.values()) / len(med)
    a2 = sum((m - mu) ** 2 for m in med.values()) / len(med)
    n2 = sum(sum((o - med[k]) ** 2 for o in v) / len(v) for k, v in slots.items()) / len(slots)
    den = a2 + SEASON_K ** 2 * n2 + SEASON_FLOOR ** 2
    return a2 / den if den > 0 else 0.0


def _qdate(d):
    from datetime import date
    return date.fromisoformat(str(d)[:10])


def trend_weight(f, ctype=None):
    """The E130/E135/E139/E140 trend weight. The newest reported quarter, after the TTM's
    one-time add-back rule (one_time.quarter_addbacks: its share of its trailing year's
    add-back, E134), is tested two ways, s = seasonal_strength (E140):
      trend  d = newest - base, base = s x the same-quarter base (max(year-ago, median of
             the same quarter 1-3 years before)) + (1 - s) x max(the same quarter a year
             earlier (330-400 days before), the median of the 4 quarters before the
             newest) (E135: a year-ago quarter depressed by a one-off outside the four tag
             groups cannot buy full lift: HOG -72.8%, BIIB 1.0%); w_trend = clamp(d / 2pt, 0, 1)
      level  (newest - (s x same-quarter base + (1 - s) x TTM)) / (normal - TTM) when the
             DCF's normal is above the TTM (E135: GILD's clean 42.2% quarter sits above
             its 36.3% normal while the TTM carries $7.25B of charges); the TTM is the
             window of the same quarters (E139); w_level = clamp(level, 0, 1)
    w = max(w_trend, w_level) x clamp(newest / 1pt, 0, 1) (a quarter at a loss is never
    up). w is 0 with no quarters or no year-ago quarter (the flag says so, E133)."""
    oq, rq = f.operating_income_quarters or {}, f.revenue_quarters or {}
    ds = sorted(d for d in oq if oq.get(d) is not None and rq.get(d))
    if not ds:
        return Trend(0.0, None, None, None, None, None, "no_quarters")
    from domain.one_time import quarter_addbacks
    add = quarter_addbacks(f)
    adj = {d: (oq[d] + add.get(d, 0.0)) / rq[d] for d in ds}
    m_last = adj[ds[-1]]
    ramp_m = min(1.0, max(0.0, m_last * 100 / TREND_FULL_M))
    try:
        season = seasonal_strength(adj, ds)
    except ValueError:
        season = 0.0
    # the level: the newest quarter against the TTM and the normal the DCF values. E139:
    # the TTM it reads is the window of the same quarters m_last comes from (filed + the
    # add-back each was allocated, one_time.window_addbacks), so the two sides share one
    # base. The TTM tags can disagree: a charge tag whose last figure is the prior FY
    # reads that FY as its TTM (PEP's $1.99B 2025 impairment in a TTM to September 2026),
    # and K5's level divided that gap by (normal - TTM).
    from domain.one_time import _window
    lvl = m_ttm = m_norm = None
    w_level = 0.0
    rev = getattr(f, "revenue", None)
    win = _window(ds, ds[-1])
    r_win = sum(rq[d] for d in win)
    if rev and rev > 0 and getattr(f, "operating_income", None) is not None and r_win > 0:
        ct = ctype if ctype is not None else _classified(f)[0]
        ttm_oi = returns_oi(f, f.operating_income, rev)
        norm_oi = valuation_oi(f, ct)
        if ttm_oi is not None and norm_oi is not None:
            m_ttm = returns_oi(f, sum(oq[d] + add.get(d, 0.0) for d in win), r_win) / r_win
            m_norm = norm_oi / rev
            # the level runs only where the normal is above the TTM the score blends from
            if norm_oi > ttm_oi * (1 + 1e-12) + 1e-9 and m_norm > m_ttm + 1e-12:
                lvl = (m_last - m_ttm) / (m_norm - m_ttm)
    try:
        last = _qdate(ds[-1])
        prior = [(abs((last - _qdate(d)).days - 364), d) for d in ds[:-1]
                 if 330 <= (last - _qdate(d)).days <= 400]
        before = [d for d in ds[:-1] if 0 < (last - _qdate(d)).days <= 400]
    except ValueError:
        prior, before = [], []
    if not prior:
        return Trend(0.0, None, m_last, None, ds[-1], None, "no_year_ago",
                     m_ttm=m_ttm, m_norm=m_norm, season=season)
    p = min(prior)[1]
    m_prior = adj[p]
    import statistics
    # E140: the base blends the same-quarter base (the same quarter in the years before:
    # a depressed year-ago quarter cannot buy full lift, no other season enters) and the
    # non-seasonal base (max(year-ago, median of the 4 quarters before)) by s; the level
    # compares with s x the same-quarter base + (1 - s) x the TTM
    same = [adj[q] for q in ds[:-1] if any(lo <= (last - _qdate(q)).days <= hi
                                           for lo, hi in ((330, 400), (695, 765), (1060, 1130)))]
    m_same = max(m_prior, statistics.median(same)) if len(same) >= 2 else m_prior
    m_ns = (max(m_prior, statistics.median(adj[q] for q in before[-4:])) if len(before) >= 4
            else m_prior)
    m_base = season * m_same + (1.0 - season) * m_ns
    if lvl is not None:
        lvl = (m_last - (season * m_same + (1.0 - season) * m_ttm)) / (m_norm - m_ttm)
    w_level = min(1.0, max(0.0, lvl)) if lvl is not None else 0.0
    d = (m_last - m_base) * 100
    w_trend = min(1.0, max(0.0, d / TREND_FULL_D))
    w = max(w_trend, w_level) * ramp_m
    return Trend(w, d, m_last, m_prior, ds[-1], p, "ok", m_base=m_base, w_trend=w_trend,
                 w_level=w_level, level=lvl, m_ttm=m_ttm, m_norm=m_norm, season=season)


def scoring_oi(f, ctype, oi=None):
    """The operating income Economics scores and the card's ROIC reads (E127, E130):
        TTM + w x (the DCF's normal - TTM),  w = trend_weight(f).w
    valuation_oi is never below the TTM, so this runs from the TTM (no recovery in the
    adjusted quarters) to the normal (the newest quarter 2 pt or more above a year
    earlier, at a margin of 1% or more). A trough scored on a normal it is not climbing
    back to lifted ELV (margins falling every year since 2021) from ROIC < WACC to a
    +5.75 spread and HOLD -> HOLD/Accumulate."""
    oi = f.operating_income if oi is None else oi
    ttm = returns_oi(f, oi, f.revenue)
    norm = valuation_oi(f, ctype, oi)
    if ttm is None or norm is None:
        return ttm
    if norm <= ttm:
        return norm
    return ttm + trend_weight(f, ctype).w * (norm - ttm)


def _scoring_basis(oi_s, oi_m, oi_r):
    """"ttm" when the scoring EBIT is the TTM, "normal" when it is the DCF's normal,
    "blend" between (E130)."""
    if oi_s is None or oi_m is None or oi_s <= oi_m + 1e-6:
        return "ttm"
    return "normal" if (oi_r is None or oi_s >= oi_r - 1e-6) else "blend"


NO_QUARTERS_FLAG = "ไม่มีข้อมูลรายไตรมาส ให้คะแนนจาก TTM"


def trend_flag(f, t, oi_s, oi_r):
    """The card's line for the E130 trend weight (Thai), with w and d."""
    rev = f.revenue
    tail = (f"terminal ROIC ของ DCF ใช้ margin ปกติ ${oi_r/1e9:.2f}B ({oi_r/rev*100:.1f}%)")
    if t.reason == "no_quarters":
        return (NO_QUARTERS_FLAG + f": Economics และ ROIC บนการ์ดใช้ EBIT TTM "
                f"${f.operating_income/1e9:.2f}B (w = 0); " + tail)
    if t.reason == "no_year_ago":
        return (f"ไม่มีไตรมาสเดียวกันของปีก่อนให้เทียบ ให้คะแนนจาก TTM: Economics และ ROIC บนการ์ดใช้ EBIT TTM "
                f"${f.operating_income/1e9:.2f}B (w = 0); " + tail)
    why = ("ไตรมาสล่าสุดขาดทุน จึงไม่นับว่าฟื้น" if t.m_last <= 0 else
           f"w = max(w_trend {t.w_trend:.2f}, w_level {t.w_level:.2f}) x clamp(margin/{TREND_FULL_M:.0f}%)")
    base = ("ฐาน = max(ไตรมาสเดียวกันปีก่อน, มัธยฐาน 4 ไตรมาสก่อนหน้า)" if t.season < 0.005 else
            f"ฐาน = {t.season:.2f} x ฐานไตรมาสเดียวกันของปีก่อน ๆ + {1 - t.season:.2f} x max(ไตรมาสเดียวกันปีก่อน, มัธยฐาน 4 ไตรมาสก่อนหน้า) "
            f"(ความเป็นฤดูกาล s = {t.season:.2f})")
    lvl = ("" if t.level is None else
           f"; level = {t.level:.2f} (margin ล่าสุดเทียบ TTM {t.m_ttm*100:.1f}% → margin ปกติ {t.m_norm*100:.1f}%"
           + (f", ฐานผสมไตรมาสเดียวกันตาม s = {t.season:.2f}" if t.season >= 0.005 else "") + ")")
    return (f"Economics และ ROIC บนการ์ดใช้ EBIT ${oi_s/1e9:.2f}B ({oi_s/rev*100:.1f}%) = TTM + w x "
            f"(margin ปกติ − TTM), w = {t.w:.2f}: margin ไตรมาสล่าสุด {t.last} หลังปรับรายการครั้งเดียว "
            f"{t.m_last*100:.2f}% เทียบไตรมาสเดียวกันปีก่อน {t.prior} {t.m_prior*100:.2f}%, "
            f"{base} {t.m_base*100:.2f}% (d = {t.d_pts:+.2f} จุด{lvl}; {why}); " + tail)


def roic_basis(f, ctype, ebit_of):
    """(EBIT, the part of the TTM one-time add-back inside it) for a ROIC whose EBIT is
    ebit_of(f, ctype, oi) (E126). The capital takes the add-back exactly as far as the
    EBIT does: all of it when the EBIT is the TTM, none when the EBIT is a normal margin
    the add-back does not move. Before, the add-back reached invested capital but not a
    NOPAT lifted to the target, so a bigger GILD charge raised FV and lowered the rating."""
    e = ebit_of(f, ctype)
    a = f.one_time_addback
    if e is None or not a or f.operating_income is None:
        return e, 0.0
    e0 = ebit_of(f, ctype, f.operating_income - a)
    return e, (e - e0) if e0 is not None else a


# Value-driver sources (plan step 4, domain/facts.DRIVER_SOURCES): every option is an
# automatic source, valued on the same DCF; the user's pick (override "driver_<name>")
# replaces the default for that driver only. Cyclicals keep their through-cycle growth
# and normalized margin (D39): those two are shown, not offered.
DRIVER_LABEL = {
    "growth": {"consensus": "Consensus นักวิเคราะห์", "history": "ประวัติรายได้ของบริษัท"},
    "margin": {"rule": "ตามกฎ moat", "own": "margin ของบริษัทเอง", "industry": "ค่าอุตสาหกรรม (Damodaran)"},
    "s2c": {"rule": "ของบริษัท ในกรอบอุตสาหกรรม", "own": "ของบริษัทเอง ไม่จำกัดกรอบ", "industry": "ค่าอุตสาหกรรม (Damodaran)"},
    "roic": {"rule": "ตามกฎ moat", "wacc": "เท่า WACC ระยะยาว (ไม่มีกำไรส่วนเกิน)", "industry": "ค่าอุตสาหกรรม (Damodaran)"},
    "acq": {"rule": "ไม่บวก amortization กลับ", "acquirer": "ผู้ซื้อกิจการต่อเนื่อง: บวก amortization กลับ และนับเงินซื้อกิจการเป็น reinvestment"},
}
ACQ_MIN_YEARS = 3          # fiscal years of acquisition spend the acquirer story needs
DRIVER_CYCLICAL_LOCK = "หุ้น cyclical ใช้ค่าตามรอบวัฏจักร (D39) จึงไม่มีให้เลือก"


def _driver_option(driver, key, value, patch, note=None, **extra):
    return {"key": key, "label": DRIVER_LABEL[driver][key], "value": value, "patch": patch,
            **({"note": note} if note else {}), **extra}


def acquirer_story(f):
    """(amortization share of revenue, acquisition spend share of revenue, years) for the
    E5 acquirer story, or None: it needs TTM amortization of intangibles and at least
    ACQ_MIN_YEARS fiscal years of acquisition spend matched to revenue on the same date.
    Spend is summed over the last five such years against the same years' revenue, so
    one big deal is spread like the deals a serial acquirer keeps making."""
    am = getattr(f, "intangible_amortization", None)
    if not am or am <= 0 or not f.revenue:
        return None
    rev = {d: v for d, v in (f.revenue_annuals_dated or []) if v}
    pairs = sorted(((d, max(0.0, v or 0.0), rev[d]) for d, v in (f.acquisitions_annuals_dated or [])
                    if d in rev), reverse=True)[:5]
    if len(pairs) < ACQ_MIN_YEARS:
        return None
    spent, sales = sum(p[1] for p in pairs), sum(p[2] for p in pairs)
    return am / f.revenue, (spent / sales if sales > 0 else 0.0), len(pairs)


def _acq_patch(kw, add, rate, on):
    """The acquirer story on top of `kw` as it stands (on), or taken back off it."""
    s = 1 if on else -1
    return {"margin_now": kw["margin_now"] + s * add, "margin_target": kw["margin_target"] + s * add,
            "acq_reinvest_rate": rate if on else 0.0}


def _driver_options(f, cap, gr, cyc, kw, m_now, m_adj, g_basis):
    """{driver: (default key, [options], lock reason or None)} on the DCF as built."""
    out = {}
    hist, hist_src = _historical_growth(f, gr)
    g_opts = []
    if g_basis == "consensus":
        g_opts.append(_driver_option("growth", "consensus", kw["growth_path"][0],
                                     {"growth_path": kw["growth_path"], "g_high": kw["growth_path"][0]}))
    g_opts.append(_driver_option("growth", "history", hist[0],
                                 {"growth_path": hist, "g_high": hist[0]}, hist_src))
    out["growth"] = ("consensus" if g_basis == "consensus" else "history", g_opts,
                     DRIVER_CYCLICAL_LOCK if cyc is not None else None)
    m_opts = [_driver_option("margin", "rule", kw["margin_target"], {"margin_target": kw["margin_target"]})]
    if cyc is None:
        norm = _normal_margin(f)
        ownp = max(m_now, norm + m_adj) if norm is not None else m_now
        ind = getattr(f, "industry_margin", None)
        if ownp > 0:
            m_opts.append(_driver_option("margin", "own", ownp, {"margin_target": ownp}))
        if ind and ind > 0:
            m_opts.append(_driver_option("margin", "industry", ind, {"margin_target": ind}))
    out["margin"] = ("rule", m_opts, DRIVER_CYCLICAL_LOCK if cyc is not None else None)
    s_opts = [_driver_option("s2c", "rule", kw["sales_to_capital"], {"sales_to_capital": kw["sales_to_capital"]})]
    own = (f.revenue / cap.ic) if (f.revenue and cap.ic and cap.ic > 0) else None
    ind = getattr(f, "industry_sales_to_capital", None)
    if own:
        s_opts.append(_driver_option("s2c", "own", own, {"sales_to_capital": own}))
    if ind and ind > 0:
        s_opts.append(_driver_option("s2c", "industry", ind, {"sales_to_capital": ind}))
    out["s2c"] = ("rule", s_opts, None)
    r_opts = [_driver_option("roic", "rule", kw["roic_stable"], {"roic_stable": kw["roic_stable"]}),
              _driver_option("roic", "wacc", kw["wacc_stable"], {"roic_stable": kw["wacc_stable"]})]
    sec = getattr(f, "terminal_roic_sector", None)
    if sec and sec > 0:
        r_opts.append(_driver_option("roic", "industry", sec, {"roic_stable": sec}))
    out["roic"] = ("rule", r_opts, None)
    story = acquirer_story(f)
    if story:
        add, rate, years = story
        out["acq"] = ("rule", [
            _driver_option("acq", "rule", 0.0, {"relative": False}),
            _driver_option("acq", "acquirer", add, {"relative": True},
                           f"amortization {add*100:.1f}% of revenue back into the margin; "
                           f"acquisitions {rate*100:.1f}% of revenue ({years}y) reinvested every year",
                           acq_rate=rate)], None)
    # an option worth the same as the default says nothing new: it stays out
    for d, (dflt, opts, lock) in out.items():
        dv = next(o["value"] for o in opts if o["key"] == dflt)
        out[d] = (dflt, [o for o in opts if o["key"] == dflt or abs(o["value"] - dv) > 1e-6], lock)
    return out


def _resolve_patch(kw, option, used=None):
    """An option's change to `kw`. The acquirer story is relative: it adds to the margins
    as they stand (a margin pick included) and takes them back off for "rule"."""
    p = option["patch"]
    if "relative" not in p:
        return p
    add, rate = option.get("value") or 0.0, option.get("acq_rate") or 0.0
    if p["relative"]:
        return _acq_patch(kw, add, rate, True)
    return _acq_patch(kw, (used or {}).get("value") or 0.0, 0.0, False)


def _apply_driver_sources(f, cap, gr, cyc, kw, m_now, m_adj, g_basis, labels):
    """Put the user's driver picks on `kw` (in place) and describe every driver for the
    card: (drivers, growth basis, labels). A pick that is locked or not available on
    this filing is left out with a flag, and the default stands."""
    opts = _driver_options(f, cap, gr, cyc, kw, m_now, m_adj, g_basis)
    ovs = getattr(f, "overrides", None) or {}
    newest = getattr(f, "last_annual_end", None)
    drivers, labels = {}, dict(labels)
    for d, (dflt, options, lock) in opts.items():
        e = ovs.get("driver_" + d) or {}
        pick, used = e.get("value"), dflt
        if pick and pick != dflt:
            hit = next((o for o in options if o["key"] == pick), None)
            if lock or hit is None:
                _add_flag(f, (f"value driver {d}: your pick '{pick}' is not available here "
                              f"({lock or 'no such source on this filing'}) - the default is used"))
            else:
                kw.update(_resolve_patch(kw, hit))
                used = pick
                _add_flag(f, (f"value driver {d}: {hit['label']} (your pick, set "
                              f"{e.get('set_on') or '?'}) instead of {DRIVER_LABEL[d][dflt]}"))
                if d == "growth":
                    g_basis = "consensus" if pick == "consensus" else "historical"
                    labels["growth"] = (hit.get("note") or "consensus revenue growth") + " (your pick)"
                elif d in labels:
                    labels[d] = f"{hit['label']} (your pick)"
        stale = bool(pick and e.get("set_on") and newest and str(newest)[:10] > str(e["set_on"])[:10])
        if stale:
            _add_flag(f, (f"value driver {d}: picked on {e['set_on']}, before the newest annual "
                          f"report ({str(newest)[:10]}) - worth a second look"))
        drivers[d] = {"default": dflt, "used": used, "lock": lock,
                      "set_on": e.get("set_on") if pick else None,
                      "reason": e.get("reason") if pick else None, "stale": stale,
                      "options": options}
    return drivers, g_basis, labels



def _dcf_inputs(f, cap, gr, ctype, rf):
    """Everything the FCFF DCF runs on, built once so the reverse DCF can solve the
    SAME model: (fcff_dcf.value kwargs, sources dict, growth basis), or None. A
    cyclical's margin reverts to its own multi-year median; any other firm keeps its
    own (_dcf_target_margin), or its 5-year median when today sits below it."""
    if not f.revenue or f.operating_income is None:
        return None
    addback = _lease_ebit_addback(f, cap, rf)
    m_adj = addback / f.revenue
    plan = _margin_plan(f, ctype, m_adj, moat=cap.moat)
    if plan is None:
        return None
    m_now, target, t_label, years, weight, cyc = plan
    raw_now = f.operating_income / f.revenue + m_adj
    if cyc is not None:
        if raw_now > m_now + 1e-12:
            _add_flag(f, (f"cyclical at a peak: today's {raw_now*100:.1f}% is valued from "
                          f"{m_now*100:.1f}% ({CYCLE_PEAK_MARGIN_X}x normal), the highest "
                          f"margin the cycle is credited with"))
        _add_flag(f, (f"cyclical: operating margin {m_now*100:.1f}% reverts to its "
                      f"normalized {target*100:.1f}% over {years}y"))
    elif abs(target - m_now) >= 0.005:
        _add_flag(f, (f"margin target: today's {m_now*100:.1f}% moves to {target*100:.1f}% "
                      f"over 5y ({t_label})"))
    moat, moat_note = cap.moat, cap.moat_note
    high_years, total_years = MOAT_PERIODS[moat or "narrow"]
    g_path, g_src, g_basis = _dcf_revenue_growth(f, gr, cyc, weight if cyc is not None else 0.0,
                                                 total_years)
    s2c, s2c_src = _dcf_sales_to_capital(f, cap)
    kw = dict(revenue=f.revenue, margin_now=m_now, margin_target=target, g_high=g_path[0],
              growth_path=g_path, g_stable=gr.g_stable, sales_to_capital=s2c,
              tax_now=cap.tax, tax_marginal=_MARGINAL_TAX, wacc=cap.wacc,
              wacc_stable=max(cap.wacc_term, gr.g_stable + 0.01), roic_stable=gr.roic_term,
              cash=f.cash, debt=cap.debt_eff, senior_claims=claims_before_common(f),
              nonoperating_assets=_nonop(f),
              shares=_quote_shares(f, cap), margin_years=years, fade_start_cap=GROWTH_CAP,
              release_capital=cyc is None,
              # E93: a cyclical's consensus years run at its start margin, then it
              # reverts; scaled by the same peak weight as the consensus blend (E115),
              # so the hold is worth nothing at the normal and its full years at the
              # line (it was all-or-nothing just above the normal: +$14 on MUC at 1.2x)
              margin_hold=(weight * min(len(consensus_growth_path(f)), CYCLE_CONSENSUS_YEARS)
                           if (cyc is not None and g_basis == "consensus") else 0),
              high_years=high_years, total_years=total_years)
    drivers, g_basis, labels = _apply_driver_sources(
        f, cap, gr, cyc, kw, m_now, m_adj, g_basis,
        {"growth": g_src, "margin": t_label, "s2c": s2c_src})
    g_src, t_label, s2c_src = labels["growth"], labels["margin"], labels["s2c"]
    normal_floor = False
    if cyc is not None and weight > 0 and g_basis == "consensus":
        # E124: a cyclical above its normal is never worth less than at its normal
        # margin with the analysts' full path (weight 0), or the year-1-only rule makes
        # a higher margin lower the value (MUC 1.0x -> 1.4x normal: $611.12 -> $598.50).
        # One kw for every reader (anchor, Bear/Base/Bull, reverse DCF).
        full = consensus_fade(f, consensus_growth_path(f), gr.g_stable, total_years)[0]
        kw0 = dict(kw, margin_now=target, g_high=full[0], growth_path=full, margin_hold=0)
        v_blend, v_norm = fcff_dcf.value(**kw), fcff_dcf.value(**kw0)
        if (v_norm or {}).get("per_share") and (v_norm["per_share"] > ((v_blend or {}).get("per_share") or 0)):
            kw, normal_floor = kw0, True
            g_src += "; valued at its normal margin with the full consensus path (worth more than the peak path)"
            _add_flag(f, (f"cyclical above its normal: the peak path (consensus year 1, margin "
                          f"held at {m_now*100:.1f}%) is worth less than the firm at its normal "
                          f"{target*100:.1f}% with the full consensus, so the latter is the value"))
    sources = {"growth": g_src, "sales_to_capital": s2c_src, "margin_target": t_label,
               "lease_interest_added": round(addback, 0) if addback else None,
               "moat": moat, "moat_period": moat_note or "ไม่พอวัด moat (<4 ปีงบ) → 5 + 5 ปี",
               "total_years": kw["total_years"], "drivers": drivers}
    if cyc is not None:
        sources["cycle"] = {
            "basis": cyc.basis, "reason": cyc.reason,
            "normal_margin_pct": round(cyc.normal_margin * 100, 2), "years": cyc.margin_years,
            "short_window": cyc.short_window,
            "revenue_now": round(f.revenue, 0),
            "at_peak": cyc.at_peak, "peak_weight": round(weight, 3),
            "peak_line_pct": round(peak_line(cyc) * 100, 2),
            "start_margin_pct": round(kw["margin_now"] * 100, 2),
            "growth_pct": _pct(g_path[-1], 2), "growth_source": g_src,
            "consensus_years": (min(len(consensus_growth_path(f)), CYCLE_CONSENSUS_YEARS)
                                if kw["margin_hold"] > 0 else 0),
            "margin_hold_years": round(kw["margin_hold"], 2),
            "normal_floor": normal_floor,
            "consensus_revenue_years": (len(consensus_growth_path(f)) if normal_floor else
                                        min(len(consensus_growth_path(f)), CYCLE_CONSENSUS_REVENUE_YEARS)
                                        if (g_basis == "consensus" and weight > 0) else 0),
            "bear_margin_pct": round(cyc.low_margin * 100, 2),
            "bull_margin_pct": round(cyc.high_margin * 100, 2),
            "mc_margin_pct": [round(cyc.trough_margin * 100, 2), round(cyc.high_margin * 100, 2)]}
    return kw, sources, g_basis


def _fcff_dcf(f, cap, gr, pi, ctype, rf):
    """Damodaran's FCFF DCF for an operating company, on lease-adjusted EBIT.
    Returns the fcff_dcf result with its sources, or None."""
    built = _dcf_inputs(f, cap, gr, ctype, rf)
    if not built:
        return None
    kw, sources, g_basis = built
    out = fcff_dcf.value(**kw)
    if not out:
        return None
    out["growth_basis"] = g_basis
    out["sources"] = sources
    for d in (sources.get("drivers") or {}).values():
        used = next((o for o in d["options"] if o["key"] == d["used"]), None)
        for o in d["options"]:
            if o["key"] == d["used"]:
                o["fv"] = out.get("per_share")
            else:
                alt = fcff_dcf.value(**dict(kw, **_resolve_patch(kw, o, used)))
                o["fv"] = (alt or {}).get("per_share")
        for o in d["options"]:
            o.pop("patch", None)
    if g_basis != "consensus":
        _add_flag(f, (f"{NO_CONSENSUS_BADGE}: the FCFF DCF's growth is {sources['growth']} - "
                      f"no analyst revenue path (Yahoo / FMP) behind the fair value"))
    if (kw["high_years"], kw["total_years"]) != MOAT_PERIODS["narrow"]:
        base = fcff_dcf.value(**dict(kw, high_years=MOAT_PERIODS["narrow"][0],
                                     total_years=MOAT_PERIODS["narrow"][1]))
        # per_share is None when equity <= 0 (VTRS): no value, not a crash (E112)
        sources["value_at_5_5"] = (base or {}).get("per_share")
    if (out.get("terminal_share_pct") or 0) > DCF_TERMINAL_HEAVY:
        _add_flag(f, (f"FCFF DCF: {out['terminal_share_pct']}% of value is terminal - "
                      f"the fair value rests on the stable-phase assumptions"))
    return out


def reverse_dcf_ginzu(kw, enterprise_value, actual_growth=None, roic_term=None):
    """Reverse DCF on the FORWARD model itself (Damodaran: the same valuation solved for
    one input). The revenue growth x held for years 1-5, then the model's own fade, at
    its margin target, sales-to-capital, WACC path and terminal ROIC, such that the
    operating assets equal the enterprise value. The older reverse_dcf priced growth at
    a ROIC fading to the terminal one (often = the stable WACC), so 9 of 21 holdings
    read "no growth justifies this price" while the forward DCF of the same names rose
    with growth (AXON $66 -> $176 from zero to consensus growth)."""
    ev = enterprise_value
    if not ev or ev <= 0:
        return {"triggered": False}

    def implied(dm):
        def pv(x):
            out = fcff_dcf.value(**dict(kw, growth_path=[x] * 5, g_high=x,
                                        margin_target=kw["margin_target"] + dm,
                                        fade_start_cap=None))
            return out["firm_value"] if out else None
        if kw["margin_target"] + dm <= 0:
            return None, "no margin"
        return _implied_cagr(pv, ev)

    base, why = implied(0.0)
    a1 = actual_growth
    accel = (base / a1) if (base and a1 and a1 > 0) else None
    roic_t = roic_term or kw.get("roic_stable")
    sens = {}
    for k, dm in (("bear", -0.05), ("base", 0.0), ("bull", 0.05)):
        x, _ = implied(dm)
        sens[k] = round(x * 100, 1) if x else None
    return {"triggered": True, "model": "ginzu", "enterprise_value": round(ev, 0),
            "implied_cagr_pct": round(base * 100, 1) if base else None,
            "actual_1y_pct": round(a1 * 100, 1) if a1 is not None else None,
            "acceleration": round(accel, 2) if accel else None,
            "verdict": _rdcf_verdict(base, why, a1, accel),
            "out_of_band": base is None,
            "funding_ratio": None if (base is None or not roic_t) else round(base / roic_t, 2),
            "roic_terminal_pct": round(roic_t * 100, 1) if roic_t else None,
            "sensitivity": sens}


def reverse_dcf_young(ydcf, price, actual_growth=None):
    """Reverse DCF on the young-company model itself, for a row the young DCF anchors.

    The card's value is the young DCF's failure-adjusted, floored per-share value, so the
    growth the price implies must come from the same model: the starting revenue growth
    x (fading to the stable rate as the model fades it) at its own margin path,
    sales-to-capital, WACC path, survival and distress floor, such that the value per
    share equals the price. The FCFF reverse DCF charged growth at a ROIC fading to the
    terminal one, so HIMS read "no growth rate justifies this price" beside a young DCF
    worth 34% more than the price (live check 2026-12-20). Reported as the 10-year
    revenue CAGR of the solved path, the unit the card shows."""
    d = (ydcf or {}).get("model")
    if not d or not price or price <= 0:
        return {"triggered": False}
    n = int(d.get("horizon", 10))

    def implied(dm):
        tgt = d["target_margin"] + dm

        def pv(x):
            gc = young_dcf.going_concern(dict(d, g_high=x, target_margin=tgt))
            if gc is None:
                return None
            return young_dcf.floored_value(gc["going_concern_per_share"], d["p_survival"],
                                           d["distress_value_per_share"])[0]
        if tgt <= 0:
            return None, "no margin"
        x, why = _implied_cagr(pv, price)
        if x is None:
            return None, why
        gc = young_dcf.going_concern(dict(d, g_high=x, target_margin=tgt))
        cagr = (gc["rows"][-1]["revenue"] / d["current_revenue"]) ** (1 / n) - 1
        return cagr, None

    base, why = implied(0.0)
    a1 = actual_growth
    accel = (base / a1) if (base and a1 and a1 > 0) else None
    sens = {}
    for k, dm in (("bear", -0.05), ("base", 0.0), ("bull", 0.05)):
        x, _ = implied(dm)
        sens[k] = round(x * 100, 1) if x is not None else None
    return {"triggered": True, "model": "young",
            "implied_cagr_pct": round(base * 100, 1) if base is not None else None,
            "actual_1y_pct": round(a1 * 100, 1) if a1 is not None else None,
            "acceleration": round(accel, 2) if accel else None,
            "verdict": _rdcf_verdict(base, why, a1, accel),
            "out_of_band": base is None, "funding_ratio": None,
            "roic_terminal_pct": round(d["roic_stable"] * 100, 1) if d.get("roic_stable") else None,
            "sensitivity": sens}


# flags _priced_in wrote about the FCFF reverse DCF; dropped when the young model replaces it
_OLD_RDCF_FLAGS = ("reverse DCF:", "RevDCF margin ramps")


def _young_priced_in(f, pi, anc, gr):
    """Swap the price-in to the young model's own reverse DCF when the young DCF anchors."""
    if not (anc.method.startswith("Young-Company") and (anc.ydcf or {}).get("model")):
        return pi
    rd = reverse_dcf_young(anc.ydcf, f.price, actual_growth=gr.rev_growth_yoy)
    if not rd.get("triggered"):
        return pi
    f.flags[:] = [x for x in f.flags
                  if not (str(x).startswith(_OLD_RDCF_FLAGS) or "RevDCF verdict approximate" in str(x)
                          or "far beyond self-funding" in str(x))]
    if rd.get("out_of_band"):
        _add_flag(f, "reverse DCF: " + (rd.get("verdict") or "no implied growth"))
    return pi._replace(rdcf=rd)


def _excess_return(f, cap, gr):
    """Excess-return value of a bank or insurer (domain/engine/financial.py), on the common
    shareholder's book: preferred stock inside stockholders' equity is taken out. ROE stays
    net income over total equity (no preferred dividend is read), which values it low by
    what the preferred's money earns above its dividend."""
    beside = getattr(f, "capital_beside_equity", None)
    beside = getattr(f, "minority_interest", None) or 0.0 if beside is None else beside
    preferred_inside = max(0.0, claims_before_common(f) - beside)
    book = f.equity - preferred_inside if f.equity is not None else None
    out = financial_mod.value(book_equity=book, roe=cap.roic_used, ke=cap.ke,
                              g_high=gr.growth, g_stable=gr.g_stable,
                              shares=_quote_shares(f, cap))
    if out:
        _add_flag(f, (f"excess-return model: ROE {out['roe']*100:.1f}% fades to "
                      f"{out['roe_stable']*100:.1f}% vs Ke {out['ke']*100:.1f}% on book "
                      f"equity ${out['book_equity']/1e9:,.1f}B"))
    return out


def _anchor(f, cap, fcff, gr, dil_rate, pv, pi, rf, ctype=CompanyType.STANDARD):
    """Choose the fair-value method the Price pillar tests, with its fallbacks:
    FINANCIAL -> excess-return model; STANDARD / CYCLICAL -> FCFF DCF; YOUNG, or when
    the primary model cannot run -> the earnings paths (FVP / Fundamental PEG), and
    pre-profit -> the young-company model."""
    eps_pos = gr.eps0 is not None and gr.eps0 > 0
    fcf_pos = fcff is not None and fcff > 0
    fv_peg, fv_fvp = pv.fv_peg, pv.fv_fvp
    # an FVP below 10% of price is a broken input: discard the method, not the row
    if fv_fvp and f.price and fv_fvp < 0.1 * f.price:
        _add_flag(f, "FVP discarded (below 10% of price - unreliable inputs)")
        fv_fvp = None
    # Route to the young-company model (domain/engine/young_dcf.py) on EARNINGS,
    # not free cash flow: a profitable firm out-investing its NOPAT this year is an
    # ordinary DCF case with a loud flag, not a young company.
    if not fcf_pos and eps_pos and ctype is not CompanyType.FINANCIAL:
        _add_flag(f, "FCFF negative on heavy reinvestment but earnings are positive - "
                     "valued on the normal earnings paths, not the young-company model")
    ydcf = dcf = exret = None
    method = value = None
    try:
        if ctype is CompanyType.FINANCIAL:
            exret = _excess_return(f, cap, gr)
            if exret and exret.get("per_share"):
                method, value = "Excess Return Model", exret["per_share"]
        elif ctype in (CompanyType.STANDARD, CompanyType.CYCLICAL):
            dcf = _fcff_dcf(f, cap, gr, pi, ctype, rf)
            if dcf and dcf.get("per_share"):
                method, value = "FCFF DCF", dcf["per_share"]
    except Exception as e:          # a primary model must never kill a row
        _add_flag(f, f"{ctype.value} model unavailable ({type(e).__name__}) - earnings paths used")
    # A primary value far below the price stays the anchor. Charge-laden EBIT, the
    # case the old "below 10% of price -> discard" guard caught, is now normalized
    # upstream (domain/one_time.py); swapping models on a low answer let TSLA's $30
    # DCF be replaced by an $18 PEG. The value and the gap are reported, and the row is
    # NOT RATED under STORY_VALUE_SHARE (not_rated_reasons).
    if value is None and ctype is not CompanyType.YOUNG:
        primary = (exret if ctype is CompanyType.FINANCIAL else dcf)
        model = "excess-return model" if ctype is CompanyType.FINANCIAL else "FCFF DCF"
        why = ("equity value <= 0 (reinvestment for the assumed growth exceeds what the "
               "margin earns)" if primary else "inputs missing")
        _add_flag(f, f"{model}: {why} - anchored on the earnings paths")
    if value is None:
        if ctype is CompanyType.FINANCIAL and not eps_pos:
            # a loss-making bank has no FCFF and no young-company story to tell
            method = "No point valuation (loss-making financial)"
        elif not eps_pos or ctype is CompanyType.YOUNG:
            method, value, ydcf = _young_company_anchor(
                f, cap, fcff, gr, dil_rate, pi,
                own_target=_fallback_target(f) if dcf is not None else None)
        else:
            # D25 (audit 2026-12-12): PEG / FVP are earnings multiples, not intrinsic
            # value; a firm the DCF cannot value gets no point value (NOT RATED) and the
            # card shows the growth its price implies (reverse DCF). Both stay as cross-checks.
            method = ("No point valuation (financial)" if ctype is CompanyType.FINANCIAL
                      else "Terminal-Anchored Reverse DCF")
    if value is None and method not in ("Terminal-Anchored Reverse DCF",
                                        "No point valuation (loss-making financial)",
                                        "No point valuation (financial)"):
        method = ("No point valuation (financial)" if ctype is CompanyType.FINANCIAL
                  else "Terminal-Anchored Reverse DCF")

    # Per-share unit gate, placed after every valuation method has run so no
    # method can bypass it. When filings and quote disagree on units we cannot
    # tell which is wrong, so every per-share value is suppressed.
    if not getattr(f, "per_share_unit_ok", True):
        fv_peg = fv_fvp = None
        ydcf = dcf = exret = None
        method, value = "No per-share valuation (unit mismatch)", None
    return _Anchor(method=method, value=value, fv_peg=fv_peg, fv_fvp=fv_fvp, ydcf=ydcf,
                   dcf=dcf, exret=exret)


def _fallback_target(f):
    """(margin, label) for an operating firm whose FCFF DCF had no equity value (E123):
    max(its own normal margin, its industry's), never the generic 25% a pre-profit firm
    with no history of its own gets (VTRS: own 2.3%, valued at 25%). None without a
    positive own normal margin."""
    cyc = cycle_of(f)
    own = cyc.normal_margin if cyc is not None else _normal_margin(f)
    if own is None or own <= 0:
        return None
    ind = getattr(f, "industry_margin", None) or 0.0
    if ind > own:
        return ind, f"industry margin {ind*100:.1f}% (above the firm's own normal {own*100:.1f}%)"
    return own, f"own normal margin {own*100:.1f}% (the FCFF DCF had no equity value)"


def _young_margin_year(f):
    """The young DCF's margin-target year from the facts (review C17), else 10. A value
    the model cannot use (not a whole number of years 1-10) falls back to 10 with a note;
    young_dcf clamps the range again."""
    y = getattr(f, "young_margin_year", None)
    if y is None:
        return young_dcf.MARGIN_YEAR_DEFAULT
    # math.isfinite first: int(nan) / int(inf) raised and removed the young DCF (review N11)
    if (isinstance(y, bool) or not isinstance(y, (int, float)) or not math.isfinite(y)
            or y != int(y) or not 1 <= y <= 10):
        _add_flag(f, (f"young DCF: margin-target year {y!r} is not a year 1-10 - "
                      f"year {young_dcf.MARGIN_YEAR_DEFAULT} used"))
        return young_dcf.MARGIN_YEAR_DEFAULT
    return int(y)


def _young_margin_year_src(f, year):
    """Where the margin-target year in use came from, for the card (review C17):
    {"kind": "override", "set_on", "reason"} when it is the user's override,
    {"kind": "facts"} when the facts carried it otherwise, {"kind": "default"} for 10
    (with "refused" when a value was there but could not be used)."""
    ov = (getattr(f, "overrides", None) or {}).get("young_margin_year")
    raw = getattr(f, "young_margin_year", None)
    if raw is not None and year == raw and not isinstance(raw, bool):
        if isinstance(ov, dict) and ov.get("value") == year:
            return {"kind": "override", "set_on": ov.get("set_on"), "reason": ov.get("reason") or ""}
        return {"kind": "facts"}
    return {"kind": "default", **({"refused": repr(raw)} if raw is not None else {})}


def _young_company_anchor(f, cap, fcff, gr, dil_rate, pi, own_target=None):
    """Pre-profit: the young-company DCF anchors only when its band qualifies;
    otherwise the reverse DCF stands alone. Returns (method, value, ydcf).
    `own_target` (E123, _fallback_target): an operating firm whose FCFF DCF had no
    equity is valued on its own normal margin, and when even that leaves no equity
    above net debt, at the distress floor (NOT RATED by not_rated_reasons)."""
    ydcf = None
    # E136: the young model reads terminal_margin() (pi.young), whatever the reverse DCF ran on
    tmargin, tm_label, tm_anch = pi.young
    if own_target is not None:
        (tmargin, tm_label), tm_anch = own_target, True
    elif "CAPPED" in tm_label or "FLOORED" in tm_label:
        _add_flag(f, tm_label)
    # E114: a cyclical reaches this model only when its own-cycle DCF has no equity
    # value and its EPS is not positive (APPS). The young model keeps its failure risk
    # and distress floor, but its margins are held to the peak line like the cyclical
    # DCF's start (E105): uncapped, its value rose with the peak (APPS x1.0 -> x1.5:
    # $1.03 -> $4.84)
    cyc = cycle_of(f)
    try:
        ydcf = young_dcf.evaluate(
            f, g_stable=gr.g_stable, senior_claims=claims_before_common(f), nonoperating_assets=_nonop(f),
            wacc=cap.wacc,
            roic_term=gr.roic_term, invested_capital=cap.ic,
            debt_eff=cap.debt_eff, tax=cap.tax, target_margin=tmargin,
            target_margin_label=tm_label, annual_dilution=dil_rate, fcff=fcff,
            growth_fallback=f.growth_lt, target_margin_anchored=tm_anch,
            wacc_stable=max(cap.wacc_term, gr.g_stable + 0.01), tax_terminal=_MARGINAL_TAX,
            industry_s2c=getattr(f, "industry_sales_to_capital", None),
            growth_rows=ntm_rebase(f, f.rev_growth_path or []),
            margin_cap=peak_line(cyc) if cyc is not None else None,
            margin_year=_young_margin_year(f))
        ydcf["inputs"]["margin_year_src"] = _young_margin_year_src(f, ydcf["inputs"]["margin_year"])
    except Exception as e:          # a young-company model must never kill a row
        _add_flag(f, f"young-company DCF unavailable ({type(e).__name__})")
    if (ydcf and own_target is not None and ydcf.get("model")
            and young_dcf.going_concern(ydcf["model"])["equity_value"] <= 0):
        ydcf["floored"] = True
        _add_flag(f, (f"no equity value on its own normal margin {tmargin*100:.1f}% either: "
                      f"shown at the distress floor ${ydcf['distress_per_share']}, not a "
                      f"going-concern value"))
        return "Young-Company DCF (failure-adjusted)", ydcf["distress_per_share"], ydcf
    if ydcf and ydcf.get("promote"):
        mc = ydcf["monte_carlo"]
        value = mc["p50"]
        _add_flag(f, (
            f"pre-profit valued forward (S20): p50 ${value} "
            f"[p10 ${mc['p10']} - p90 ${mc['p90']}], "
            f"survival {ydcf['p_survival']*100:.0f}%, distress ${ydcf['distress_per_share']}"))
        if f.beta and f.beta_unlevered_industry and _early_stage(f, cap.mcap):
            _add_flag(f, f"early stage on the industry beta: {YOUNG_BETA_NOTE}")
        if ydcf.get("uncertain"):
            _add_flag(f, (f"young-company DCF is the anchor but uncertain - "
                          f"{ydcf.get('blocked_reason')}; Price capped at neutral "
                          f"{NEUTRAL_SCORE}"))
        return "Young-Company DCF (failure-adjusted)", value, ydcf
    if ydcf:
        _add_flag(f, "young-company DCF is informational only: "
                     + (ydcf.get("blocked_reason") or "did not qualify"))
    return "Terminal-Anchored Reverse DCF", None, ydcf


def _fv_range(f, anc):
    """[low, high] of the point methods, or a young company's simulated band.
    Returns (low, high, disagreement ratio or None)."""
    def kept(d):
        return None if (d or {}).get("discarded") else (d or {}).get("per_share")
    methods = {"FCFF DCF": kept(anc.dcf), "Excess Return Model": kept(anc.exret),
               "Fundamental PEG": anc.fv_peg, "Future Value Projection": anc.fv_fvp}
    avail = {k: v for k, v in methods.items() if v and v > 0}
    range_low = min(avail.values()) if avail else None
    range_high = max(avail.values()) if avail else None
    # [low, high] is two point methods, not a confidence interval. When they are
    # far apart the gap is labelled as a method conflict, not narrowed.
    fv_disagreement = None
    if range_low and range_high and range_low > 0:
        ratio = range_high / range_low
        if ratio >= FV_DISAGREE_RATIO:
            fv_disagreement = round(ratio, 2)
            lo_m = min(avail, key=avail.get)
            hi_m = max(avail, key=avail.get)
            _add_flag(f, (f"fair-value methods disagree {ratio:.1f}x ({hi_m} ${range_high:.0f} "
                          f"vs {lo_m} ${range_low:.0f}) - the band is a method conflict, "
                          f"not a confidence interval; the anchor is {anc.method}"))
    if anc.method.startswith("Young-Company") and (anc.ydcf or {}).get("monte_carlo"):
        range_low = anc.ydcf["monte_carlo"]["p10"]
        range_high = anc.ydcf["monte_carlo"]["p90"]
    return range_low, range_high, fv_disagreement


class _ExecutionInputs(NamedTuple):
    eq_verdict: Optional[str]
    inc_roic: Optional[float]
    inc_src: Optional[str]
    inc_declined: bool              # the multi-year measure refused; no 1-year proxy
    margin_trend: Optional[str]
    roic_delta: Optional[float]     # like-for-like FY0 - FY1 ROIC


def _execution_inputs(f, cap, acq, gr, notes, ctype=CompanyType.STANDARD):
    """Earnings quality, incremental ROIC, margin trend and the ROIC trend. A financial
    firm's accruals, invested capital and operating margin are not comparable to an
    operating company's, so those signals are skipped rather than mis-scored."""
    if ctype is CompanyType.FINANCIAL:
        notes.append("E_exec EQ/incremental-ROIC adj=skipped(financial firm)")
        return _ExecutionInputs(eq_verdict=None, inc_roic=None, inc_src=None,
                                inc_declined=True, margin_trend=None, roic_delta=None)
    eq_verdict = _earnings_signals(f, gr.rev_growth_yoy)
    inc_roic, inc_src, inc_declined = _incremental_roic(f, cap.roic_map, acq, cap.tax, notes)
    return _ExecutionInputs(eq_verdict=eq_verdict, inc_roic=inc_roic, inc_src=inc_src,
                            inc_declined=inc_declined, margin_trend=_margin_trend(f),
                            roic_delta=_roic_delta(f, cap))


def _quarter_growth(f):
    """The newest quarter's revenue growth on the same quarter a year before, or None."""
    q = {d: v for d, v in (getattr(f, "revenue_quarters", None) or {}).items() if v}
    before = trend_mod.year_before(max(q), q) if q else None
    return q[max(q)] / q[before] - 1 if before and q[before] > 0 else None


def _earnings_signals(f, rev_growth_yoy):
    """Earnings-quality verdict and the billings signal; flags both. Tested on core
    net income: a one-off gain is not an accrual problem of the operating business.

    Receivables and deferred revenue are the newest balance against the one a year before,
    so they are held against the newest quarter's growth over the same year. The last fiscal
    year's growth stands in only for a filer with no quarters: ORCL's receivables at
    November read against its May year, +45% vs +17%, while the quarter itself grew 38%."""
    ann = f.revenue_annuals or []
    rev_1y = ann[1] if len(ann) > 1 else None
    growth = _quarter_growth(f)
    growth = rev_growth_yoy if growth is None else growth
    core_ni, _ = core_net_income(f)
    eq_verdict, eq_flags, _ = earnings_quality(
        core_ni, f.cfo, f.total_assets, f.sbc, f.revenue,
        receivables=f.receivables, receivables_prior=getattr(f, "receivables_prior", None),
        revenue_prior=rev_1y, revenue_growth=growth)
    for fl in eq_flags:
        _add_flag(f, "EQ: " + fl)
    if f.deferred_revenue and f.deferred_revenue_prior and growth is not None:
        dr_g = f.deferred_revenue / f.deferred_revenue_prior - 1
        sig = "positive" if dr_g > growth else "lagging"
        _add_flag(f, f"billings {sig} (deferred rev {dr_g*100:+.0f}% vs rev {growth*100:+.0f}%)")
    return eq_verdict


def _incremental_roic(f, roic_map, acq, tax, notes):
    """Incremental ROIC: dNOPAT / dIC over up to 5 contiguous years starting at the
    first profitable one (trend.incremental_window, E71), whose
    denominator is large and stable. The 1-year capex + M&A - D&A fallback has a
    near-zero denominator whenever capex ~ D&A, hence the [-2, 2] clamp. Both are
    raw (no R&D or lease capitalization). Returns (roic, source, declined)."""
    inc_roic, inc_src, declined = None, None, False
    if roic_map:
        win = trend_mod.incremental_window(roic_map, years=5)
        pct, why = (trend_mod.incremental_roic_pct(roic_map, win) if win
                    else (None, "มีปีที่ NOPAT เป็นบวกไม่ถึง %d ปีติดกัน (INC_MIN_YEARS)" % trend_mod.INC_MIN_YEARS))
        if pct is not None:
            inc_roic = _clamp(pct / 100.0, -2.0, 2.0)
            inc_src = f"ΔNOPAT/ΔIC {len(win)}y"
        else:
            # The multi-year measure refused (normally: no new capital to measure).
            # The noisy 1-year proxy must not answer that question either.
            declined = True
            notes.append(f"E_exec incremental-ROIC adj=skipped({why})")
    oia = _returns_oi_annuals(f) if (inc_roic is None and not declined) else []
    if (inc_roic is None and not declined
            and len(oia) > 1 and oia[1] and f.capex is not None and f.dep_amort is not None):
        d_nopat = (oia[0] - oia[1]) * (1 - tax)
        reinvest_1y = (f.capex + acq - f.dep_amort)
        if reinvest_1y and reinvest_1y > 0:
            inc_roic = _clamp(d_nopat / reinvest_1y, -2.0, 2.0)
            inc_src = "1y capex+M&A−D&A (ประมาณ)"
    return inc_roic, inc_src, declined


def _margin_trend(f):
    """Operating margin FY0 vs FY1: "up", "down", "flat" or None. Not TTM vs FY-2
    (spans two years), nor TTM vs FY0 (identical until the TTM passes the FY end)."""
    oia = f.operating_income_annuals or []
    ann = f.revenue_annuals or []
    rev_1y = ann[1] if len(ann) > 1 else None
    if len(oia) > 1 and oia[1] and rev_1y and ann and ann[0] and oia[0] is not None:
        m_now, m_prior = oia[0] / ann[0], oia[1] / rev_1y
        if m_prior:
            return "up" if m_now > m_prior * 1.02 else "down" if m_now < m_prior * 0.98 else "flat"
    return None


def _roic_delta(f, cap):
    """Like-for-like FY0 - FY1 ROIC change, or None (a cyclical's years at the peak
    line, E106)."""
    oia = _returns_oi_annuals(f)
    if not (f.equity_prior is not None and f.cash_prior is not None and len(oia) > 1 and oia[1]):
        return None
    # Leases on both sides of the trend. With no filed prior-year lease, reuse
    # today's (flagged): zero is the one answer known to be wrong.
    lease_prior = getattr(f, "operating_leases_prior", None)
    if lease_prior is None and cap.lease:
        lease_prior = cap.lease
        _add_flag(f, "prior-year lease liability not filed - current lease reused "
                     "for the like-for-like ROIC trend")
    ic_prior = ((f.total_debt_prior or 0) + (lease_prior or 0) + f.equity_prior
                + (getattr(f, "capital_beside_equity_prior", None) or 0) - f.cash_prior)
    if not (ic_prior and ic_prior > 0):
        return None
    # filed capital beside filed annual EBIT: neither side carries the TTM add-back
    roic_fy0 = _roic_fy(op_income=oia[0], invested=cap.ic - f.one_time_addback,
                        rnd_series=f.rnd_annuals,
                        tax=cap.tax, rd_basis=cap.rd)
    roic_fy1 = _roic_fy(op_income=oia[1], invested=ic_prior, rnd_series=(f.rnd_annuals or [])[1:],
                        tax=cap.tax, rd_basis=cap.rd)
    if roic_fy0 is not None and roic_fy1 is not None:
        return roic_fy0 - roic_fy1
    if cap.rd:
        _add_flag(f, "ROIC trend skipped: the headline ROIC is R&D-capitalized but "
                     "the prior year cannot be measured the same way (short R&D "
                     "history) - a raw-vs-adjusted delta reads as a collapse that "
                     "never happened")
    return None


def _roic_fy(op_income, invested, rnd_series, tax, rd_basis):
    """ROIC for ONE fiscal year on the headline's basis: R&D-capitalized only when
    the headline is (`rd_basis`). None when the basis cannot be matched, because a
    raw-vs-adjusted delta reads as a fake collapse."""
    if op_income is None or not invested or invested <= 0:
        return None
    if not rd_basis:                                # headline is raw -> stay raw
        return op_income * (1 - tax) / invested
    out = rd_capitalize(rnd_series, op_income, invested, tax)
    return out[2] if out else None


def _acquisitions_for_growth_year(f):
    """(M&A cash, revenue) for the fiscal year the Demand base growth is measured on.
    The TTM payment can miss the deal entirely: CELH's TTM read $0.08B while FY2025,
    the year its revenue grew 86%, spent $1.28B on Alani Nu. The larger of the two is
    charged against that year's revenue."""
    rev = sorted(f.revenue_annuals_dated or [], reverse=True)
    fy0 = rev[0][0] if rev else None
    fy_acq = dict(f.acquisitions_annuals_dated or []).get(fy0) if fy0 else None
    if fy_acq is None:
        return f.acquisitions_net, f.revenue
    ttm = f.acquisitions_net if f.acquisitions_net is not None else 0.0
    return max(fy_acq, ttm), rev[0][1]


def _no_consensus(f, anchor_value):
    """The row is valued without an analyst revenue path: the P rule (E155/E163) and the
    rating cap (E162) read this one test."""
    return bool(anchor_value) and not consensus_growth_path(f)


def _pillars(f, cap, gr, pv, anchor_value, ex, notes, ctype=CompanyType.STANDARD,
             young_uncertain=False, uncertainty=None):
    """The four DEEP pillar scores, each from its rubric in _r_*."""
    acq_int, acq_label = acquisition_intensity(*_acquisitions_for_growth_year(f))
    # the fade is read on the covered years only, on the fiscal-year clock Demand
    # scores realised growth on (the DCF's TTM re-cut would hide a fade TTM already holds)
    cpath = consensus_growth_path(f, rebase=False)
    fade, fade_why = (fade_ratio(cpath[0], cpath[-1]) if len(cpath) > 1
                      else (None, "consensus covers fewer than two years"))
    cons_adj, cons_note = growth_consistency(gr.rev_growth_yoy, gr.actual_3y)
    D = _r_demand(gr.rev_growth_yoy, getattr(f, "peer_median_growth", None), acq_int, fade,
                  notes, acq_label=acq_label, fade_why=fade_why,
                  consistency_adj=cons_adj, consistency_note=cons_note)
    try:
        t5 = trend_mod.build(f)
    except Exception:                       # a display feature must never kill a row
        t5 = {}
    trend_rows = (t5 or {}).get("rows")
    # a bank's "free cash flow" swings with its loan book, not its execution
    fcf_adj, fcf_note = ((0.0, None) if ctype is CompanyType.FINANCIAL
                         else fcf_durability(trend_rows))
    beat_adj, beat_note = beat_consistency(
        f.earnings_surprises or getattr(f, "eps_surprises_backfill", None))
    E_exec = _r_execution(ex.eq_verdict, ex.margin_trend, ex.inc_roic, cap.wacc, notes,
                          fcf_adj=fcf_adj, fcf_note=fcf_note, inc_src=ex.inc_src,
                          skip_inc_note=ex.inc_declined,
                          beat_adj=0.0, beat_note=None)
    cap_adj, cap_note = competitive_advantage_period(cap.roic_map, cap.wacc)
    # the same ROIC the spread was built from (invariant I2)
    fin = ctype is CompanyType.FINANCIAL
    # a bank's ROE is not comparable to its industry's return on capital
    sec_adj, sec_note = sector_relative(cap.roic_scored,
                                        None if fin else getattr(f, "terminal_roic_sector", None))
    E_econ = _r_economics(cap.spread, ex.roic_delta, notes, cap_adj=cap_adj, cap_note=cap_note,
                          sector_adj=sec_adj, sector_note=sec_note)
    # the same EV the WACC weights and the reverse DCF were built from
    ev = _enterprise_value(f, cap) if cap.mcap else None
    fy_adj, fy_note = (0.0, None) if fin else fcf_yield_adj(trend_rows, ev, cap.wacc)
    # D24: no consensus is carried by one notch of uncertainty (evaluate), not by P
    P = _r_price(anchor_value, f.price, notes,
                 fcf_adj=fy_adj, fcf_note=fy_note, uncertainty=uncertainty)
    # When the two growth stories disagree, "cheap" is a belief about consensus:
    # cap (never lift) P at NEUTRAL.
    if pv.growth_unreconciled and P is not None and P > NEUTRAL_SCORE:
        notes.append(f"P growth-unreconciled(consensus vs realised FV {pv.growth_fv_x}x)"
                     f"={NEUTRAL_SCORE - P:+.2f}")
        P = NEUTRAL_SCORE
    # A young-company value with a wide or loss-making band anchors (v8.6) but cannot
    # call the stock cheap.
    # E186 (F64): `young_uncertain` is a weight 0-1 (band ratio 3x -> 4x, 1 for every other
    # blocked reason); P moves that share of the way down to neutral, so P has no jump
    # where the chip switches on (HIMS 4.5 -> 2.5 on a +0.84% FV move)
    w_y = float(young_uncertain or 0.0)
    if w_y > 0 and P is not None and P > NEUTRAL_SCORE:
        cut = _q2(_D(repr(w_y * (P - NEUTRAL_SCORE))))
        if cut > 0:
            notes.append(f"P young-DCF uncertain (weight {w_y:.2f})={-cut:+.2f}")
            P = _q2(_D(repr(P)) - _D(repr(cut)))
            if w_y < 1:
                _add_flag(f, (f"young-company DCF value band is nearing the 4x limit: Price is "
                              f"pulled {w_y:.0%} of the way to neutral {NEUTRAL_SCORE} (E186)"))
    return {"D": D, "E_exec": E_exec, "E_econ": E_econ, "P": P}


def _young_uncertain_w(anc, f=None):
    """0-1 weight of the young-DCF Price cap (E186); 0 unless the young model anchors.
    Without consensus, while a remembered consensus FV is in force, never below the weight
    the consensus model applied (stored with the record as young_unc_w): the history
    model's narrower band must not lift P at the same scored FV (HIMS 2.62 -> 2.64). A
    record without the field (written before K10) counts as weight 1, the strictest."""
    y = anc.ydcf or {}
    if not anc.method.startswith("Young-Company"):
        return 0.0
    w = 1.0 if y.get("uncertain") else float(y.get("uncertain_w") or 0.0)
    return w


RATING_TEXT = {"BUY": "MoS >= {b1}% (uncertainty {r})", "HOLD / Accumulate": "MoS {b2}% to {b1}%",
               "HOLD": "MoS {b3}% to {b2}%", "SELL / AVOID": "MoS below {b3}%"}


def rating_from_mos(mos, bands):
    """D6 (audit 2026-12-12), Morningstar's star logic: the rating is where the margin of
    safety sits against the bands its uncertainty asks for. bands = (5, 4, 3, 2) edges:
    >= the 4 edge BUY, >= the 3 edge HOLD / Accumulate, >= the 2 edge HOLD, else SELL."""
    _, b4, b3, b2 = bands
    return ("BUY" if mos >= b4 else "HOLD / Accumulate" if mos >= b3
            else "HOLD" if mos >= b2 else "SELL / AVOID")


def _overall(f, scores, notes, unc=None, anc=None, fv_scored=None, cap=None):
    """The recommendation: the margin of safety against the uncertainty bands
    (rating_from_mos); one quality gate: a business whose return on capital is below its
    cost of capital is at most HOLD (D6). NOT RATED when the value cannot carry a rating
    (not_rated_reasons) or there is no fair value (D25). The DEEP composite is retired
    (D26): the card shows six separate quality labels instead."""
    fv = fv_scored if fv_scored is not None else (anc.value if anc is not None else None)
    mos = (fv - f.price) / fv if (fv and fv > 0 and f.price) else None
    if mos is None:
        why = ("no fair value - the DCF could not run, the reverse DCF shows what the price "
               "implies" if (anc is None or anc.value is None) else "no price")
        _add_flag(f, f"NOT RATED: {why}")
        return NOT_RATED
    bands = uncertainty_mod.bands(unc)
    reco = rating_from_mos(mos, bands)
    notes.append(f"rating(MoS {mos*100:+.1f}%, uncertainty {(unc or {}).get('rating') or 'Unrated'}: "
                 f"BUY >= {bands[1]*100:.0f}%, Accumulate >= {bands[2]*100:.0f}%, "
                 f"HOLD >= {bands[3]*100:.0f}%) -> {reco}")
    # D38 (2026-12-13): the gate reads the ROIC the card shows (cap.spread: the
    # normalized ROIC - WACC), so what is printed is what is applied
    spread = cap.spread if cap is not None else None
    if spread is not None and spread < 0 and _RECO_RANK.get(reco, 0) > _RECO_RANK["HOLD"]:
        _add_flag(f, (f"ROIC {(cap.spread + cap.wacc)*100:.1f}% below WACC {cap.wacc*100:.1f}%: the "
                      f"business does not earn its cost of capital, rating at most HOLD ({reco} by MoS)"))
        reco = "HOLD"
    elif (spread is None and cap is not None and _RECO_RANK.get(reco, 0) > _RECO_RANK["HOLD"]
          and not (f.equity is not None and f.cash is not None and cap.ic is not None
                   and cap.ic <= 0 and (f.operating_income or 0) > 0)):
        # the gate cannot pass a test it could not run: no measurable ROIC is at most HOLD.
        # A firm earning on zero or negative net capital (cash above debt + equity) is not
        # unmeasured: it earns above any cost of capital (D29)
        _add_flag(f, f"ROIC not measurable: the cost-of-capital test cannot pass, rating at most HOLD ({reco} by MoS)")
        reco = "HOLD"
    why_not = not_rated_reasons(unc, anc, f)
    if why_not:
        for w in why_not:
            _add_flag(f, f"NOT RATED: {w}")
        reco = NOT_RATED
    return reco


def _pct(x, nd):
    """x as a rounded percentage, None-safe (0.0 stays 0.0)."""
    return round(x * 100, nd) if x is not None else None


def _round_nonzero(x, nd=2):
    """round(x), or None when x is missing or zero (zero means not computed)."""
    return round(x, nd) if x else None


def _beta_source(f, anc):
    """Where the valuation's beta came from, in the same terms as its flag."""
    if not f.beta_unlevered_industry:
        return "regression" if f.beta else "default 1.0"
    mcap = f.market_cap or ((f.price or 0) * (f.shares_diluted or 0)) or None
    if f.beta and _early_stage(f, mcap):
        if anc and (anc.method or "").startswith("Young-Company"):
            return "bottom-up industry (early stage: failure risk carried by p_survival)"
        return f"bottom-up industry (early stage: {EARLY_BETA_NOTE.format(reg=f.beta)})"
    return "bottom-up: " + (f.beta_industry or "industry")


def _key_metrics(f, cap, gr, dil, pv, pi, ex, fv_disagreement, ctype=CompanyType.STANDARD,
                 anc=None):
    dcf = (anc.dcf if anc else None) or {}
    di = dcf.get("inputs") or {}
    crp = getattr(f, "crp", None)
    return {"wacc_pct": round(cap.wacc * 100, 2),
            "company_type": ctype.value,
            "damodaran_industry": getattr(f, "damodaran_industry", None),
            "industry_basis": getattr(f, "industry_basis", None),
            "crp_pct": _pct(crp, 2) if crp else None,
            "crp_basis": getattr(f, "crp_basis", None) if crp else None,
            "dcf_growth_pct": _pct(di.get("g_high"), 1),
            "dcf_growth_path_pct": [_pct(g, 1) for g in (di.get("growth_path") or [])] or None,
            "dcf_margin_target_pct": _pct(di.get("margin_target"), 1),
            "dcf_sales_to_capital": di.get("sales_to_capital"),
            "dcf_terminal_share_pct": dcf.get("terminal_share_pct"),
            # the fair value rests on history, not on an analyst path: the card badge
            "no_consensus": bool(dcf) and dcf.get("growth_basis") != "consensus",
            "cycle": (dcf.get("sources") or {}).get("cycle"),
            "ke_pct": round(cap.ke * 100, 2),
            "kd_pct": _pct(cap.kd_pre, 2),                       # pre-tax
            "kd_after_pct": _pct(cap.kd_pre * (1 - cap.tax), 2) if cap.kd_pre else None,
            "kd_coverage_x": round(cap.coverage, 2) if cap.coverage is not None else None,
            "young_uncertain_w": _young_uncertain_w(anc) if anc else None,
            # F27/E180: what the card shows. The DCF's Kd/WACC keep the coverage above (on
            # the DCF's EBIT, E131); with a TTM EBIT at or below 0 the card shows the TTM
            # coverage (<= 0x) and a warning instead of the normal-margin coverage (COST 131x)
            **_coverage_display(f, cap),
            "roic_pct": _pct(cap.roic, 2),
            # what the card prints beside WACC and the spread was built from: I2
            # requires the same number, median damping included, with or without R&D
            "roic_adj_pct": _pct(cap.roic_scored, 2),
            # before median damping, so the normalisation is inspectable
            # the TTM measured, not a normal: R&D-capitalized like the headline (E127)
            "roic_measured_pct": _pct(cap.roic_measured, 2) if cap.rd else None,
            "roic_valuation_pct": _pct(cap.roic_used, 2),
            "roic_scoring_basis": cap.scoring_basis,
            "roic_trend_w": round(cap.trend_w, 4),
            "roic_trend_d_pts": None if cap.trend_d is None else round(cap.trend_d, 3),
            "roic_ebit": round(cap.roic_ebit, 0) if cap.roic_ebit is not None else None,
            "roic_ic": round(cap.roic_ic, 0) if cap.roic_ic is not None else None,
            "roic_ic_addback": round(cap.roic_ic_addback, 0),
            "spread_pct": _pct(cap.spread, 2),
            # anything comparing two ROICs must first agree on this basis
            "roic_basis": ("roe_book_equity" if ctype is CompanyType.FINANCIAL
                           else "rd_capitalized+leases" if cap.rd else "raw+leases"),
            "incremental_roic_pct": _pct(ex.inc_roic, 1),
            "terminal_roic_pct": round(gr.roic_term * 100, 1),
            "terminal_beta": round(cap.beta_t, 2),
            "terminal_ke_pct": round(gr.ke_stable * 100, 2),
            "terminal_wacc_pct": round(cap.wacc_term * 100, 2),
            "growth_pct": round(gr.growth * 100, 1), "beta": round(cap.beta, 2),
            "beta_regression": round(f.beta, 2) if f.beta else None,
            "beta_source": _beta_source(f, anc),
            # consensus growth drives the FV, realised growth drives Demand: both
            # published so a reader sees which story the price needs
            "growth_realised_pct": _pct(pv.g_realised, 1),
            "fv_peg_realised": _round_nonzero(pv.fv_peg_realised),
            "growth_fv_x": pv.growth_fv_x,
            "sbc_pct_of_rev": round(f.sbc / f.revenue * 100, 1) if (getattr(f, "sbc", None) and f.revenue) else None,
            "sbc_dilution_pct": round(dil.rate * 100, 2) if dil.rate else None,
            "dilution_source": dil.label,
            "forward_eps_diluted": _round_nonzero(dil.fwd_eps),
            "justified_pe": (pv.peg_detail or {}).get("fair_pe"),
            "erp_pct": round(config.ERP * 100, 2), "erp_as_of": config.ERP_AS_OF,
            "operating_leases": _round_nonzero(cap.lease, 0),
            "terminal_margin_pct": _pct(pi.tmargin, 1),
            "terminal_margin_anchored": pi.tm_anchored,
            # set when [low, high] must not be read as a range
            "fv_disagreement_x": fv_disagreement}


def _verdict(f, v):
    km = v.key_metrics
    # A valued pre-profit name states its worth, survival assumption and distress
    # floor, not just what the market has priced in.
    if v.anchor_method and v.anchor_method.startswith("Young-Company"):
        y = v.young_dcf or {}
        rd = v.reverse_dcf or {}
        up = (f"{((v.anchor_value - f.price) / f.price * 100):+.0f}% upside" if f.price else "")
        return (f"{v.recommendation} - Pre-profit forward DCF ${v.anchor_value} ({up}); "
                f"band ${v.range_low}-${v.range_high}, survival {y.get('p_survival')}, "
                f"distress ${y.get('distress_per_share')}. Market prices "
                f"~{rd.get('implied_cagr_pct')}% 10y CAGR. conf {f.confidence}")
    if v.anchor_method == "Terminal-Anchored Reverse DCF":
        rd = v.reverse_dcf or {}
        if rd.get("triggered"):
            # this branch also catches profitable companies with missing FV inputs
            lbl = "Pre-profit" if not (f.net_income and f.net_income > 0) else "No point FV (insufficient data)"
            # implied_cagr_pct is None when no growth rate justifies the price
            _icagr = rd.get("implied_cagr_pct")
            _act = rd.get("actual_1y_pct")
            _lead = (f"market prices ~{_icagr}% 10y CAGR"
                     if _icagr is not None
                     else "ไม่มีอัตราการเติบโตใดที่ทำให้ราคานี้สมเหตุผล (มูลค่าอิ่มตัวก่อนถึงราคา)")
            _cmp = f" vs actual {_act}%" if _act is not None else ""
            return (f"{v.recommendation} - {lbl}: {_lead}{_cmp} "
                    f"({rd.get('verdict')}). conf {f.confidence}")
        return (f"{v.recommendation or 'N/A'} - insufficient data for a point fair value. conf {f.confidence}").strip()
    fv = v.anchor_value
    if fv is None:
        return (f"{v.recommendation or 'N/A'} - no fair value computed. conf {f.confidence}").strip()
    up = (f"{((fv - f.price) / f.price * 100):+.0f}% upside" if f.price else "")
    band = f"range ${v.range_low}-${v.range_high}" if v.range_low else ""
    eq = f", EQ {v.eq_verdict}" if v.eq_verdict else ""
    return (f"{v.recommendation} - {v.anchor_method} ${fv} ({up}); {band}. "
            + (f"ROE {km.get('roic_pct')}% vs Ke {km.get('ke_pct')}% "
               if km.get("roic_basis") == "roe_book_equity" else
               f"ROIC {km.get('roic_adj_pct') or km.get('roic_pct')}% vs WACC {km.get('wacc_pct')}% ")
            + 
            f"(Ke {km.get('ke_pct')}%), growth {km.get('growth_pct')}%{eq}. conf {f.confidence}").strip()