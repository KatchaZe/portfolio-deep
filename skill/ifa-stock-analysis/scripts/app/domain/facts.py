"""
FinancialFacts — the single normalized data object the DEEP engine consumes.

Every value carries its source in `provenance` so any number can be traced. A
ticker-level `confidence` (0-100) and `flags` are filled by pipeline/validate.py.
Plain values + a provenance dict keep it JSON-serialisable for the store.
"""
import math
from dataclasses import dataclass, field
from typing import Optional

DEFAULT_TAX_RATE = 0.21


def effective_tax_rate(income_before_tax, tax_expense):
    """tax / pretax income when it lands in 0-60%, else None (a loss year or a one-off).
    A loss year is None even when the ratio is positive: a tax BENEFIT over a pre-tax
    LOSS (RKLB 13.7%, HIMS 13.1%) is not the rate future profits will pay."""
    if income_before_tax and tax_expense is not None and income_before_tax > 0:
        r = tax_expense / income_before_tax
        if 0 <= r <= 0.6:
            return r
    return None


# F63/E179: an effective rate over a pre-tax income near zero is noise, not a rate
# (MOH: +$0.052B pre-tax on $44B revenue after the impairment add-back = 58%). The
# weight on the filed rate ramps from 0 at TAX_BASE_LO to 1 at TAX_BASE_HI of revenue
# (the rest is 21%), so the rate is continuous in pre-tax income.
# E187 (K10 verify 1): on the filed-rate axis the rate is held at TAX_RATE_CAP from 50%
# up, at any rate above it too. K10 tapered 50-60% toward 21%, so a higher filed tax
# gave a lower modelled tax and a higher FV (ELV at 55%: SELL -> HOLD). The used rate is
# now non-decreasing in the filed rate (from 0% up) and FV non-increasing.
TAX_BASE_LO, TAX_BASE_HI = 0.0025, 0.01
TAX_RATE_CAP = 0.50


def _ramp(x, lo, hi):
    return 0.0 if x <= lo else 1.0 if x >= hi else (x - lo) / (hi - lo)


def blended_tax_rate(income_before_tax, tax_expense, revenue, default=DEFAULT_TAX_RATE):
    """(rate, weight): weight x min(filed rate, 50%) + (1 - weight) x the default.
    weight 0 = the default alone (a loss, a negative rate, or pre-tax income at or below
    0.25% of revenue); 1 at pre-tax >= 1% of revenue. A filed rate above 50% (60%, 80%)
    is used as 50%. Without revenue the base ramp is skipped (weight 1)."""
    ibt, txe = income_before_tax, tax_expense
    if ibt is None or txe is None or ibt <= 0:
        return default, 0.0
    r = txe / ibt
    if r < 0:
        return default, 0.0
    w = _ramp(ibt / revenue, TAX_BASE_LO, TAX_BASE_HI) if revenue and revenue > 0 else 1.0
    return w * min(r, TAX_RATE_CAP) + (1.0 - w) * default, w


def filed_rate_capped(income_before_tax, tax_expense):
    """The filed rate when it is above TAX_RATE_CAP (the flag reads it), else None."""
    if income_before_tax and income_before_tax > 0 and tax_expense is not None:
        r = tax_expense / income_before_tax
        return r if r > TAX_RATE_CAP else None
    return None


# Provenance of nonop_investments_to_assets when SEC data WAS read for it and the filer has
# a recent balance sheet but no investment line at all (review C10). Only this marker lets
# the card say "SEC data has no ... line"; a missing field (stored facts from before the
# field existed, or facts not from SEC) says nothing. sources/sec_edgar.py writes the same
# literal (sources may not import domain); tests/test_fix2_e_nonop_flag.py pins them equal.
NONOP_NONE_FILED = "sec: no investment line the app reads"
# The same marker as stored before round 4 (review P5); facts saved with it still say so.
NONOP_NONE_FILED_LEGACY = "sec: no investment line filed"
# ... and when every recent date carries only the current equity-securities leg, a current
# asset that is not a cross holding (round 3, review N1): the bridge adds none, and the card
# says why instead of saying nothing. sources/sec_edgar.py writes the same literal.
NONOP_CURRENT_ONLY = "sec: only current equity securities filed"


# Per-ticker overrides set on the dashboard (round 3, review C17). The store keeps
# store["overrides"][TICKER][field] = {"value", "set_on" (YYYY-MM-DD), "reason"};
# apply_overrides puts each value on the facts whenever they are built or refreshed, so a
# refresh never drops it. Only the fields below can be overridden, each checked by
# override_value; a later "per-ticker overrides" feature adds fields here.
OVERRIDE_FIELDS = ("young_margin_year", "driver_growth", "driver_margin", "driver_s2c", "driver_roic",
                   "driver_acq")

# Value-driver sources (plan step 4): the FCFF DCF's four drivers each take a default by
# rule; the user may pick another AUTOMATIC source per ticker (never a typed number).
# override field "driver_<name>" holds one of these keys. "rule" = the engine's default
# rule for that driver (moat-based margin, held sales-to-capital, moat terminal ROIC).
DRIVER_SOURCES = {"growth": ("consensus", "history"),
                  "margin": ("rule", "own", "industry"),
                  "s2c": ("rule", "own", "industry"),
                  "roic": ("rule", "wacc", "industry"),
                  # E5 (plan step 5): a serial acquirer's story, amortization of acquired
                  # intangibles added back to EBIT AND acquisitions counted as reinvestment
                  "acq": ("rule", "acquirer")}


def override_value(field_name, value):
    """The value to keep for an override of `field_name`; ValueError when it cannot be used.
    young_margin_year: a whole year 1-10 ("5", 5 and 5.0 are year 5; 5.5, 0, 11, NaN, inf
    and True are refused)."""
    if field_name == "young_margin_year":
        try:
            v = None if isinstance(value, bool) else float(value)
        except (TypeError, ValueError):
            v = None
        if v is None or not math.isfinite(v) or v != int(v) or not 1 <= v <= 10:
            raise ValueError("young_margin_year must be a whole year 1-10")
        return int(v)
    if field_name.startswith("driver_") and field_name[7:] in DRIVER_SOURCES:
        keys = DRIVER_SOURCES[field_name[7:]]
        if not isinstance(value, str) or value.strip() not in keys:
            raise ValueError("%s must be one of %s" % (field_name, ", ".join(keys)))
        return value.strip()
    raise ValueError("no override for %s" % field_name)


def apply_overrides(ff, entries):
    """Put the stored overrides `entries` ({field: {value, set_on, reason}}) on facts `ff`:
    the field takes the value (provenance "override (set <date>)") and ff.overrides keeps
    the entry. An entry that no longer validates is left out, with a flag."""
    for name in OVERRIDE_FIELDS:
        e = (entries or {}).get(name)
        if not isinstance(e, dict):
            continue
        try:
            v = override_value(name, e.get("value"))
        except ValueError:
            ff.flags.append("override %s %r not used (not a valid value)" % (name, e.get("value")))
            continue
        if not name.startswith("driver_"):          # a driver source is read off ff.overrides
            ff.set(name, v, "override (set %s)" % (e.get("set_on") or "?"))
        ff.overrides[name] = {"value": v, "set_on": e.get("set_on"), "reason": e.get("reason") or ""}
    return ff


@dataclass
class FinancialFacts:
    ticker: str
    company: Optional[str] = None
    sector: Optional[str] = None
    currency: str = "USD"
    # The latest reported period end (YYYY-MM-DD): the TTM / 10-Q end on the SEC path
    # (sec_edgar sets it to latest_period_end), the year end for a 20-F or FMP filer.
    # It is NOT the last 10-K year: that is last_annual_end (E148).
    fiscal_year: Optional[str] = None
    as_of: Optional[str] = None                 # when this snapshot was built

    price: Optional[float] = None

    # income (latest annual — FMP normalized, no TTM-summing)
    revenue: Optional[float] = None
    operating_income: Optional[float] = None
    net_income: Optional[float] = None
    eps_gaap: Optional[float] = None
    shares_diluted: Optional[float] = None
    # the basic average moved by what the cover page did since the middle of the period, plus
    # the dilution of options and RSUs: the count a value per share is divided by
    # (share_count below). None when nothing corrects the filed diluted average.
    shares_current: Optional[float] = None
    # P2-1: diluted share count by fiscal year (newest first). The REAL dilution the
    # valuation cares about — net of buybacks — rather than the SBC/market-cap proxy,
    # which measures gross grants and moves with the share PRICE. A share count, so it
    # is deliberately NOT in normalize._MONEY: never FX-convert it.
    shares_diluted_annuals: list = field(default_factory=list)
    income_before_tax: Optional[float] = None
    tax_expense: Optional[float] = None

    # balance
    total_debt: Optional[float] = None
    cash: Optional[float] = None
    equity: Optional[float] = None
    operating_leases: Optional[float] = None    # P1-5: lease liability (SEC ASC 842) — treated as debt
    operating_leases_prior: Optional[float] = None  # REV-4: prior-year lease liability (like-for-like IC trend)
    minority_interest: Optional[float] = None   # NCI at book (balance sheet); a claim on the firm ahead of common equity
    # preferred stock, the higher of carrying amount and liquidation preference: ahead of common
    preferred_stock: Optional[float] = None
    # still owed to the sellers of acquired businesses, at fair value: ahead of common
    contingent_consideration: Optional[float] = None
    # noncontrolling interest + redeemable preferred + contingent consideration: outside `equity`, inside the
    # capital the consolidated EBIT is earned on (ic_components_dated: "beside_equity")
    capital_beside_equity: Optional[float] = None
    capital_beside_equity_prior: Optional[float] = None
    # E4: cross holdings (long-term / equity-method investments, non-marketable equity,
    # noncurrent securities) at book, divided by total_assets so the number carries no
    # currency; the engine adds share x total_assets to equity (sources/sec_edgar.py rule)
    nonop_investments_to_assets: Optional[float] = None

    # cash flow
    capex: Optional[float] = None
    dep_amort: Optional[float] = None
    sbc: Optional[float] = None

    # --- v8.2 extra fundamentals (SEC-sourced) -------------------------------
    cfo: Optional[float] = None                 # cash flow from operations (TTM) — earnings quality
    total_assets: Optional[float] = None        # accruals-ratio denominator
    receivables: Optional[float] = None         # AR vs revenue (channel-stuffing check)
    receivables_prior: Optional[float] = None   # REV-19: prior AR — makes that check computable
    # REV-18: working-capital components -> dWC leg of Damodaran's reinvestment
    inventory: Optional[float] = None
    inventory_prior: Optional[float] = None
    accounts_payable: Optional[float] = None
    accounts_payable_prior: Optional[float] = None
    interest_expense: Optional[float] = None    # → interest coverage → synthetic Kd for true WACC
    rnd_expense: Optional[float] = None          # current-year R&D (TTM)
    rnd_annuals: list = field(default_factory=list)               # R&D series (newest first) — R&D capitalization
    operating_income_annuals: list = field(default_factory=list)  # op-income series (newest first) — margin trend / ΔNOPAT
    # prior fiscal-year balance (instant) — prior invested capital for 5y spread trend
    equity_prior: Optional[float] = None
    total_debt_prior: Optional[float] = None
    cash_prior: Optional[float] = None
    # --- 🟢 round 2: organic growth + billings (SEC) -------------------------
    acquisitions_net: Optional[float] = None    # M&A cash spent (TTM) — organic-growth penalty
    intangible_amortization: Optional[float] = None  # amortization of intangibles (TTM), E5 acquirer story
    impairment_ttm: Optional[float] = None      # asset/goodwill impairment charges (TTM)
    restructuring_ttm: Optional[float] = None   # restructuring charges (TTM)
    acquired_iprd_ttm: Optional[float] = None   # acquired in-process R&D expensed (TTM)
    gain_ttm: Optional[float] = None            # one-time gain the filer's lines put inside EBIT (TTM)
    operating_income_gaap: Optional[float] = None   # reported EBIT before the add-back
    deferred_revenue: Optional[float] = None    # contract liability — billings/leading signal
    deferred_revenue_prior: Optional[float] = None
    # --- 🟢 round 2: consensus path + peers (FMP) ----------------------------
    fwd_growth_near: Optional[float] = None      # next-FY consensus revenue growth
    fwd_growth_far: Optional[float] = None       # final-FY consensus revenue growth (fade)
    n_analysts: Optional[int] = None             # consensus breadth (reliability gate)
    fwd_growth_y1: Optional[float] = None        # next-FY consensus revenue vs last actual FY
    # consensus revenue growth year by year from the last actual FY: [[growth, analysts], ...]
    rev_growth_path: list = field(default_factory=list)
    n_analysts_y2: Optional[int] = None          # coverage of the second estimate year
    # the day the consensus path / forward EPS were last read LIVE (a last-good reuse
    # keeps the original date, so it can never be extended past its 30 days)
    consensus_as_of: Optional[str] = None
    # which provider the consensus came from, field by field, and where FMP and the
    # import file disagree by more than 5% (pipeline.fundamentals._estimate_path)
    consensus_sources: dict = field(default_factory=dict)
    forward_eps_as_of: Optional[str] = None
    peer_median_growth: Optional[float] = None   # median revenue growth of the sector cohort
    terminal_roic_sector: Optional[float] = None  # Damodaran industry ROIC — perpetuity ceiling
    # Damodaran industry unlevered beta (corrected for cash) and the industry it came
    # from — the engine re-levers it at the firm's market D/E (bottom-up beta).
    beta_unlevered_industry: Optional[float] = None
    beta_industry: Optional[str] = None
    # Where the company sits, for every industry- and country-level input. `industry`
    # and `country` are the FMP profile's own labels; `damodaran_industry` is the
    # resolved Damodaran industry and `industry_basis` how it was resolved
    # (override / industry / keyword / sector, see sources/industries.py).
    industry: Optional[str] = None
    country: Optional[str] = None
    damodaran_industry: Optional[str] = None
    industry_basis: Optional[str] = None
    # Industry operating margin and sales-to-capital (Damodaran datasets): the young
    # DCF's target margin and the FCFF DCF's reinvestment band for any new name.
    industry_margin: Optional[float] = None
    industry_sales_to_capital: Optional[float] = None
    # Young-company DCF: the year (1-10) the operating margin reaches its target (B3, review
    # C17). An input like the facts above, read by the engine; None = 10, the old t/10 ramp.
    # Set by the user on the young-company card (a per-ticker override, apply_overrides).
    young_margin_year: Optional[int] = None
    # The per-ticker overrides applied to these facts, {field: {value, set_on, reason}}
    # (apply_overrides), so the card can say a value is the user's and since when.
    overrides: dict = field(default_factory=dict)
    # D23: the Damodaran industry's market debt ratio D/(D+E) and its pre-tax cost of debt
    # over the riskfree rate (wacc.html): the stable phase's financing
    industry_debt_ratio: Optional[float] = None
    industry_kd_spread: Optional[float] = None
    # Country risk premium over the US, weighted by where revenue is earned, and how
    # the weights were set (revenue-mix override, or the domicile alone).
    crp: Optional[float] = None
    crp_basis: Optional[str] = None
    # The revenue mix the CRP was priced on ({market: weight}) and where it came from
    # (config / dashboard / 10-K note). None = priced on the domicile. Stored so the
    # Risk Desk reads the same mix without the 10-K cache (wiped on every Render deploy).
    crp_mix: Optional[dict] = None
    crp_mix_source: Optional[str] = None
    # "us-gaap" or "ifrs" (SEC companyfacts namespace). Under US GAAP the whole
    # operating-lease cost sits in EBIT; under IFRS 16 its interest is below EBIT.
    accounting_standard: Optional[str] = None
    # Market cap as reported for the US-LISTED security. Quoted in the same unit as
    # `price`, so for an ADR it already embeds the depositary ratio — which is why it
    # beats price x SEC-share-count for foreign filers (TSM files 25.9B ORDINARY
    # shares against a price per ADR worth 5 of them). See pipeline/normalize.py.
    market_cap: Optional[float] = None
    peers: list = field(default_factory=list)    # FMP stock-peers (when fetched)
    # the newest 10-Q/10-K that SEC companyfacts had not ingested, and whether it was
    # read from the filing's own XBRL instance instead (sources/sec_gap.py); None = none
    sec_gap: Optional[dict] = None
    # SEC Standard Industrial Classification [code, description] (submissions feed);
    # the relative-valuation peers are matched on it
    sic: Optional[list] = None
    # --- 🟢 round 3: own 5y P/E percentile (re-rating, Price adj) -------------
    own_pe_pctile: Optional[float] = None        # 0=cheapest / 1=richest vs own 5y P/E range
    eps_annuals_dated: list = field(default_factory=list)  # [[FY_end, diluted_EPS], …] newest first

    # market / consensus
    beta: Optional[float] = None
    dividend_ps: Optional[float] = None         # last annual dividend/share (FMP lastDiv); 0/None = non-payer
    forward_eps: Optional[float] = None         # NTM adjusted consensus (blended median)
    growth_lt: Optional[float] = None           # decimal, e.g. 0.15
    # --- Phase 2: multi-source forward-EPS blend (dispersion) ----------------
    forward_eps_sources: dict = field(default_factory=dict)  # {source: eps} that fed the blend
    forward_eps_low: Optional[float] = None
    forward_eps_high: Optional[float] = None
    forward_eps_spread_pct: Optional[float] = None           # (high-low)/median*100
    forward_eps_n: int = 0                                    # number of sources blended

    # history for CAGR (newest first): [latest_FY, FY-1, FY-2, FY-3]
    revenue_annuals: list = field(default_factory=list)

    # --- T5: dated annual series for the 5-year trend strip ------------------
    # Each is [[FY_end, value], …] newest first. DATED because two SEC tags do not
    # necessarily cover the same fiscal years — a filer can report GrossProfit for 18
    # years and revenue for 10 — so a margin built by zipping bare lists on INDEX would
    # divide one year's profit by another year's revenue. domain/trend.py aligns on the
    # date and drops years where either side is missing. All are money and DO get
    # FX-converted (pipeline/normalize._MONEY_SERIES_DATED).
    revenue_annuals_dated: list = field(default_factory=list)
    operating_income_annuals_dated: list = field(default_factory=list)
    cfo_annuals_dated: list = field(default_factory=list)
    # 2026-08-17: per-year SBC, so free_cash_flow can deduct the expense CFO adds back
    sbc_annuals_dated: list = field(default_factory=list)
    capex_annuals_dated: list = field(default_factory=list)
    gross_profit_annuals_dated: list = field(default_factory=list)
    cost_of_revenue_annuals_dated: list = field(default_factory=list)
    # M&A cash per fiscal year: tells organic growth from bought growth (CELH +85%)
    acquisitions_annuals_dated: list = field(default_factory=list)
    # one-time charges inside EBIT (domain/one_time.py decides which are added back)
    restructuring_annuals_dated: list = field(default_factory=list)
    impairment_annuals_dated: list = field(default_factory=list)
    acquired_iprd_annuals_dated: list = field(default_factory=list)
    gain_annuals_dated: list = field(default_factory=list)
    # E130: the same charges per quarter ({end_date: value}, a fiscal Q4 derived as
    # FY - 9M), so the trend test compares quarters after the TTM's add-back rule
    impairment_quarters: dict = field(default_factory=dict)
    restructuring_quarters: dict = field(default_factory=dict)
    acquired_iprd_quarters: dict = field(default_factory=dict)
    gain_quarters: dict = field(default_factory=dict)
    # peer panel only (display): one value per fiscal-year END DATE, revenue merged
    # across concepts (sec_edgar.panel_fy_series); no score reads these
    revenue_fy_dated: list = field(default_factory=list)
    gross_profit_fy_dated: list = field(default_factory=list)
    cost_of_revenue_fy_dated: list = field(default_factory=list)
    operating_income_fy_dated: list = field(default_factory=list)
    # {FY_end: {equity, cash, debt, lt_source}} at the income-statement year-ends —
    # invested capital per year, so ROIC can be a SERIES rather than one snapshot.
    # A dict, not a list: FX conversion handles it separately (see normalize).
    ic_components_dated: dict = field(default_factory=dict)

    # EPS surprise track record (oldest->newest), each: quarter/eps_actual/
    # eps_estimate/surprise_pct/grade(beat|meet|miss). Display + confidence input.
    earnings_surprises: list = field(default_factory=list)

    # revenue beat/miss (built forward): the current-quarter consensus we snapshot,
    # and the SEC ~90-day actuals used to grade past snapshots. History itself
    # lives in the store (accumulates across refreshes), not here.
    rev_estimate_curq: Optional[dict] = None            # {quarter_end, estimate}
    revenue_quarters: dict = field(default_factory=dict)  # {end_date: actual_revenue}
    # quarterly operating income ({end_date: op_income}) — paired with revenue_quarters
    # to build the operating-margin trend (margin_track). SEC ~90-day periods.
    operating_income_quarters: dict = field(default_factory=dict)
    # quarterly diluted EPS actuals ({end_date: eps}) from SEC — the free, always-
    # available ACTUAL used to grade analyst estimates immediately (surprise_backfill),
    # so the EPS row fills even when Yahoo earningsHistory is blocked.
    eps_quarters: dict = field(default_factory=dict)
    # Phase 3: immediate revenue beat/miss from FMP (revenueActual vs revenueEstimated),
    # a fallback for the build-forward history so the Rev row isn't empty for ~1 year.
    rev_surprises_fmp: list = field(default_factory=list)
    # Immediate EPS beat/miss reconstructed from FMP quarterly estimates x SEC EPS
    # actuals (surprise_backfill) — fallback when reconciled earnings_surprises is empty.
    eps_surprises_backfill: list = field(default_factory=list)

    # quality
    provenance: dict = field(default_factory=dict)   # {field_name: source}
    confidence: int = 0
    confidence_tier: str = ""                          # green / yellow / red
    # L4 (2026-08-10): False when the filed per-share earnings and the quoted price are
    # not in the same currency x share unit. TSM files in TWD while the ADR is quoted in
    # USD, and `currency` reported USD, so nothing converted: EPS came out ~35x too
    # large and every PER-SHARE fair value inherited it. Gating one consumer at a time
    # does not work — the forward-EPS gate closed the PEG path and the Future Value
    # Projection, which builds its own EPS from net_income/shares, produced $5,881
    # against a $421 price instead. This flag is read once, where per-share value is
    # created, so a new valuation method cannot reopen the hole by accident.
    per_share_unit_ok: bool = True
    flags: list = field(default_factory=list)
    forward_eps_raw: Optional[float] = None            # consensus before plausibility fix

    def set(self, name, value, source):
        """Set a field and record where it came from."""
        if value is not None:
            setattr(self, name, value)
            self.provenance[name] = source

    @property
    def last_annual_end(self):
        """The last 10-K fiscal year end: the newest date of revenue_annuals_dated, the
        year revenue_annuals[0] is. Consensus years are counted from it (E148). Without
        dated annuals (a fallback that dropped them) it is fiscal_year, as before."""
        dated = [d for d, _ in (self.revenue_annuals_dated or []) if d]
        return str(max(dated))[:10] if dated else self.fiscal_year

    @property
    def one_time_addback(self):
        """What domain/one_time added back to EBIT (0.0 when nothing was)."""
        if self.operating_income is None or self.operating_income_gaap is None:
            return 0.0
        return self.operating_income - self.operating_income_gaap

    @property
    def tax_rate(self):
        """Effective rate on the same pre-tax income the EBIT describes. The one-time
        charges added back to EBIT come back with the tax they saved: CELH's $413M
        restructuring left an 8.8% rate on an EBIT that no longer carried it. Blended
        toward 21% when that pre-tax income is near zero (blended_tax_rate, E179)."""
        return self._tax_blend()[0]

    def _tax_blend(self):
        from domain.one_time import ADDBACK_TAX_RATE
        ibt, txe, add = self.income_before_tax, self.tax_expense, self.one_time_addback
        if add and ibt is not None and txe is not None:
            ibt, txe = ibt + add, txe + add * ADDBACK_TAX_RATE
        return blended_tax_rate(ibt, txe, self.revenue)

    def _sourced_tax_rate(self):
        r, w = self._tax_blend()
        return r if w > 0 else None

    @property
    def tax_rate_weight(self):
        """Weight on the filed effective rate (0 = all default, 1 = all filed)."""
        return self._tax_blend()[1]

    @property
    def tax_rate_defaulted(self):
        """True when tax_rate fell back to DEFAULT_TAX_RATE (the flag reads this, so it
        cannot disagree with the rate the valuation used: PFE showed "defaults to 21%"
        over a 16.8% rate)."""
        return self._sourced_tax_rate() is None

    def to_dict(self):
        d = {k: v for k, v in self.__dict__.items()}
        d["tax_rate"] = self.tax_rate
        return d


def share_count(f):
    """The count a value per share is divided by: today's, else the diluted average. An
    earnings-per-share figure keeps shares_diluted, the average its earnings ran on."""
    return getattr(f, "shares_current", None) or f.shares_diluted


def claims_before_common(f):
    """Noncontrolling interest at book + preferred stock + contingent consideration: what an
    equity bridge deducts beside debt. Absent is zero."""
    return sum(getattr(f, n, None) or 0.0 for n in ("minority_interest", "preferred_stock", "contingent_consideration"))
