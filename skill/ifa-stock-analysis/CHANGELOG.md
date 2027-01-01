# v9.0 build 2027-01-02b (earnings quality reads one clock, no fair value moves)

- Receivables and deferred revenue, newest balance against a year ago, are held against the newest quarter's revenue growth over the same year, not the last fiscal year's. ORCL and REGN read CLEAN instead of REVIEW (Execution +1.0).

# v9.0 build 2026-12-29a (growth when analysts' years 3-5 are missing)

- A non-cyclical company whose consensus stops at one or two years closes 40% of the gap to 5% growth each year, then fades to the stable rate (locked test of 2026-12-27). Companies with a third analyst year are valued as before.

# v9.0 build 2026-12-26b (contingent consideration, convertible notes)

- Contingent consideration still owed for past acquisitions is deducted like debt and counted as invested capital (ABBV 25,374M, PFE 2,381M).
- Convertible notes are deducted as debt, so their shares are left out of the share count when the filing shows them (TMDX).

# v9.0 build 2026-12-26a (moat cap switched on)

- Terminal ROIC is held to the stable WACC + 1.8 points for a wide moat and to the stable WACC for a narrow one: the medians tools/moat_durability.py measured on 5,438 US filers.

# v9.0 build 2026-12-25o (engine copy rebuilt: first read of live SEC data)

- Invested capital holds noncontrolling interest and redeemable preferred, today and in every year the moat class reads: the claims the bridge deducts are the capital the EBIT was earned on. CELH: ROIC 32% to 14%, moat narrow to none.
- Share count = basic average + what the cover-page count did since the middle of the newest quarter (at most 5%) + dilution. The cover itself is not used: it holds shares the average does not (LLY's employee trust, TSLA's restricted award). Shares from converting preferred are not counted beside the preferred; a loss quarter uses the newest quarter's dilution within a year and says so.
- GOOGL's mandatory convertible preferred (18,023M) is read from its own tag and deducted.
- A bank's preferred comes off its book equity in the excess-return model.

# v9.0 build 2026-12-25c (engine copy rebuilt: review round 3, no fair value moves)

- `config.MOAT_EXCESS_CAP` can hold a wide or narrow moat's terminal ROIC to WACC + a measured number. It is off (None) until tools/moat_durability.py has run on every US filer.

# v9.0 build 2026-12-25b (engine copy rebuilt: review round 2, the equity bridge)

- Preferred stock (the higher of carrying amount and liquidation preference) is deducted before the common shares, beside noncontrolling interest.
- Value per share is divided by the cover-page share count + option and RSU dilution, not by a year-to-date average; the quarter's diluted average stays when the cover is more than 5% from it.
- A fair value under 10% of the price is NOT RATED (it was SELL / AVOID).

# v9.0 build 2026-12-25a (engine copy rebuilt: review round 1, no fair value or rating moves)
- `roic_adj_pct` is the ROIC the spread is measured on for every company, R&D or not (TSM printed 55.9% beside a
  spread built from 44.7%).

# v9.0 build 2026-12-23a (engine copy rebuilt: client funds, E5 acquirer story, plan step 5)
- Cash leaves out customer money a payments or payroll firm holds beyond restricted cash and segregated
  customer funds (MELI), with a flag when the lines cannot be read.
- `value_drivers` gains `acq`: the serial-acquirer story (amortization of intangibles added back, acquisition
  spend reinvested every year). Pick it with `"overrides": {"driver_acq": {"value": "acquirer"}}`.

# v9.0 build 2026-12-22a (engine copy rebuilt: value-driver sources, plan step 4)
- Each FCFF DCF driver (growth, target margin, sales-to-capital, terminal ROIC) lists its automatic
  sources and the DCF value each gives (`value_drivers` in --brief). input.json takes the store's
  `overrides`, so a pick made on the dashboard values the same here.

# v9.0 build 2026-11-30b (engine copy rebuilt: round K6, K5 verifier N1-N7)
- Quarter charges are attributed per tag GROUP: a YTD/FY figure's residual is taken against the quarters the group
  already knows (no phantom PEP Q1 2025 $820M; ACHC's year-ago Q3 2025 reads 4.70%, not 34.77%). An FY-only charge
  with no 9M in the group goes to Q4 (F's $9.4B 2025 impairment). The quarters inside a fiscal year never exceed the
  group's FY figure.
- The level test reads the TTM window of the same quarters as the newest quarter (PFE w 1 -> 0, ROIC 9.88% -> 9.06%,
  SELL kept).
- Seasonality is a strength s in [0, 1], not a switch; the bases and the level blend by s. A 0.25 pt change in an old
  quarter moves w by at most 0.09 (CMCSA, LYV, PEP, DRS; K5 up to 1).
- A ROIC at or below 0 lags a positive industry ROC (-0.5): Economics never rises as ROIC falls (HIMS Ec 0.25 -> 0).

# v9.0 build 2026-11-30a (engine copy rebuilt: round K5, K4 verifier V1-V6)
- One-off add-back per quarter = its share of the trailing year's add-back (the TTM rule on the
  year, allocated by each quarter's charge): GILD's TTM quarters now sum to the TTM's $7.75B and
  its Q2 2026 reads -38% (was -108%). A YTD or FY charge with no earlier YTD is attributed to its
  quarter(s) (ABBV's $847M 2025 impairment, spread by revenue).
- Trend weight w = max(w_trend, w_level) x clamp(newest margin / 1pt, 0, 1). The trend's base is
  max(year-ago, median of the 4 quarters before), so a one-off-depressed year-ago quarter buys no
  lift (HOG, BIIB). The level (newest - TTM) / (normal - TTM) lifts a firm whose clean quarter is
  already at its normal (GILD w 1: SELL -> HOLD, FV $107.54 unchanged). Seasonal filers (ELV, LYV)
  compare same quarter with same quarter only. UNH w 1 -> 0.04 (its Q3 2026 is at its TTM).
- Reverse DCF: a profitable firm's terminal margin shown is the FCFF DCF's target margin it runs on
  (ELV 4.2%, MU 27.5%, ORCL 36.8%), with no CAPPED/FLOORED flag; terminal_margin() feeds only the
  pre-profit reverse DCF and the young model.

# v9.0 build 2026-11-29e (engine copy rebuilt: round K4, K3 verifier N1-N4)
- Trend test: the newest quarter vs the same quarter a year earlier, both after the TTM's one-off
  add-back rule (a fiscal Q4 = FY - 9M; YTD-only quarters derived), as a weight:
  w = clamp(d / 2pt, 0, 1) x clamp(newest margin / 1pt, 0, 1); scored EBIT = TTM + w x (normal - TTM).
  A loss quarter never counts as up. ELV w 0 (d -0.16), UNH w 1 (d +2.01), GILD w 0 (clean 42.2% vs 43.0%).
- Kd coverage and WACC read the DCF's normal again (as K2): FV no longer moves with the trend weight
  (AMCX $78.76, MOH $566.22). Open: COST at -2% every quarter shows coverage 131x.
- Reverse DCF terminal margin = the DCF target's blend (one function), clamped to 5%..max(40%, 2x industry).
- No quarterly data (NVO, ASML, TSM): flag "ไม่มีข้อมูลรายไตรมาส ให้คะแนนจาก TTM".

# v9.0 build 2026-11-29d (engine copy rebuilt: round K3, K2 verifier F1-F4)
- One-off spike: add back the excess over 3x the 4-year median (from 0 at 3x, no jump);
  ROIC capital carries the add-back only as far as its EBIT does. GILD still at the 25% cap.
- Economics and Kd coverage read the DCF's normal margin only when the newest quarter is above
  the same quarter a year earlier, else the TTM: ELV HOLD, MELI HOLD / Accumulate; UNH keeps
  its rebound. The DCF and terminal ROIC keep the normal margin. roic_measured_pct is measured again.
- Thin-margin target blends industry (held to 10%) and own 5y median across an own median of
  3%-7%; the 5% switch is gone. No-equity fallback holds the industry margin to 10% (AXON
  EPS <= 0 no longer $107.92 on 33%).

# v9.0 build 2026-11-29c (engine copy rebuilt: round K2, one margin view)
- Kd coverage, terminal ROIC and scored ROIC read the DCF's own margin, not a trough TTM:
  AXON coverage 0.60x -> Kd 4.9%; GILD WACC 9.9% -> 8.1%; ABBV at a +2% TTM stays HOLD.
- A recurring one-off that spikes over 3x its 4-year median adds back only the excess
  (GILD acquired IPR&D 2026).
- A TTM loss is a standard-DCF dip only with revenue >= $50M and TTM margin >= -30%.
- Thin-margin target: own 5y median under 5% -> at least min(industry, 10%); monotone in
  today's margin (the 5% cliff is gone; AXON's target 33% -> 10%).
- No-equity fallback on the own normal margin, else the distress floor (NOT RATED).
- Peak cyclicals: consensus revenue for year 1 only (margin hold 2 years); MU import
  $851.92 -> $785.16. NOT RATED rows show no composite.

# v9.0 build 2026-11-29a (engine copy rebuilt: round K)
- A first peak whose fiscal year is not filed yet is cyclical on its TTM (rule c reads the
  TTM as a recovery): synthetic VFP $34.33 -> $6.28. APPS is the one cached filer that moves.
- BUY needs a fair value at or above the price (MoS >= 0); below, HOLD / Accumulate at most.
- A TTM operating loss alone no longer means young: the newest fiscal year must be a loss
  too (or no positive 5-year median). GILD: young $8.64 NOT RATED -> FCFF DCF $35.08.
- Cyclicals: Kd's interest coverage reads EBIT held to the peak line; the young-company path
  of a cyclical holds its margins to the same line; the consensus margin hold scales with
  the peak weight.

# v9.0 build 2026-11-28c (engine copy rebuilt: cyclical round 4, one fair value)
- One fair value for a cyclical at a peak: the DCF starts at today's margin held to 1.5x
  normal, and the card, scenarios, Monte Carlo, P, the MoS cap, the reverse DCF and the
  cross-checks all read it. MU 2026-11: FV $471 -> $440.32 (= Base), MoS -60.7%, HOLD.
- Returns on the same line: Economics' ROIC, terminal ROIC, CAP, moat and incremental ROIC.
  MU E_econ 5.0 -> 4.5, composite 3.78 -> 3.63.
- The firm-level cyclical class reads fiscal years only (the margin must have come back to
  normal after the drop); no step in value at the peak line.
- FV outlier flag: weak regressions and a young firm's PEG no longer count; 1.5x either way
  with two methods agreeing. Young Monte Carlo margin two-sided.

# v9.0 build 2026-11-28b (engine copy rebuilt: cyclical round 3, stepped MoS cap)
- A bigger peak never improves P, the composite or the rating: at a peak the Monte Carlo tops
  out at the Bull margin, P uses the Low bands over the FV, and P and the MoS cap read the DCF
  with today's margin held to 1.5x normal. MU 2026-11: FV $471 unchanged, P 2.25 -> 1.25,
  composite 4.08 -> 3.78, HOLD (peak-held FV $440, MoS -60.7%).
- MoS cap in two steps: below -25% at most HOLD / Accumulate, below -50% at most HOLD.
- Cyclical consensus years 1-2 only at a peak (TSLA NOT RATED again); through-cycle growth
  counts the real years between observations (TSLA 23.6%/yr 2018-25); no acquisition series
  is flagged.
- Bear <= Base <= Bull by construction: a case shifts growth only when that moves the value
  its way (faster growth is worth less when ROIC < WACC).
- Display flag when the primary FV is more than 40% from the median of the other methods.

# v9.0 build 2026-11-28a (engine copy rebuilt: cyclical round 2, MoS cap)
- Cyclical DCF on TODAY's revenue x normal margin (the log-linear trend left the fair value:
  its slope came from the peak year). Growth = through-cycle organic (acquisition years out),
  never above g_stable; consensus for years 1-2 only, at today's margin. Trend-revenue and
  average-EBIT values shown as Bear cross-checks. Monte Carlo spans the whole cycle at a peak
  margin. MU 2026-11: FV $284 -> $471 (verifier hand rebuild $470.86); HOLD.
- MoS below -50% caps the rating at HOLD.
- E88: a gain is placed by summed opex lines only when they reconcile the face (HXL FY2022).

# v9.0 build 2026-11-27a (engine copy rebuilt: cyclical normalization)
- A firm is CYCLICAL by its own last 5 fiscal years (revenue fall >= 15% with the margin falling,
  a loss < -2% or a 30-point range, today's margin > 1.5x its 10-year median >= 5%), on top of the
  industry list. Normal margin = 10-year median (min 7). At a revenue peak (> 1.25x trend) the DCF
  converges to the log-linear trend and grows at its slope; Bear / Bull = 25th / 75th percentile
  (Bear floor 2%); PEG / FVP on normalized EPS; no-consensus flag; cycle-turn reverse-DCF verdict.
  Stage 1.8 documents it. MU 2026-11: FV $2,769 -> $284.

# v9.0 — 2026-11-10 (one engine: the skill runs the portfolio-deep app's code)
- scripts/value.py runs pipeline.finish + the DEEP engine from scripts/app/, copied from the app
  by tools/build_skill.py. tests/test_skill_engine.py fails in CI when the copy is stale or when
  value.py and the app disagree on any valuation field (FCFF DCF, young DCF, excess return).
- Removed every v8.x formula script (wacc, roic, rd_capitalize, justified_peg, fcff_dcf,
  excess_return, young_company_dcf, reverse_dcf_terminal, earnings_quality, deep_metrics,
  deep_subscores, deep_score): each duplicated an engine function and had drifted from it.
- Brings in the app's P1/P2 rules: uncertainty rating -> MoS bands, implied return, moat-set
  DCF horizon, sector-level inputs from Damodaran's tables, DEEP vs action alignment.
- ERP is a run input (rf, erp, erp_as_of in input.json); no ERP figure is written in SKILL.md.
- examples/: standard firm, young firm, bank (illustrative numbers) — input shape + test fixtures.
- Stage 2 template reads the fields of `value.py --brief`; references/ are background, the engine wins.

# v8.4 — 2026-10-18 (parity with portfolio-app-v2 Damodaran rounds 1-3)
- Stage 1.8 rewritten: company-type router; FCFF DCF primary, excess return for financials.
- New scripts: fcff_dcf.py, excess_return.py (the app's own modules, with a CLI).
- wacc.py: --crp (country risk premium over the US); ERP default 4.20% (Oct 2026).
- justified_peg.py: forward P/E = trailing / (1+g) on forward EPS (round 1).
- deep_subscores.py: MoS = (FV − P)/FV; EQ "LOW QUALITY"/UNTESTED accepted; non-numeric inc. ROIC skipped.
- earnings_quality.py: SBC is a disclosure (no double count); UNTESTED when no test applies.
- reverse_dcf_terminal.py: no crash when terminal ROIC <= g; closed form labelled a cross-check.
- Weights unchanged: Demand .20 / Execution .20 / Economics .30 / Price .30 (same as the app).

# DEEP Framework — v7.3 → v8.0 Changelog

All changes are finance/Damodaran-fidelity fixes from the skill review (16 Jun 2026).
Grounded in Damodaran's NYU Stern data (implied ERP 4.23% Jan 2026; median US WACC 7.79%;
80% of US firms 5.26%–9.88%) and his young-company valuation framework.

## P0 — Correctness (fix first; affect every output)
- **True WACC.** `scripts/wacc.py` rewritten: `Rf+Beta×ERP` is cost of equity (Ke); WACC now weights
  after-tax cost of debt and E/(D+E), D/(D+E). New invariant: FCFF→WACC, FCFE→Ke.
- **EV bridge in reverse DCF.** `scripts/reverse_dcf_terminal.py` now anchors on Enterprise Value
  (mkt cap + debt − cash) instead of market cap — fixes distortion for cash-rich/levered firms.
- **Failure / survival probability for pre-profit.** New `scripts/young_company_dcf.py` + Stage 1.7:
  value/share = p_survival × going_concern + (1−p_survival) × distress. Never in the discount rate.

## P1 — Methodology fidelity
- **Live implied ERP** (default 4.23%) replaces the frozen 4.75% (Stage 0 Rule 5E; wacc.py default).
- **Forward intrinsic DCF (Stage 1.7)** gives pre-profit names an independent VALUE; Stage 1.6 reverse
  DCF demoted to a PRICING cross-check. Stage 1.8 routes pre-profit to 1.7 (value) + 1.6 (check).
- **Earnings-quality module** — new `scripts/earnings_quality.py` + Stage 0 Rule 6: cash conversion,
  accruals ratio, SBC% trend, AR-vs-revenue, deferred-revenue/billings. Caps the Execution score.
- **R&D capitalization** — new `scripts/rd_capitalize.py`: research asset → adjusted ROIC for tech/pharma.

## P2 — Refinements
- **Fundamental PEG** — `scripts/justified_peg.py` rewritten to a 2-stage P/E (payout, growth, Ke);
  old +0.25/−0.1 heuristic kept only as an optional sanity overlay.
- **Growth–reinvestment gate** — `g = reinvestment × ROIC` consistency check on locked growth.
- **Sales-to-capital reinvestment** — drives pre-profit reinvestment/burn in Stage 1.7.
- **Bottom-up beta default** — industry beta relevered to D/E; regression beta as cross-check.
- **Leading indicators** — RPO/backlog, deferred revenue/billings, NRR feed the Demand score (Stage 0 Rule 7).
- **Execution score** — quality/fundamental-trend based instead of "earnings-beat consistency".
- **Two-stage fade** + equity flows discounted at Ke in the 5Y Future Value Projection.

## Files
- Rewritten scripts: `wacc.py`, `reverse_dcf_terminal.py`, `justified_peg.py`
- New scripts: `young_company_dcf.py`, `earnings_quality.py`, `rd_capitalize.py`
- Unchanged scripts: `roic.py`, `deep_score.py`
- New reference: `references/stage1.7-young-company-dcf.md`
- Updated references: formulas-reference, stage0, stage1, stage1.5, stage1.6, stage1.8, stage2, stage3
- Updated: `SKILL.md` (v8.0, invariants 13–15)

## How to install
Replace your saved `ifa-stock-analysis` skill files with the contents of this folder via
Settings > Capabilities (skills are read-only at runtime, so they can't be hot-edited in a session).

---

# v8.0 → v8.1 Changelog (Bigdata integration + no-guess discipline)

Implements phases 4–6 of `BIGDATA-V8-INTEGRATION-PLAN.md`.

## Added
- **Stage 0.5 — Connector Data Pull** (`references/stage0.5-connector-data-pull.md`): Bigdata.com as the
  institutional data layer (verified to match SEC), one-call pull, cross-check vs SEC EDGAR, fallback chain.
- **Invariants 16–18 (No-Guess Guardrail):** (16) provenance tags + data-sources table on every number;
  (17) `⛔ MISSING` instead of inventing values; (18) no ad-hoc growth/assumptions — growth from consensus,
  assumptions labeled + sensitivity, arithmetic only in scripts.

## Changed
- **Stage 0 Rule 5 (growth lock → growth-from-consensus):** derive growth from the analyst-estimate PATH;
  for a scalar use the CAGR over the reliable window (#analysts ≥ 15), prefer revenue CAGR, cross-check EPS;
  fade per the consensus path; cap terminal g ≤ Rf. Replaces hand-picked round numbers.
- **Invariant 11** updated to reference the consensus-derived growth rule.
- **Stage 1.5 / 1.7:** Future Value and pre-profit revenue path now read the consensus per-FY path directly.
- **Stage 2 templates:** must render a provenance ("Data sources") table.
- **SKILL.md:** version v8.1, execution chain adds Stage 0.5, How-to-run step 2 = connector pull.

## Note on yfinance
- Tested as a cross-check source: blocked in this sandbox (proxy 403, Yahoo unreachable). Cross-check =
  Bigdata ↔ SEC EDGAR. Add yfinance only in environments where it can reach Yahoo.

---

# v8.1 → v8.2 Changelog (numeric DEEP rubric)

## Added
- **`scripts/deep_subscores.py`** — deterministic rubric turning raw metrics → 0-5 per pillar with a full
  audit breakdown (base + each adjustment shows its driving number). Removes the judgment step (inv. 18).
- **4 Damodaran/expert metrics (one per pillar):**
  - D — **organic growth** (M&A-intensity penalty)
  - Execution — **incremental ROIC** (ΔNOPAT/ΔIC vs WACC; value-destroying reinvestment penalized)
  - Economics — **5y spread trend** (durability of ROIC−WACC) + Economic Profit/EVA context
  - Price — **own-5y-multiple percentile** (re-rating / mean-reversion risk)

## Changed
- **`references/stage1-deep-scoring.md`** rewritten as a numeric rubric (thresholds per base + adjustments).
- **SKILL.md / README** → v8.2; Stage 1 now runs `deep_subscores.py` before `deep_score.py`.

## Validated (real data)
- NVDA → composite 4.75 (BUY); SNOW → 1.95 (SELL/AVOID). Both fully traceable from raw metrics.

## v8.2 addendum — `deep_metrics.py` (auto-computed rubric inputs)
- New `scripts/deep_metrics.py`: computes peer-median growth (from peer tearsheets), incremental ROIC,
  5y spread trend, margin trend, own-multiple percentile, organic acq-intensity — directly from Bigdata
  series. Removes the last manual-estimation step; full chain now data-derived & auditable.
- Validated NVDA: peer median 34.3% (AMD/AVGO/MRVL), incremental ROIC 76%, composite 4.75 (BUY) unchanged.

## v8.3 — Philosophy-2026 alignment (2026-07-10)
Source: *Investment Philosophies — The 2026 Edition* (Damodaran, 43-video playlist) + full-stack
code review of 2026-07-10. See `../Philosophy2026_Summary.md` and
`../Philosophy2026_CrossCheck_and_Updates.md` (repo root).

1. **Full-path reverse DCF (S19/S21)** — `reverse_dcf_terminal.py`: primary implied CAGR now solved
   by bisection over the WHOLE FCFF path (interim cash flows credited). Old terminal-only closed form
   assumed all of EV compounds into the year-H terminal value → implied CAGR overstated → verdicts
   skewed Aggressive/Exceptional. It remains as `implied_cagr_upper_pct` (labeled upper bound).
   Same fix mirrored in `portfolio-app-v2/domain/engine/deep_v82.py::reverse_dcf`.
2. **Stable-period exit P/E (S5/S19)** — FVP exit multiple = `payout_st×(1+g_st)/(Ke−g_st)`
   (`stable_exit_pe` in the app engine); "growth×100" (PEG=1) heuristic removed. Formulas-reference updated.
3. **ERP refresh** — 4.23% (Jan 2026) → **4.45% US** (Jul 2026; mature market 4.17%).
   `wacc.py` ERP_DEFAULT + `portfolio-app-v2/config.py` (SOURCE OF TRUTH) updated together.
4. **New invariants 19–20** — full-path reverse DCF mandatory; Stage 2 must show net-of-cost/tax MoS
   (S6) + active-vs-index humility disclaimer (S16/S35).
Validation: app suite `run_tests.py` → ALL TEST SUITES PASSED (incl. updated ERP locks); script
smoke test: implied 52.2% (full-path) vs 53.2% (upper bound) on the reference case.

### v8.3 addendum (2026-07-11) — P1/P2 completion pass
5. **NOL carryforward (P2-10)** — `young_company_dcf.py`: accumulated losses now shield the first
   profitable years from tax (`use_nol` default true, `nol_initial` optional). Full taxation from
   year-1-of-profit understated pre-profit values.
6. **Drift guard (P2-8)** — the app now ships `tests/test_skill_parity.py` which imports these
   scripts and asserts ERP default, two-stage PE, and full-path reverse DCF agree with the app
   engine. Formula drift between the two codebases now fails the app's test suite.
7. **Companion app changes** (portfolio-app-v2, same date): operating leases capitalized into
   IC+debt (S5), regression-beta cross-check (S4), historical VaR (S2/S4), pricing-asset cap 5%
   (S40-41), empirical bond duration override (S3), and a dashboard "Assumptions" form that
   persists monthly ERP / MARKET_PE to the store (Google-Drive mirrored) and applies them at
   call time (no restart).
