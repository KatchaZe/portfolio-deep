# Peer panel and moat trend: data contract (2026-11-16)

Display only. Nothing here may change a fair value, a DEEP pillar, the composite,
the recommendation, the DCF length, or the ADD gate. Invariant PP1 enforces this.

## Sources (no new vendor)
- Industry membership: Damodaran `indname.xls` (sources/damodaran_companies.py, cached).
- Industry revenue by year: SEC XBRL frames `Revenues`,
  `RevenueFromContractWithCustomerExcludingAssessedTax`, `SalesRevenueNet` and
  `RevenueFromContractWithCustomerIncludingAssessedTax`, USD, CY{year}, the largest per CIK
  (`load_revenue_frames`; R15). Five calendar years: frames_year(today) and the 4 before.
- Peer and target fundamentals: SEC companyfacts via the existing peer points
  (pipeline/peers.py), same one-time add-back as the target.
- Prices: existing T-1 close (Yahoo, then Stooq).
- FMP: 0 calls for this feature.

## Clocks (every number carries one)
- TTM: revenue, operating income, net income, EV/Sales, EV/EBIT, P/E.
- FY0 / FY3: each company's own latest fiscal year and the one three years before it,
  joined by DATE (never list position). Gross margin and the 3-year revenue CAGR use FY.
- CY: frames calendar years. A filer's fiscal year is mapped to the calendar year frames
  assign it; the frames year and the as-of date are both stored.
- No arithmetic between a TTM value and an FY value (domain/contracts.py clocks).

## PeerPanel (results[ticker]["peer_panel"])
{
  "as_of": "YYYY-MM-DD", "version": 1,
  "industry": str, "industry_basis": str,
  "table": {
    "rows": [{"symbol", "is_target": bool, "period_end", "fy0_end", "price_date",
              "revenue_ttm", "growth_fy", "cagr3_fy", "gross_margin_fy", "op_margin_ttm",
              "ev_sales", "ev_ebit", "pe", "rank3": {"scale","growth","margin"} (1..3 or null),
              "outlier": [metric names outside the IQR fence]}],
    "stats": {metric: {"n", "max", "p75", "median", "p25", "min"}},
    "target_vs_median": {metric: target - median (pp for ratios, x for multiples)}
  },
  "industry_share": {
    "group": "damodaran_industry_us_sec_filers",
    "years": [CY...oldest->newest],
    "n_members": int, "n_with_revenue": {CY: int},
    "target_share": {CY: float}, "top5_share": {CY: float}, "hhi": {CY: float},
    "share_change_pp": newest - 3 years earlier, on the matched set (R13),
    "top5_change_pp": same rule,
    "matched_n": int, "matched_share_then": float, "matched_share_now": float,
    "matched_top5_then": float, "matched_top5_now": float
  },
  "flags": [str]   # every missing input says why; nothing missing is silent
}
Share is "share of revenue among US SEC filers in the Damodaran industry", never market share.
Coverage below 70% of members with revenue in a year sets a flag and nulls that year's share.

## MoatTrend (results[ticker]["moat_trend"])
{
  "label": "improving" | "stable" | "eroding" | null,
  "n_signals": int,
  "signals": [{"name", "value", "direction": "+1|0|-1", "window": "FYa..FYb or CYa..CYb"}],
  "source_hints": [{"type": "intangible|scale|efficient_scale|cost_advantage",
                    "strength": "weak|moderate", "evidence": str,
                    "measures": [{"metric", "value", "period"}], "trend": +1|0|-1|null}],
  "watch": [Thai signal name, up to 3],
  "thresholds": "provisional",
  "flags": [str]
}
Signals:
- S1 spread_slope: Theil-Sen slope (median of pairwise slopes, E70) of ROIC - WACC over the contiguous FY window (trend._window),
  pp per year; direction by +/- SPREAD_SLOPE_PP.
- S2 share_change: matched_share_now / matched_share_then - 1 (R13), direction by +/- SHARE_REL.
- S3 gm_gap_change: (target GM FY0 - peer median GM FY0) - (same at FY3), direction by +/- GM_GAP_PP.
- S4 incremental_margin: (OI FY0 - OI FY3)/(Rev FY0 - Rev FY3) vs OI/Rev FY0; only when
  revenue grew at least 10% (R21); direction +1 when incremental > average + INC_PP, -1 when below - INC_PP.
Label: null when fewer than 2 signals; else sum of directions >= +2 improving,
<= -2 eroding, otherwise stable. A missing signal is never counted as 0.
Source hints are worded "consistent with", never as findings.

## Resolutions 2026-11-16 (binding for implementer and verifier)
R1 Units: ratios and shares are fractions; HHI on 0-1; fields ending `_pp` are percentage points (x100).
R2 op_margin_ttm and ev_ebit use the one-time add-back EBIT (same as the relative block); each row also stores `addback` (fraction of revenue) so GAAP is recoverable.
R3 stats exclude the target row; quantiles by linear interpolation (Python statistics.quantiles method="inclusive"); IQR fence 1.5x.
R4 rank3: scale = revenue_ttm, growth = cagr3_fy, margin = op_margin_ttm; terciles over peers plus target; 1 = top third.
R5 pe = market_cap / net_income_ttm, null when net income <= 0; EV as domain/relative.point (mcap + debt + leases - cash + minority interest).
R6 growth_fy = revenue FY0 / FY-1 - 1 (dated join).
R7 S2 value = share_change_pp / (100 x matched_share_then) (R13); null when that share is 0 or missing.
R8 S4 value = incremental margin - average margin FY0 (fraction).
R9 S3 peer median excludes the target; each peer uses its own FY0 and FY3.
R10 Each row stores `fy0_end` and `frames_cy`. CY assignment: SEC's own `frame` tag on the fact when present; else calendar year of (fy end - 180 days). Not "majority of days" (MSFT FY ending 2025-06-30 is CY2025 per SEC tags; ORCL FY ending 2025-05-31 is CY2024).
R11 Restatements: the latest filing with filed <= as_of wins.
R12 period_end = extract()'s latest_period_end, as the relative block already stores.

## Resolutions 2026-11-17 (independent cross-check findings)
R13 Share change on the matched set. target_share, top5_share and hhi per year stay on that
year's own filers (display). share_change_pp, top5_change_pp and S2 use the MATCHED set: the
members with positive frames revenue in BOTH the newest CY and the CY 3 years earlier.
matched_n = size of that set; matched_share_then / matched_share_now = the target's revenue over
the matched set's total in the older / newest year; matched_top5_then / matched_top5_now = the
five largest matched filers over the same totals. share_change_pp = (matched_share_now -
matched_share_then) x 100; top5_change_pp the same on the top5 pair. Null (both changes, and S2
absent) when either year fails its own 70% coverage rule, or when matched_n < 70% of the older
year's filers with revenue (flag names both counts). share_change_pp is also null when the target
is not in the matched set. When the matched set is smaller than either year's own set, a flag
names how many filers were left out. Reason: a filer missing from one year (ORCL's May fiscal
year is not yet in the newest CY) changes the denominator, not the target's position.
R14 rank3 terciles: rank = floor(3i/n) + 1, i the 0-based index of the row's value in the values
of peers plus target sorted descending (ties take the first index), n the count of rows with the
value; none under 3 values. S3 needs >= 3 peers with gross margin at both their FY0 and FY3
(the peer medians at FY0 and FY3 are over that same set); else S3 is absent with a flag.

## Resolutions 2026-11-17b (first live verifier run, fix round 2)
R15 Frames read the four revenue concepts above; a concept SEC has no frame for in a year (404)
is skipped, not a failed year; a cache written on another concept list is refreshed.
R16 Share group: the US-domiciled members of the Damodaran industry plus the US-listed members
domiciled elsewhere whose CIK is in SEC frames in one of the panel years (a 10-K filer in USD,
such as MELI; a 20-F filer never is). The flag says how many such members were counted.
R17 The panel's fiscal years come from `sec_edgar.panel_fy_series`: one value per year-end DATE
(two year ends in one calendar year both kept), revenue merged across the revenue ladder where a
filler concept agrees with the merged series within 2% on every shared year; the FY window is
contiguous when consecutive ends are 330-400 days apart (52/53-week years). Points and the target
keep `fy_hist`: up to five years of revenue and gross profit, newest first. Scored series are
unchanged.
R18 Rows store the EV legs: `total_debt`, `operating_leases`, `cash`, `minority_interest`,
`market_cap`. A managed-care peer (sources.industries.MANAGED_CARE) counts cash and equivalents
only, as the target does.
R19 The target row's period_end is its newest TTM quarter, else facts.fiscal_year (the TTM end
of a 20-F filer after the quarterly fallback and FX). When the target cannot form a row, the flag
carries relative.point's reason.

## Resolutions 2026-11-21 (display upgrades with the UI tab; thresholds stay provisional)
R20 Coverage denominator. A member reports in a CY when it has a revenue frame that year (any
value, 0 included) OR its CIK is in SEC's year-end balance-sheet frame us-gaap/Assets/USD/
CY{year}Q4I: it filed and booked no revenue (a pre-revenue biotech), so it counts at revenue
0. coverage = reporting members / members with a CIK; `n_covered` per CY stores the count,
`n_with_revenue` stays the positive-revenue count. Revenue 0 adds nothing to any share, top-5
or HHI; the matched set (R13) stays the positive-revenue filers. Assets frames are cached 30
days per year (sec_frames_assets_CY{year}.json); a failed year counts revenue filers only and
is named in the notes. Measured by tools/panel_probe (revenue/covered per CY).
R21 S4 needs revenue FY0 / FY3 - 1 >= 0.10; else absent with the flag "S4: revenue grew X% in
3 years (need ≥10%)". A near-zero revenue delta makes the ratio noise (ABBV 2026-11-20:
+0.2% gave -122.6 pp and a -1 vote). Non-positive revenue at either end: "S4: revenue not
positive at FY0 or FY3".
R22 Two more source hints, worded "consistent with":
  efficient_scale: newest-CY top5_share >= 0.80 AND |share_change_pp| <= 2 AND n_members <= 30
  -> weak; with top5_share >= 0.90 -> moderate. Any input null -> no hint.
  cost_advantage: op_margin_ttm - peer median op_margin_ttm >= 5pp AND gross_margin FY0 - peer
  median FY0 <= 2pp (>= 3 peers with each) -> moderate. Each gap is against its own clock's
  median; no TTM-FY arithmetic.
  UI labels: ขนาดตลาดที่พอดี (efficient scale), ความได้เปรียบด้านต้นทุน (cost advantage).
R23 Every hint carries `measures` (the numbers behind it; the UI writes the Thai sentence, the
English `evidence` stays for the data notes) and `trend`: intangible <- S3 direction, scale <-
S2 direction, efficient_scale <- top5_change_pp beyond +/-2pp, cost_advantage <- change in
the FY operating-margin gap to the peer median FY3 -> FY0 beyond +/-2pp (same >= 3 peers at
both years); null when the source is absent. moat_trend.watch: Thai names of up to 3
present signals nearest a band edge, distance = | |value| - band | / band.
R24 Source hints need excess returns (2026-11-21, lead's decision). A hint says where a moat
could come from, so it needs a moat to explain: moat_trend.build takes `spread_pct`, the current
ROIC - WACC in points that the card's Moat chip shows (key_metrics.spread_pct). Spread > 0 keeps
the hints of R22-R23 unchanged. Spread <= 0, null, NaN or not a number: source_hints is [] and
flags carries "hints: no excess return (ROIC − WACC ≤ 0)". Label, signals and watch are not
touched. The tab shows "ยังไม่มีกำไรส่วนเกิน (ROIC ≤ WACC) จึงไม่นับเป็นแหล่ง moat" in place of
the list. Rows stored before this rule keep their stored hints until the next refresh.

## Resolutions 2026-11-22 (same business; rules A, B, C approved by the user)
Damodaran industries mix business models, so a gross-margin (GM) comparison across them can
be meaningless. Measured on the live store 2026-11-22: UNH (SIC 6324) GM 88.7% against
insurer peers CI 21.8%, ELV 89.4%, CNC 7.3%, MOH 13.1%, and the old UNH intangible hint read
"76pp above the peer median" against distributors (MCK 5122). Healthcare Support Services
also holds distributors 5122, pharmacies 5912, labs 8071 and services 8090.
R25 SIC source and financial firms. One source for the target, every peer and the sub-group:
the "SIC Code" column of Damodaran's company list (`damodaran_indname.json`, the snapshot
that already sets industry membership; peer_panel.SIC_SOURCE = "damodaran_indname").
Reasons: it covers 4,779 of 4,784 US-listed rows offline, so the sub-group (R28) needs no
request per member; it is the same vintage as membership; the SEC submissions SIC carried
on stored peer points (`sic`) disagrees with it on 61 of 187 points (Damodaran rounds to
7370, 8000, 5960, 3840 where SEC has 7372, 5912, 7389, 3841), so mixing the two would match
or split firms by source. The point's `sic` stays for the relative block's SIC check and is
not read by the panel. Parsing (`sic4`): "6324", 6324, 6324.0, "06324" and " 6324 " are
"6324"; "100" is "0100"; None, "", "0", "0000", non-numeric and > 9999 are no code, and no
code never matches anything (a skip with a reason). A target Damodaran does not list in the
US (the ADRs ASML, NVO, TSM; SPCX) takes its code from his non-US rows when R29 finds a
unique match, else has no code: its GM comparison and sub-group are skipped.
Financial: SIC 6000-6799 (banks, credit, brokers, insurers, agents, REITs). A financial
target gets no GM number in the table (every row "—"), no GM median or rank, no S3 and no
GM-based hint (intangible, cost_advantage); a financial peer row of any target shows "—"
too. Reason (Thai, peer_panel.GM_NA_TH): "gross margin ไม่ใช่ตัวชี้วัดของธุรกิจนี้
(ธนาคาร/ประกัน/การเงิน SIC 6000–6799)". Insurers tag cost of revenue inconsistently (the
figures above), so GM is not a valid insurer metric.
R26 GM comparators (`peer_panel.gm_scope`). Every GM comparison (table median and
target_vs_median, the GM outlier fence, S3, the intangible and cost_advantage hints) uses
the peers whose 4-digit SIC equals the target's AND that have GM at every leg the
comparison reads (FY0 for the table and hints; FY0 and FY3 for S3), at least 3. Fewer than
3: the same 3-digit SIC, at least 3. Otherwise skipped with a Thai reason naming both
counts. Stored as `table.gm_compare` and `signals[S3].comparators`: {sic_source, sic,
applies, level 4|3|null, symbols, n, n4, n3, legs, reason}; each row carries `sic`,
`same_business`, `gm_comparator`, `gm_na`. Operating margin, growth, rank3 and the cost
hint's operating-margin half stay on the full peer set; the UI labels each set.
R27 Votes. moat_trend.votes = {possible, cast, not_applicable}: possible is 4 minus the
signals that do not apply to this business (S3 for a financial target), cast the signals
measured. The label rule is unchanged (sum of the cast votes >= +2 / <= -2, under 2 cast
no label); the tab shows "x จาก y" so a skipped S3 cannot pass for a stable one.
R28 Same-business sub-group (`industry_share.sub_group`, `peer_panel.sub_group`): the
members of the target's Damodaran industry (the full membership industry_share uses, R16
foreign rule included) with the target's 4-digit SIC. Share, top-5, HHI, the matched set,
coverage and calendar years follow R10, R13 and R20 exactly (it is industry_share on that
member list). `members`: one row per filer (share classes together) with its newest-CY
revenue and sub-group share (null when the year fails coverage) and `in_panel`. S2 uses
the sub-group when its matched_n >= 5 and it has the target's matched share
(`basis: "sub_group"`), else the full industry (`basis: "industry"`, `basis_reason` says
why). The scale hint's trend follows the full industry's own share change, the set its share
is measured on. The toggle "เฉพาะธุรกิจเดียวกัน (N ราย)" / "ทั้งกลุ่ม Damodaran" sits in the
share box heading (build 2026-11-22d) and drives the share charts and the panel rows together;
it starts on the same business when a sub-group exists. The share box draws each basis from
its `chart` block: a dumbbell (top 8 by newest-CY share, the target, "อื่น ๆ") over the matched
set, a 100% stacked area (the target, the newest CY's top 5 for every year, the rest), the
Top-5/HHI line, and every member with its yearly shares behind "ดูตารางตัวเลข" (CY frames
revenue, never in the TTM column: R1 clocks). Peer bands are hatched by rank (horizontal,
vertical, dots, diagonal, cross-hatch; others solid; the target solid accent) and the same
swatch marks the company in the legend, the dumbbell and the table. Display only: no new
request and no change to peer selection.
Membership is Damodaran's, not edited by hand. UNH's sub-group is ALHC, CI, CLOV, CNC, ELV,
HQY, HUM, MOH, UNH. HQY (HealthEquity) is an HSA administrator that Damodaran classifies 6324;
CVS (Aetna's parent) is 8000 in Damodaran's list (5912 in SEC submissions), so it is outside.

## Resolutions 2026-11-22b (fix round D1-D9; the user chose Damodaran's global list for ADRs)
R29 Home-listed targets. indname.xls ("By industry") lists every firm once, an ADR under its
home ticker (ENXTAM:ASML, CPSE:NOVO B, TWSE:2330). Its non-US-exchange rows go to their own
cache, damodaran_global_sic.json ([name, exchange:ticker, country, SIC, industry]; 43,359 rows,
43,287 with a SIC in the 2026 vintage), written by the same download as the US table and
never read for membership or industry_share. A target absent from the US rows gets its SIC
there by an automatic match (domain/global_sic.resolve): the profile's company name,
normalised (case, "&", parentheses, "." and "/" joined so N.V. = NV and A/S = AS, ADR words
dropped anywhere, legal-form words dropped from the end), EQUAL to exactly one row's
normalised name, whose country equals the profile country (ISO-2 mapped to Damodaran's
country name). Two hits, a country mismatch, no hit or no SIC is a skip with a Thai reason.
No substring, prefix or ticker matching: "Taiwan Semiconductor Co., Ltd." (TPEX:5425, also
3674, Taiwan) must not match TSMC, and the ticker text "BASML" must not match ASML. No
hand-written ADR map. The code is the target's only: its sub-group is still the US-filer
members of its Damodaran industry with that SIC (R28), so the target itself is not a member
(it files 20-F, outside SEC frames). panel.target_sic = {code, source, ticker, reason}, source
"damodaran_indname" or "Damodaran global: <exchange:ticker>", shown in the tab.
R30 Share-chart data (engine only, no UI yet): industry_share.chart and sub_group.chart =
{years, window [CY-3, CY], members[{cik, symbols, share [per CY, on that year's covered
filers, null when the year failed R20 or no revenue], revenue_now, matched (in the S2
window's R13 matched set; null when either year failed coverage), share_then, share_now,
change_pp (matched-set shares; null under the 70% matched rule)}], target_rank {rank by
newest-CY revenue among the n_members filers, null without revenue; of; cy}}. Top-5 and HHI
per year stay in top5_share / hhi.
R31 Display fixes. S2's basis_reason names the first rule that failed with its counts
(coverage of a year, the matched set, SUB_MIN_MATCHED). The sub-group's flags are panel
flags and show in its box. table.sub_stats holds the same-business view's medians (peer
rows with the target's SIC, at least 3 values, else null). Every count of filers says what
it counts (members vs those with revenue in both CYs). GM is hidden fail-closed in the
renderer: gm_compare.applies false, or any SIC the row knows (panel, sub-group, target_sic,
else the profile's SEC SIC, used only to hide) in 6000-6799, or a pre-R25 panel with no known
SIC; the drawer's 5-year strip drops its Gross margin row for a financial SIC. A financial
target shows one reason ("หุ้นนี้เป็นธุรกิจการเงิน/ประกัน จึงไม่เทียบ GM"); a financial row of
a non-financial target shows its own reason, visibly. Stored reasons stay English and render
in Thai through card_peer.js PP_TH (tests/test_peer_panel_th.py fails on an unmapped one).

## Resolutions 2026-11-22c (share-data fix; independent share audit D1-D4)
R32 Share-class tickers. A member resolves by its ticker as written (pipeline.cik.resolve_cik)
first. A dotted Damodaran ticker (BRK.A) is then tried as SEC spells classes: BASE-CLASS,
BASECLASS, every BASE-* ticker, and the bare BASE. All spellings found must give ONE CIK;
two CIKs is a skip with a Thai reason. A CIK found only through the bare BASE also needs
SEC's title to equal the Damodaran name after normalisation (QVCG.A -> QVCG). Share classes
are one filer: industry_share counts CIKs, never tickers.
R33 Name fallback. A member still without a CIK is matched by its Damodaran company name
(damodaran_us_names.json, from the same indname.xls download) to the SEC frames entity names
of the panel years: domain/member_cik.sec_normalise (global_sic.normalise, R29, after SEC's
"/DE" state suffix) must be EQUAL for exactly one CIK, and that CIK must have revenue in a
panel year. No prefix, substring or fuzzy match and no hand-written map. Anything else is
unresolved with a Thai reason; the flag "หา CIK ไม่ได้ N ราย (ไม่นับ): ..." names them. The
relative model's peer sizing (Universe.candidates) still resolves by exact ticker (PP1).
R34 IFRS. ifrs-full Revenue frames in USD count for a filer with no us-gaap revenue value.
IFRS frames in IFRS_OTHER_CURRENCIES are read only to name such members ("รายงาน IFRS สกุล X
ไม่นับ N ราย"); they are never converted or counted. Calls per frames year: 4 us-gaap + 1
IFRS USD + 18 currencies, through sec_edgar's throttle (0.15 s), cached 30 days; the panel
reads one year before its first (R36), so a refresh is 6 x 23 = 138 calls a month, up from 20.
A failed IFRS call costs the IFRS part of that year only (noted).
R35 Revenue concept. Per filer-year, among the us-gaap concepts (ifrs-full only without one):
keep the concepts whose frame value comes from the newest accession year (the filing the
company still reports that year in); drop a value 1000x or 1e6x another kept value (note
unit_1000x); take Revenues, else RevenueFromContract excl. tax, incl. tax, SalesRevenueNet;
Revenues gives way to a contract-revenue concept of the same filing that exceeds it by more
than 10% (a component line: BLK, GIS, BNSF; note revenues_component). A pick other than
Revenues while Revenues was filed only in an older filing notes revenues_older_filing. Never
the largest across filings. Measured on the cached frames: NVDA, ABT, MDT, the nine SIC 6324
insurers (total revenue incl. investment income) and MELI keep every year's value; TMDX CY2021
becomes $30.262M. The legacy largest-concept value stays in the cache as rev for peer sizing.
R36 June years. A fiscal year ending within 7 days of June 30 counts in the calendar year it
ends in, the year SEC gives a June-30 year (MSFT, RMD); frames are rebucketed on load
(frames_revenue.rebucket) and peer_panel.frames_cy applies the same rule before SEC's tag.
SYNA's FY ending 2025-06-28 is CY2025 beside RMD's ending 2025-06-30.
R37 Scope. sub_group.scope_note says the group is Damodaran's SIC group and that same-business
firms filed under another SIC are not counted. The UI shows it; no hand-written exclusions.
R38 Denominator report. industry_share and sub_group store members_unresolved, unresolved
[[ticker, reason]], coverage_incl_unresolved per CY (covered over members plus unresolved),
members_ifrs_other [[currency, n]], revenue_notes {CY: [[cik, note]]} and dropped_weight
(null: no revenue is known for a member without a CIK, and non-USD revenue is not converted).
The 70% coverage rule (R20) is unchanged and still reads coverage.

## Resolution 2026-11-22f (S1 window)
R39 S1 is today's trend. spread_slope reads the newest contiguous ROIC run (E3) and is absent
when that run ends more than one fiscal year (over 400 days) before the newest fiscal year with
operating income, with the flag "S1: ROIC ends FY<a>, <n> fiscal years before the latest FY<b>".
TMDX's invested capital stops at FY2022 (its debt moved from LongTermDebtNoncurrent to
ConvertibleDebtNoncurrent in FY2023 and _ic_components requires the first tag every year),
so S1 read FY2019..FY2022 beside S3 and S4 on FY2022..FY2025. Display only (PP1).

## Resolutions 2026-11-23 (roic-convert-excise)
R40 No-revenue members. A member industry_share counts (it has a CIK) with no positive revenue
in any panel year is listed in no_revenue [[tickers, cik, Thai reason]] and counted in a flag
per reason ("ไม่มีรายได้ใน SEC frames <n> ราย (...): <reason>"). Reasons: a balance sheet with
revenue 0 (R20); no us-gaap revenue and the run could not read IFRS frames (the years named,
from the frames cache's ifrs_note); no revenue under either taxonomy. A non-USD IFRS member is
named by its R34 flag instead. GFS (20-F, IFRS, USD) on an offline cache with no IFRS frames
is the case that had no reason. Display only (PP1).
R41 Net revenue. The industry share counts revenue net of excise for every filer. The frames
fetch also reads us-gaap ExciseAndSalesTaxes per year (evidence only, never sized on; the cache
stores excise_read). When the chosen value minus another revenue value of the same filer-year
equals the filer's excise for that period end (within 1% of the larger), the smaller value is the
revenue: note excise_tags_swapped when the gross sits under ...ExcludingAssessedTax and the net
under ...IncludingAssessedTax (Molson Coors), flagged "แท็ก SEC สลับกัน ใช้ค่ารายได้สุทธิที่ต่ำกว่า
<n> ราย (<tickers>)"; else excise_net. No excise tag: no change (Xylem's two revenue values differ
by 4% with no excise). A cache without excise_read is refreshed, and while it is the only copy
the panel notes that net revenue was not applied. Display only (PP1).
R42 Debt (SEC extract; scored, outside the panel). total_debt, total_debt_prior and every
ic_components_dated year read one balance-sheet date through sec_edgar.debt_on: the combined
total (unless it exceeds the lines below by the unamortized discount filed on the date: then
it is the principal and the lines are the carrying amount, E67), else noncurrent + (DebtCurrent |
current maturities + short-term borrowings), else LongTermDebt as the total (when the filer's
own dates show LongTermDebt = noncurrent + current) or as the noncurrent line, plus finance
leases unless a ...CapitalLeaseObligations concept is among the lines read or the filer's
filing says its leases sit inside its debt lines (FIN_LEASE_IN_DEBT, each entry cited: HCA,
AVGO; an equal lease-inclusive twin is no evidence, ASML). Each bucket takes the first total
filed on the date, else the sum of its disjoint parts: never a total and its own part, never
one concept carried across years, never a total below one of its parts. A fiscal-year-end
date reads the annual report over a 10-Q comparative (E68).
Debt-free and untagged (one rule for total_debt, total_debt_prior and IC, S5): a date with no
borrowing line is debt 0 (or its finance leases, which are debt) when a balance sheet is filed
for it; it is unread (IC year left out, total_debt None) when interest payable is filed, or a
debt concept the tree does not read, or a debt concept outside a periodic report, at a filer
the tree reads elsewhere (E65, E66). No balance sheet for the date: a filing gap, left out.
S1 then reads TMDX's FY2021..FY2025 ROIC run (R39's guard no longer fires for it).

## Resolutions 2026-11-24 (roic-convert-excise, fix round 4)
R43 Incremental-ROIC window (scored, E_exec). ΔNOPAT/ΔIC is measured over the newest contiguous
run of at most 5 year-ends, starting at the first year with positive NOPAT inside it
(trend.incremental_window). A loss year at the start is trimmed, not a reason to skip: a
turnaround is no return on new capital, but the capital added after the first profitable year
still is. Minimum span INC_MIN_YEARS = 2 year-ends (one year of new capital, the minimum the
measure always had); below it the measure is skipped with a Thai reason and no 1-year proxy.
The 5% capital-change guard is unchanged. The dashboard's ROIC strip uses the same window (E71).
R44 Unread debt evidence (scored, SEC extract; amends R42's "debt concept the tree does not read").
UNREAD_DEBT is the documented list of debt tags that are evidence, never a value: LineOfCredit,
OtherLongTermDebt, NotesPayable, LoansPayable, the related-party notes, the IFRS borrowings,
DebtInstrumentCarryingAmount, DebtInstrumentFaceAmount, LongTermDebtFairValue, SecuredDebt,
UnsecuredDebt, LinesOfCreditCurrent. A balance-sheet date where one is filed non-zero and no
borrowing line is read (debt 0 or finance leases only) is unread at a filer the tree reads
elsewhere: total_debt / total_debt_prior None, the IC year left out, and xbrl_flags carries
"หนี้สินรวม ณ <date> ไม่ทราบ: <reason>". Option (a), reading DebtInstrumentCarryingAmount as the
value, was considered and not adopted: companyfacts carries no dimensions, so a filed figure
cannot be shown to be the total rather than one instrument, and Cinemark's equals the sum of
its principal maturities (E72).
R45 LongTermDebt relation per kind of report (scored, SEC extract; amends R42). Whether LongTermDebt is the total or the
noncurrent line is learnt separately from the filer's annual reports and from its other periodic reports, and each date is
read with the relation of the kind of report its LongTermDebt value came from (year-ends prefer the annual report, E68).
A filer may tag the concept differently in its 10-K and its 10-Qs; Biogen does (E73).
R46 Do-not-zero evidence (scored, SEC extract; amends R42 and R44). A balance-sheet date is debt-free only when
the liabilities side is filed (LiabilitiesAndStockholdersEquity, Liabilities or EquityAndLiabilities; Assets alone is
not a balance sheet) and nothing on the record shows debt there. A borrowing line counts as read only when filed
non-zero. A non-zero UNREAD_DEBT balance on the date makes the date unread even beside lines filed at 0. With no
debt concept filed at all, finance-lease interest in the fiscal year ending on the date makes it unread. A flow
(interest) never overrides a debt line the filer itself files at 0 on the date; interest expense in general stays
no sign (revolvers drawn and repaid in the year). Unread dates are left out of IC with the Thai reason (E74).
R47 Incremental-ROIC minimum span (scored, E_exec; amends R43). INC_MIN_YEARS = 3 year-ends, counted after the
loss-year trim: two years of new capital. One increment cannot separate the return on that year's capital from
earlier capital reaching scale (TMDX FY2024-25: 58.6% on 96M added, mostly earned by the 357M added FY2022-24),
nor credit capital added late in the year (HIMS FY2025: +760M, 4.5%). Below the minimum the measure is skipped
(no bonus, no penalty, no 1-year proxy), the existing rule for a refused window. The 2-year-end minimum of R43
was the old measure's floor, not a choice on evidence; 3 was compared on AXON (4 year-ends, unchanged), HIMS
and TMDX (2 year-ends, skipped) before adoption (E75).
Considered, not adopted (2026-11-24): leaving young years out of ROIC normalisation (proposed in round 3 for TMDX).
The proposal dropped a year from the 5-year normalisation median when its invested capital was below 10-25% of the
latest year's. Not adopted, for two reasons. (1) 25% is too wide: it also drops MELI FY2021-23 (IC 0.17 / 0.24 /
0.16 of latest) and NVDA FY2022-24 (0.14 / 0.17 / 0.23), fast-growing mature firms whose history is valid
evidence, and through NORMALIZE_MIN_YEARS (4) it would switch their damping off. (2) At 10%, the only variant that
spares them, trimming leading years and keeping the damping on the years left gives TMDX the same result as today
(median over FY2023-25 7.4% vs latest 17.3% gives factor 0.43, floored at 0.6, the factor already applied; E_econ
stays 0). TMDX's lift in the proposal came only from the 4-year gate turning damping off, not from a better median.
Damodaran's case that history says little about a young firm argues against an undamped ROIC from one year above
WACC, not for one. Source: independent verifier report v_r3 (h), 2026-11-23.

## Resolution 2026-11-24b (IFRS members from companyfacts; amends R34 and R40)
R48 IFRS members. SEC's frames API serves no ifrs-full frames from CY2022, so the R34 frames read finds no IFRS
filer after CY2021. A member (US or foreign) with a CIK that no frame holds in any panel year, neither a revenue row
nor a us-gaap Assets balance sheet, is an IFRS candidate: its own companyfacts are read once
(damodaran_companies.load_ifrs_member_revenue: one request per filer, the derived rows cached FRAMES_TTL_DAYS in
sec_ifrs_member_revenue.json, a failed request not cached), and frames_revenue.cy_rows_from_facts reads the
ifrs-full Revenue facts that carry SEC's CY#### frame tag, in USD, through the same choose + rebucket as the frames
(R35, R36). It is the one function for this reading: tools/scout_fetch (branch scout-fetch) keeps a copy that must be replaced by an import when it rebases. A USD filer's rows fill the
years the frames have none for it and it counts like any member; a filer whose ifrs-full Revenue is in another
currency joins ifrs_other and is named by the R34 flag (never converted, never counted); a filer with no ifrs-full
Revenue keeps its R40 reason; a failed request gives the reason "อ่าน companyfacts ของ SEC ไม่ได้". Cost: one
companyfacts request per candidate per 30 days (52 over the 25 holdings' industries on a cold refresh, 0 while
cached). A Universe built from parts reads the cache file's content (tools/panel_probe --offline) and fetches
nothing. Display only (PP1). E76.

## Resolutions 2026-11-27 (cyclical-norm; design approved by the user; scored)
R49 Firm-level cyclical. A firm outside CYCLICAL_INDUSTRIES is CYCLICAL (Cycle.basis "firm") when, on its own
newest CYCLE_LOOKBACK_YEARS = 5 fiscal years (one-time add-backs applied), all three hold: (a) revenue fell
>= CYCLE_REVENUE_DROP = 15% year on year with the margin falling the same year; (b) a margin below
CYCLE_LOSS_MARGIN = -2%, or a margin range above CYCLE_MARGIN_RANGE = 30 points; (c) today's margin is above
CYCLE_PEAK_MARGIN_X = 1.5x the cyclical normal margin, which must itself reach CYCLE_MIN_NORMAL_MARGIN = 5%.
The Thai reason names the fall, its year, today's and the normal margin. Semiconductor stays off the industry
list: NVDA, TMDX, HIMS, RKLB fail (a). The constants live in domain/company_type.py; Ref quotes them. E83, E87.
R50 Normal margin. The median of up to NORMAL_YEARS = 10 fiscal years, at least NORMAL_MIN_YEARS = 7; with 5-6
the median is used and flagged short_window; under 5 the firm is not normalized. The DCF margin reaches it in 3
years. E84.
R51 (superseded by R58-R61, 2026-11-28) Normalized revenue and growth (Damodaran: value a cyclical on a normalized base year, not the peak). The
log-linear least-squares trend through the same fiscal-year revenues gives the trend revenue at the latest
year and its slope. Latest revenue above PEAK_REVENUE_RATIO = 1.25x trend is a peak: the DCF's revenue converges
to the trend over 3 years, then grows at the slope (the through-cycle growth, never the trough-to-peak CAGR).
Assumption, stated in the flag and the drawer: the cycle reverts; no capital is released on the way down.
Consensus, when present (Stage 0 rule 6), overrides the trend path and the flag says so. E84.
R52 Cyclical Bear / Bull. Margins = the 25th / 75th percentile of the R50 window (Bear <= today's margin,
floored at BEAR_CYCLE_FLOOR = 2% so the Bear stays a going concern). The half-model-margin floor applies to
non-cyclicals only. Why the quartile and not the trough: a trough held for ever values a firm as if every
year were its worst; the lower quartile is the low part of the cycle persisting. E85.
R53 No consensus. key_metrics.no_consensus is true and a flag starts "ไม่มี consensus รองรับ" whenever the
DCF's growth basis is not consensus; the card shows the chip. E86.
R54 Cycle-turn verdict. For a cyclical the reverse DCF also solves the margin the price pays for on TODAY's
revenue at the trend growth; when it is below today's margin / CYCLE_PRICED_DOWN_X = 1.5 the verdict reads
"ตลาดตั้งราคาว่ารอบกำลังจะลง" instead of Plausible. PEG / FVP run on EPS x (normal margin x trend revenue) /
(today's margin x today's revenue); the relative target uses the same normalized point. E86.
R55 Display. The drawer's valuation tab shows the classification and its reason, the normal margin and its
window, the trend revenue and peak ratio, and the Bear basis (percentile, floor). Ref entries "cycle" and
"no-consensus" read the constants from code.
R56 Gain placement without a total-opex line (amends E79). Gross profit minus SG&A (or its two parts) and R&D, then
each further line of OPEX_LINES cumulatively; a residual against reported operating income within GAIN_TOL of a
tagged gain places it inside EBIT. Only when neither OperatingExpenses nor CostsAndExpenses is filed. E88.
R57 Scout job. POST /api/scout/run with no industry continues an interrupted queue, else 422. The job thread and
scout_fetch's workers are refused by sources.fmp (by thread name). E89, E90.

## Resolutions 2026-11-28 (cyclical-norm round 2; user decisions after the verifier's review; scored)
R58 Cyclical base (amends R51, R54). The FCFF DCF of a cyclical starts at TODAY's revenue; the margin reverts
from today's to the R50 normal margin over 3 years (Damodaran, normearn.htm: average margin x current revenue).
PEAK_REVENUE_RATIO and the trend-revenue convergence are retired from every primary number (DCF, PEG / FVP EPS
factor = normal margin / today's margin, relative target = normal margin on today's revenue). Why: the
log-linear trend's slope is set largely by the newest year, the one being tested (MU 2.4%/yr ex-peak, 11.4%/yr
with it), so the fair value rested on a window choice ($145-$411). E92.
R59 Cyclical growth. cycle_growth = min(through-cycle organic growth, g_stable), clamped at -5%. Through-cycle
organic = the geometric mean of year-on-year revenue growth over the cycle window (up to NORMAL_YEARS fiscal
years), leaving out acquisition years by the one shared rule (_organic_years: M&A > 10% of the prior year's
revenue). The recent rate is a phase of the cycle; above the stable rate needs an analyst to say the cycle
changed (R60). E92, E94.
R60 Cyclical consensus. Consensus covers at most CYCLE_CONSENSUS_YEARS = 2 years, at today's margin
(fcff_dcf margin_hold); then the margin reverts over 3 years and growth is cycle_growth. The DCF basis is
"consensus" (no badge, no P cap). Flag "consensus ถึงปีที่ 2 แล้วกลับสู่ค่าปกติของรอบ". E93.
R61 Bear cross-checks. scenarios.cycle_checks lists, never in the FV or the range: trend_revenue (revenue converges
over 3 years to the log-linear trend at the TTM date, then grows at its slope) and average_ebit (the window's
average EBIT as a constant margin on the trend revenue, growing at the slope). The drawer's cycle box shows both
with their distance to price. E92.
R62 Uncertainty at a peak. When today's margin is above CYCLE_PEAK_MARGIN_X x normal, the story Monte Carlo's margin
spans the window's lowest year (floored at BEAR_CYCLE_FLOOR) to its highest year or today's; Bear / Bull stay the
quartiles (R52). The drawer says so. E97.
R63 (superseded by R66) MoS cap. recommendation(composite, mos): MoS = (FV - price) / FV below MOS_HOLD_CAP = -50% caps BUY and HOLD /
Accumulate at HOLD; SELL / AVOID and HOLD are unchanged; NOT RATED still applies after it. Flag "MoS ต่ำกว่า −50%
จำกัดคำแนะนำไม่เกิน HOLD". Ref entry "rating" quotes it. E95.
R64 Gain placement, face lines (amends R56). SG&A + R&D residual within GAIN_TOL places a gain; a sum with any
further OPEX_LINES line must reconcile within FACE_TOL = 1% of the gain; a filed other-operating-income line that
reconciles the face places the gain only when it holds it, alone or net of a filed restructuring charge. E96.

## Resolutions 2026-11-28b (cyclical-norm round 3; verifier C1/J1/J2 and minors; scored)
R65 A peak never improves the score (amends R62). At a peak (today's margin > CYCLE_PEAK_MARGIN_X x normal):
the story Monte Carlo's margin runs from the window's floored trough to the Bull margin (BULL_PERCENTILE), never
today's; over the FV (MoS < 0) the Price pillar uses the Low bands whatever the measured uncertainty; P and the
MoS cap (R66) read the FCFF DCF with today's margin held to the peak line before it reverts
(key_metrics.peak_scored_fv, mos_scored_pct). The displayed FV, MoS, range and uncertainty are unchanged. Test:
today's operating income x0.75 / 1.0 / 1.15 / 1.5 at a fixed price never raises P, the composite or the rating. E98.
R66 Stepped MoS cap (supersedes R63). MOS_CAP_ACCUMULATE = -25% caps at HOLD / Accumulate, MOS_CAP_HOLD = -50% caps
at HOLD; a cap never lifts; NOT RATED still applies after it. Flag "MoS ต่ำกว่า −25% จำกัดคำแนะนำไม่เกิน HOLD /
Accumulate" or "MoS ต่ำกว่า −50% จำกัดคำแนะนำไม่เกิน HOLD", then the MoS to one decimal, never rounded across
the line. E99.
R67 Cyclical consensus at a peak only (amends R60). The 2-year consensus rule and margin_hold apply only when the
cyclical is at a peak; otherwise its consensus path is read as any firm's. E100.
R68 Through-cycle span (amends R59). Growth between two observations is annualized over the real years between them,
and the geometric mean is weighted by span. A cycle cross-check above the FV is labelled "ค่าเทียบรอบวัฏจักร", not
Bear (amends R61). E101.
R69 Acquisition data. Through-cycle growth names a missing acquisition series: "ไม่มีข้อมูลการซื้อกิจการ — growth
อาจรวม M&A". The series comes from companyfacts (ACQUISITION_TAGS); the scout's SEC part does not carry it. E102.
R70 Scenario ordering (amends R52). Bear margin = min(model, lower quartile or the firm's own low), Bull margin =
max(model, upper quartile or high); each case takes the shifted growth (Bear down, Bull up) only when that moves the
value its way, otherwise Base growth; reinvestment and WACC are Base's. Bear <= Base <= Bull. E103.
R71 FV outlier flag (display only). |FV / median(other methods) - 1| > FV_OUTLIER_GAP = 40% with at least 2 of PEG,
FV/P, relative (regression, else peer median) and the cycle checks: flag "ค่าหลักต่างจากวิธีเทียบอื่นมาก
ตรวจสมมติฐาน" and a badge by the Fair Value. Changes no number. E104.

## Resolutions 2026-11-28c (cyclical-norm round 4; verifier v_cyc3 J1-J4, m1-m4; scored)
R72 One fair value at a peak (supersedes the peak-held FV in R65). A cyclical's FCFF DCF starts at
min(today's margin, peak_line = CYCLE_PEAK_MARGIN_X x normal) plus the lease add-back; the card FV, Bear / Base /
Bull, the Monte Carlo, P, the MoS cap, the reverse DCF and the cross-checks all read it. The scenarios' unadjusted
margin is that start minus the lease add-back. key_metrics.cycle carries peak_line_pct and start_margin_pct;
priced_in.margin_now_pct stays today's measured margin. E105.
R73 Returns on the capped margin. For a cyclical, every ROIC level or spread (terminal ROIC, Economics' spread, CAP,
moat class, incremental ROIC, the ROIC trend) is measured on operating income held to the peak line, year by year.
Below the line nothing changes. E106.
R74 Cyclical class off today's margin (amends R58; supersedes R67 and R65's at-peak gates). Firm-level: (a) a >= 15% revenue fall with
the margin falling the same year, (b) a loss below -2% or a range above 30 points, (c) a later fiscal year back at
or above the normal margin, all on fiscal years, normal >= 5%. Today's margin decides only whether the start is
capped. The E93 two-year consensus path applies in proportion peak_weight = (start - normal) / (line - normal)
clamped to [0, 1]; the margin hold applies when the start is above the target; every cyclical's MC runs from its
floored trough to its Bull margin; P uses the firm's own uncertainty bands (R65's Low bands retired). Test: OI
x0.30..x2.00 has no FV step > 5%, and P, composite and rating never rise on a step into or above the line. E107.
R75 FV outlier flag (supersedes R71). Methods: PEG and FV/P (not for a young-company primary), relative (not when
model.weak or loo_median_err > FV_OUTLIER_MAX_LOO = 0.40), cycle checks; >= FV_OUTLIER_MIN_METHODS = 2 left; flag
when |ln(FV / median)| > ln(FV_OUTLIER_RATIO = 1.5) and >= 2 methods lie beyond 1.5x on the same side. E108.
R76 Young Monte Carlo and the rating gate. The young story MC's margin runs from at most model - sampled span to at
least model + sampled span (young_dcf MC_MARGIN_SPAN_*). A FCFF or young anchor whose uncertainty is Unrated (no
scenarios) is NOT RATED. E109.

## Resolutions 2026-11-29a (round K; verifier v_cyc4 K1, K2, m1-m6; scored)
R77 First peak on the TTM (amends R74). Rule (c) passes when a later fiscal year OR today's TTM margin is at or above
the normal margin. The TTM plays no other part in the class. E110.
R78 BUY needs MoS >= 0 (amends R66). MOS_CAPS = ((-0.50, HOLD), (-0.25, HOLD / Accumulate), (0.0, HOLD /
Accumulate)): MoS below 0 caps at HOLD / Accumulate. Lines strictly rise and ceilings never fall. E111.
R79 Young needs a loss year (amends the router). YOUNG when TTM operating income <= 0 AND (the newest fiscal year's
margin <= 0, or no fiscal year, or own 5-year median <= 0 / fewer than 3 years). Otherwise STANDARD: the FCFF DCF
starts at today's margin and reverts to the own 5-year median. The anchor's earnings-path / young fallback when
the DCF has no equity value is unchanged. E112.
R80 Cyclical cost of debt and young path (amends R72-R73). The synthetic rating's interest coverage reads EBIT held
to the peak line. A cyclical valued by the young-company model has today's and the target margin held to the peak
line (failure risk and distress floor kept). E113, E114.
R81 Consensus hold scaled (amends R74). margin_hold = peak_weight x min(consensus years, 2), fractional. E115.
R82 Documented, not changed (m6): with no consensus P is capped at 3.0 and High uncertainty reads MoS in [-15%, +15%]
as 3, so MU's P is 3.0 from MoS +52% to -12%; the MoS 0 cap (R78) now stops BUY inside that flat stretch. Along the
margin axis (price fixed) P can dip where the uncertainty band narrows (MUC 3.25 -> 2.25 -> 3.25); for a fixed
band P is non-increasing in price, and the +-50% sweep finds 0 rises.

R83 Consensus order (2026-11-29): FMP analyst-estimates, then the consensus import file (consensus_import.json in the
store's Drive folder, docs/consensus_import_schema.md), then Yahoo, Alpha Vantage and last-good. The file fills a ticker
only when FMP is refused or empty, and only when fresh (<= 7 days), explicitly unitised and aligned with the 10-K year.
When both answer, a fiscal year's revenue, EBIT or EPS more than DISAGREE_PCT (5%) apart is one flag per ticker and a
card badge; FMP's numbers stay. facts.consensus_sources records the chosen source, per-field sources and refusals.

R84 One margin view (2026-11-29, E119). The synthetic rating's coverage, both WACCs, the ROIC the valuation uses and
the ROIC Economics scores read valuation_oi: the DCF's start margin (a cyclical's at most its peak line) or, when the
DCF reverts upward, its target margin, times today's revenue (no lease add-back on either side). NOPAT for EPS,
reinvestment and FCFF stays as measured. key_metrics.kd_coverage_x shows the coverage read.

R85 Recurring one-off spikes (E120). A restructuring or acquired IPR&D series that recurs (R-rule 3 of 4 years > 1%)
is an operating cost at its run-rate: its median share of revenue over the newest 4 fiscal years. TTM or a fiscal
year above SPIKE_MULTIPLE (3.0) x that run-rate adds back the excess only, inside MAX_ADDBACK_SHARE (25%).

R86 Router guards (E121). A TTM operating loss is valued by the standard DCF (E112) only with TTM revenue >=
STANDARD_MIN_REVENUE ($50M) and TTM margin >= STANDARD_MIN_TTM_MARGIN (-30%); otherwise young.

R87 Thin-margin target (E122, replaces the 5% switch). stage_floor = min(industry margin, STAGE_MARGIN_END 10%) for a
firm whose own 5-year median margin is under 5% or missing; target = max(today's margin held to 2x industry,
stage_floor, own 5-year median). Non-decreasing and continuous in today's margin. terminal_margin reads the same
floor. EBIT == 0 is coverage 0x.

R88 No-equity fallback (E123). An operating firm whose FCFF DCF has no equity and whose EPS is not positive is valued
by the young model at max(own normal margin, industry margin); no equity above net debt there = the distress floor,
NOT RATED.

R89 Peak consensus (E124, amends R74/R81, user decision option ก). At the peak line the revenue path takes
CYCLE_CONSENSUS_REVENUE_YEARS (1) consensus year, then the through-cycle rate, blended by the peak weight; the margin
hold stays peak_weight x min(consensus years, 2). Above its normal a cyclical with consensus is valued at no less than
its normal margin with the full consensus path (sources.cycle.normal_floor).

R90 NOT RATED composite (E125, amends B1). A NOT RATED row carries no composite and no stars; D, E, E and P stay.

## Resolutions 2026-11-29c (round K3; K2 verifier F1-F4; user decisions; scored)

R91 Spike add-back (E126, amends R85). A recurring restructuring or acquired IPR&D series adds back
max(0, TTM - SPIKE_MULTIPLE x its 4-year median share x revenue), the same per fiscal year; the total stays under 25%
of revenue. Every ROIC (scored and valuation) puts into invested capital exactly the part of the add-back its EBIT
carries (roic_basis): all of it on the TTM, none on a normal margin the add-back does not move.

R92 Scoring margin (E127, amends R84). Economics, the card's ROIC, the spread and the sector-relative leg read
scoring_oi: the DCF's normal (valuation_oi) only when the newest reported quarter's operating margin (as filed) is
above the same quarter a year earlier (330-400 days), otherwise the TTM (min(TTM, normal)). Missing quarters = not up.
The FCFF DCF's margin path, the terminal ROIC, the growth cap and EVA keep valuation_oi. "normal margin" here is the
DCF's normal (valuation_oi), never below the TTM; a literal min(TTM, 5-year median) would also cut every firm above
its median, which no finding asked for.

R93 Coverage basis (E127). The synthetic rating's coverage, Kd and both WACCs read the scoring EBIT
(deep_v82.COVERAGE_ON = "scoring"). Evidence (round_k2 fixtures, TTM and the newest 4 quarters forced together):
COST at -2% coverage -41.8x (the DCF basis kept 142x / 131x); ABBV at +2% with its filed quarters (newest up YoY)
stays HOLD $121.71 on either basis; ABBV at +2% in every quarter is SELL on either basis (Economics 0), with FV $72.76
(scoring) vs $121.71 (valuation). The DCF basis would keep a trough's debt priced at the normal margin it is not
climbing back to.

R94 Stage blend (E128, replaces R87's own-median gate). w = clamp((own 5y median - 3%) / 4%, 0, 1);
target = (1 - w) x max(today, min(industry, 10%)) + w x max(today, own), at most max(40%, 2x industry); no industry
margin: the anchor is max(today, own). The reverse DCF's terminal margin blends (1 - w) x min(industry, 10%) with w x
its clamped own margin when today is below the anchor. The no-equity fallback (R88) reads max(own, min(industry, 10%)).


R95 Trend weight (E130, replaces R92's switch). The newest quarter and the same quarter 330-400 days earlier are
compared after one_time.quarter_addbacks (R91's rule per quarter: impairment always; a recurring series only its excess
over 3x the 4-year median share of the quarter's revenue; the TTM gain concept out; cap 25% of the quarter's revenue;
a fiscal Q4 is FY - 9M and a quarter filed only in a YTD is the YTD difference). d = adjusted margin change in points;
w = clamp(d / 2, 0, 1) x clamp(m_last / 1pt, 0, 1); scoring_oi = TTM + w x (valuation_oi - TTM). No quarters or no
year-ago quarter: w = 0, flagged as such. key_metrics roic_trend_w, roic_trend_d_pts; roic_scoring_basis is
"ttm" (w 0), "blend", or "normal".

R96 Coverage basis (E131, replaces R93). COVERAGE_ON = "valuation": the synthetic rating's coverage, Kd and both
WACCs read valuation_oi, the EBIT the DCF values. FV does not depend on the trend weight (checked at w 0/0.5/1 on the
38 replay rows). Open: COST at -2% in every quarter shows coverage 131x.

R97 Reverse-DCF terminal margin (E132, amends R94; wording corrected by R101). terminal_margin = clamp(stage_blend(today,
own 5y median, industry), 5%, max(40%, 2x industry)) for a positive margin; stage_blend is the function _dcf_target_margin
uses. Pre-profit: unchanged (industry margin, else 25%). terminal_margin() feeds the pre-profit (non-ginzu) reverse DCF
and the young model only; a profitable firm's reverse DCF solves the FCFF DCF's own inputs (R101).

R98 Terminal ROIC (user decision 2026-11-29, kept): the DCF's terminal ROIC reads the DCF's normal margin, not the
scoring EBIT.


R99 Quarter add-back (E134, amends R95). one_time.window_addbacks(f, end): the TTM rule on the summed quarters of the
trailing year ending at `end` (quarters ending within 300 days up to `end`; cap 25% of their revenue), allocated to the
quarters in proportion to each quarter's eligible charge (a recurring series: its excess over 3x the median share of that
quarter's revenue; impairment and a non-recurring series: the charge); the gain the same way. quarter_addbacks: the TTM
window's quarters take their share of the TTM add-back; an older quarter its share of the trailing year it ends.

R100 Trend weight (E135, amends R95). w = max(w_trend, w_level) x clamp(m_last / 1pt, 0, 1). w_trend = clamp((m_last -
base) / 2pt, 0, 1); base = max(year-ago quarter, median of the 4 quarters before the newest) (the year-ago alone with
fewer than 4). w_level = clamp((m_last - TTM) / (normal - TTM), 0, 1) when normal > TTM, else 0; TTM = returns_oi /
revenue, normal = valuation_oi / revenue. Seasonal filers (is_seasonal: >= 2 end-month slots each with >= 3 offsets in the
last 17 quarters, offset = quarter - median of the quarters i-1..i+2, all one sign, |offset| >= 0.5 pt, max <= 3x min):
base = max(year-ago, median of the same quarter 1-3 years back, with >= 2), level = (m_last - base) / (normal - TTM). No
quarters or no year-ago quarter: w = 0. Trend fields: m_base, w_trend, w_level, level, m_ttm, m_norm, seasonal.

R101 Reverse-DCF margin shown (E136). On the ginzu path (positive TTM margin and a market cap) key_metrics
terminal_margin_pct = the FCFF DCF's margin_target, with no CAPPED/FLOORED flag. Elsewhere (pre-profit) terminal_margin()
as R97, with its flags. The young model reads terminal_margin() (_PricedIn.young) on every path.

R102 Quarter charges from YTD figures (E137, amends R95). sec_edgar._ytd_quarters with the revenue quarter calendar: a
6M/9M/FY figure's residual over the quarters already known inside it goes to its single quarter without a value, else
is spread over those quarters by revenue; nothing when the residual is <= 0.

R103 Quarter charges per group (E138, amends R102). sec_edgar._quarters_max: each live tag's quarters (3M, FY - 9M,
same-start YTD differences; 0 kept as known) are held to that tag's FY; the max over the tags; then _attribute_ytd runs
over the group's YTD/FY figures against the GROUP's known quarters: an FY figure whose group 9M (same start, any tag) is
absent or 0 goes to its Q4; else the residual goes to the single quarter without a value, else is spread by revenue;
nothing when the residual is <= 0. Last, the group's quarters inside each fiscal year are scaled down to the group's FY
figure (the largest FY among all the group's tags) when they exceed it by more than 1% (FY_CAP_TOL). Invariant: quarters
inside a fiscal year <= the group FY figure x 1.01 on every cached filer (test_round_k6, audit2 A31).

R104 Level base (E139, amends R100). The level's TTM margin = returns_oi(sum over the TTM window of filed OI + allocated
add-back) / window revenue, the same quarters m_last is read from; the level runs only when valuation_oi > the TTM
operating income the score blends from. The TTM field's add-back is not forced onto the quarters.

R105 Seasonal strength (E140, replaces R100's seasonal rule). s = A^2 / (A^2 + (0.75 N)^2 + 0.005^2): per end-month slot
with >= 2 offsets in the last 17 quarters (offset = quarter - median of quarters i-1..i+2), A^2 = mean square of the slot
medians centred on their mean, N^2 = mean over slots of the mean square distance of an offset from its slot median; 0
with < 3 such slots. base = s x max(year-ago, median of the same quarter 1-3 years back, >= 2) + (1 - s) x max(year-ago,
median of the 4 quarters before); level = (m_last - (s x same-quarter base + (1 - s) x TTM)) / (normal - TTM). Trend
field `season` replaces `seasonal`.

R106 Trend guard test (E141). The non-seasonal base's guard is the median of the 4 quarters before the newest; pinned by
test_round_k6 E141.

R107 Negative ROIC (E142, user decision 2026-11-30 "yes"). sector_relative: ROIC <= 0 with an industry ROC > 0 -> -0.5;
industry ROC <= 0 or missing -> (0, None). Economics never rises as ROIC falls (test_pillars_b B7, ABBV ladder).

R108 Replay pin (E143). tests/replay_baseline.json is pinned on the store with its quarter-charge fields rebuilt by the
round's code from the cached companyfacts.

## Resolutions 2026-12-07 (round K7; live dashboard check after the K6 deploy; user approved the read scope)

R109 Consensus import read (E144). The import file is read with drive.readonly by one function,
gdrive_store.read_store_folder_json(CONSENSUS_IMPORT_NAME): the file of that name whose parent is the folder that holds
portfolio.json (its parent; else GDRIVE_FOLDER_ID); nothing else is listed or read with that scope. portfolio.json and
the app's caches keep the drive.file client (OAuth: drive.file only, so a pre-K7 token keeps the store working; service
account: both scopes, the folder shared with it). Statuses: ok, off, absent, no_folder, no_scope (invalid_scope refresh,
403 insufficient scope, or a refresh that did not grant the read scope), error, parse. tools/get_gdrive_token mints both
scopes and puts the refresh token on the clipboard; docs/drive_reauth.md.

R110 Unusable import (E145). Import on and no usable file: every row FMP gave no consensus path carries one Thai flag
"ไม่ได้ใช้ consensus import: <reason>", every row's consensus_sources.refusals lists the import, /api/persist reports
consensus_import {status, detail, at}, and the Drive badge appends "· consensus ✗" for absent, no_folder, no_scope,
error and parse. A per-ticker rejection keeps its English flag "consensus import not used: rejected: ...".

R111 Price flag (E146). "missing price" is dropped once the refresh finds a price (T-1 close, FMP quote). On a row, a
shown price whose close is <= 4 trading days old (weekdays, holidays not removed) replaces it with a Thai note naming
the close date and source; no price or an older close keeps it. Display only: no score reads the flag.

R112 Surprise quarters (E147). Every EPS and revenue surprise row is keyed by the fiscal period end it reports
(fiscal_quarter.align against the filer's SEC quarter ends; report date kept as `reported`), at refresh and on display.
qlab labels a period end by the calendar quarter of (end - 45 days). Display only: beat_consistency and confidence
read grades, not dates.

## Resolutions 2026-12-08 (round K7b; independent K7 verification F-A..F-F)

R113 Last 10-K anchor (E148). "The last 10-K year" is FinancialFacts.last_annual_end, the newest date of
revenue_annuals_dated (the year revenue_annuals[0] is); fiscal_year is the latest reported period end (10-Q/TTM on the
SEC path) and is never used as the 10-K year by a consensus helper. The import's first unreported year must end
350-380 days after last_annual_end.

R114 Quarter labels (E149). A card labels period ends through one map over its EPS, REV and MGN rows (qlabMap):
oldest first, the calendar quarter of (end - 45 days), moved on so that each label is later than the previous one by
at least the quarters elapsed (days / 91.31, rounded, at least 1). Labels are distinct and in date order within a
filer; one date has one label on all three rows.

R115 Import age (E150). A record is fresh when as_of is no more than 9 days before today (weekly task + one missed run).

R116 Drive scopes (E151). The portfolio.json client asks for drive.file only, under OAuth and a service account; the
import reader alone asks for drive.file + drive.readonly.

R117 Local copy (E153). When the Drive read of the import fails (absent, no_folder, no_scope, error, parse) and a local
copy exists, the copy is used and every row it filled says so in Thai with the copy's date and the Drive reason.

## Resolutions 2026-12-08b (round K8; audit F10, F43, F23 and K7b verification F1-F4)

R118 Charge TTM (E154). impairment_ttm, restructuring_ttm and acquired_iprd_ttm are the sum of each group's quarter
series over revenue's TTM window (4 newest revenue quarters, +/-7 days); none inside = 0. No revenue quarters (20-F)
keeps the FY figure. The one-time add-back rules (recurrence, 3x-median spike, 25% cap) apply on top.

R119 Price without consensus (E155). With no analyst revenue path P is read from the margin of safety on the row's
uncertainty bands plus 10 points per edge, plus the FCF-yield adjustment, and capped at 3.5. The shifted edges are the
ones shown and used by advice and the Risk Desk add gate. P stays monotone in price; the badge stays.

R120 Surprise dates (E156). Only FMP's own earnings rows (and untagged lists) are read as report dates. A period-end
row dated 91 +/- 7 days after the last SEC quarter end is that next quarter and stays; other off-calendar dates
(Finnhub's calendar quarter ends) still go to the period they report. A row already aligned is not moved again.

R121 Reported-year slack (E157). An estimate year that ends within 45 days after the last 10-K end is the reported
year, for FMP, Alpha Vantage, Yahoo and the import.

R122 Import currency (E158). A non-USD import record must be in the filer's reporting currency (provenance fx);
revenue and EBIT are ratios against the 10-K revenue in that currency; EPS and the price target go to USD at the
filer's own rate, or are dropped (flagged) without one. A record whose first year is not 350-380 days after the last
10-K end is refused with that reason.

R123 Quarter labels (E159). Each period end is labelled from its own place in the filer's SEC fiscal year (round(days
to the year end / 91.31)) counted back from the calendar quarter of (year end - 45 days). No dated year end: the
qlabMap chain (R114).

R124 Test hygiene (E161). No suite writes data/portfolio.json: the suites that save use a temp store
(PORTFOLIO_STORE_PATH); run_suite and run_tests.py fail a run that changes the file's sha256.

## Resolutions 2026-12-08c (round K9; K8 independent verification findings 1-3, 5, 6)

R125 Rating without consensus (E162). A row valued without an analyst revenue path (no FMP, no import record, no
last-good path within 30 days) is at most HOLD / Accumulate, never BUY; the cap sits next to the MoS caps and the card
shows "ไม่มี consensus — สูงสุด HOLD/Accumulate". Losing consensus may still lower a rating.

R126 Price scale without consensus (E163). P = (score on the uncertainty bands + 10 pts, plus the FCF-yield adjustment,
clamped 0-5) x 0.7, so P runs 0-3.5 and drops at every band edge. For the same MoS it is never above the consensus P.

R127 Tooltip (E164). The card's uncertainty tooltip on a no-consensus row lists the shifted edges and the 0-3.5 scale;
it never promises a Price 5.

R128 One band set (E165). Every uncertainty block (Unrated included) carries the edges P cut on; the advice line and
the Risk Desk ADD gate read only the block.

R129 One-time add-back (E166). An impairment added back to EBIT is also added to invested capital and carries 25% tax
back into the effective rate; the Ref explains the MOH case.

## Resolutions 2026-12-08d (round K9b; user option 1 for the K9 residual)

R130 Remembered consensus FV (E167). A row without an analyst path scores P, the MoS caps and the rating on
min(its FV, the last FV computed with consensus) while that record is at most 180 days old. The displayed FV, the
range and Bear / Base / Bull stay the model's own. Rows that never had consensus are unchanged.

R131 The record (E168). Stored per ticker in the facts as fv_consensus_last {value, date, source, shares} on every
refresh with consensus; carried for up to 180 days, split-adjusted from the split history, dropped on an unexplained
share-count move of 1.5x or more; kept in the watch cache.

R132 One MoS (E169). The card's MoS and upside, the advice line and the Risk Desk read the scored value; a Thai chip
names it with its date.

## Resolutions 2026-12-08e (round K9c; K9b verification 3a-3d and 4; user decision on one haircut)

R133 One split, once (E170). The remembered FV records each split it was adjusted for; later carries skip those and
any split dated after today.

R134 What is remembered (E171). The final FV of a refresh with an analyst path, after the peer re-score and the outlier
mark, unless the row is NOT RATED, the FV is outlier-flagged, or data quality blocks or warns stale_financials /
no_fiscal_year. The record carries the build; a build change keeps it.

R135 Read date (E172). The record is dated with the consensus read date; the 180 days and the card's date run from it.

R136 The card shows it (E173). The value box carries the no-consensus chip, the memory chip, "MoS คิดจาก $X (FV ล่าสุดที่มี
consensus date)" and a tick at that value; every "x FV" uses the MoS basis.

R137 One haircut (E174). While a remembered FV is in force, P uses the consensus bands and scale (capped at 3.5) and the
rating stays at most HOLD / Accumulate (REMEMBERED_FV_KEEPS_NO_CONSENSUS_P = False).

## Resolutions 2026-12-09a (round K9d; K9c verification notes 1-5)

R138 Split reference day (E175). The remembered record keeps computed_on, the refresh that computed it; carries apply
only splits after that day, each once, with ratios compared rounded.

R139 Consensus bands (E176). While a record is in force, P cuts on the uncertainty rating stored with it (the consensus
model's); without one, on the strictest edge of Low..Very High. P without consensus is then never above P with
consensus at the same FV and MoS.

R140 In force, not binding (E177). A flag and a value-box chip say that P uses the remembered record's bands.

R141 Known, bounded limitation (E178, accepted by the user 2026-12-09). A record above the model FV keeps the consensus
bands in force. If consensus has fallen during an outage by more than the gap between the history FV and the new
consensus FV (ELV >= 34%, NVO >= 29%, LLY >= 76%), the row can rate one notch above what the new consensus gives (ELV
x1.30-1.50 SELL -> HOLD), never BUY, never P above 3.5, for at most 180 days from the consensus read.

## Resolutions 2026-12-09b (round K10; audit group A, K9d verification notes 1-2, import retry)

R142 Tax on a near-zero base (E179). The effective rate's weight ramps from 0 at pre-tax income <= 0.25% of revenue to
1 at >= 1%; the rest is 21%. The rate is continuous in pre-tax income. (The 50-60% taper is replaced by R150.)

R143 Coverage on a TTM loss (E180). The card shows TTM EBIT / interest with a Thai warning when TTM EBIT <= 0; Kd and
WACC keep the coverage on the DCF's EBIT (R96).

R144 Unfiled quarters (E181). Quarters after the last SEC end are the filer's projected ends (three month ends for a
month-end filer, the end a year back plus its median fiscal-year length otherwise), never fixed 91-day steps.

R145 Reverse DCF margin (E182). The reverse DCF runs to the FCFF DCF's target margin whenever the DCF builds one;
terminal_margin() (industry, then a generic 25% with its flag) only when it does not. Display and verdict only.

R146 Import read retry (E183). Up to two retries after 2 s and 5 s; the status detail names the last error. Which
errors and how long: R151.

R147 The uncertainty line (E184) names the rating whose edges P used and its source while a record is in force.

R148 Strictest fallback (E185) is the edge-wise max over Low..Extreme. R139's "never above" now holds for Extreme.

R149 Young-DCF cap (E186). P moves w of the way to neutral, w = ramp(value-band ratio, 3x, 4x), 1 for every other
blocked reason; without consensus, w is at least the stored consensus weight (1 for a record without one).

## Resolutions 2026-12-09c (round K10b; K10 verification notes 1-5)

R150 Tax ceiling (E187). On the filed-rate axis the used rate is min(filed, 50%), also above 60%; 21% only through the
small-base ramp (R142) or a loss / negative rate. The used rate never falls as the filed rate rises.

R151 Retry only fast failures (E188): reset, 5xx, 429, Drive 403 rate limit; never a timeout or an attempt of 20 s or
more; a retry only if it fits in 45 s from the first attempt.

R152 Projected quarters (E189) repeat the same quarter's length a year back, the 53rd week dropped.

R153 Coverage chip (E190) shows min(TTM, DCF coverage) and warns below 1.5x TTM.

R154 Tax above 50%: no normalized rate (E192, user decision C, 2026-12-11). A filed rate above 50% is used as 50%
(R150). A normalized multi-year rate was rejected because it inverts FV across the 45-50% band (ELV filed 45% -> 50%:
$349 SELL -> $442 HOLD). GILD (filed 62.6% TTM) stays at 50%, FV $84.61, SELL / AVOID, until its acquired IPR&D leaves
the TTM.

## Resolutions 2026-12-11a (round K10c; the live import timeout after a deploy, K10b verification notes)

R155 One Drive client per thread (E193). No httplib2.Http is shared across threads; credentials are shared.

R156 Store folder (E193): GDRIVE_FOLDER_ID, else the parent learned by the pull's _find_id; a lookup only when neither
is known.

R157 Import-read time (E194): every call <= min(15 s, time left); a new attempt only with >= 5 s left; 45 s is a hard
cap. Retries: fast failures up to 2 (R151); a folder-lookup timeout once; a read timeout never.

R158 Coverage warning (E197): TTM < 1.5x or DCF coverage < 1.5x.

R159 One import read per refresh, awaited (E198): every fetch worker waits for the read in flight and uses its
status; a failed read is read again after 2 minutes, a good one after 10.

Open after round K10c: as after K10b. Set GDRIVE_FOLDER_ID on Render to the folder that holds portfolio.json. The other Drive paths (push, aux pulls) keep the 30 s client timeout and no
deadline; with per-thread clients they no longer stall one another.

Open after round K10b: as after K10. Decided (R154): the 50% ceiling stays above 60%; GILD SELL / AVOID until its IPR&D leaves the TTM. MOH at a 0.3% base: FV +0.08% as the filed rate rises from 40% to 50% (the
after-tax Kd in WACC; NOT RATED, P unchanged). A negative filed rate on a profit still uses 21% (pre-existing). A
53-week year still ahead splits EPS / REV until SEC files.

Open after round K10: F17 and F25 (deferred by the user). F23's MU year-1 consensus peak (user decision). F19's
non-monotone own-median range (accepted by the user, inherent to the continuous blend). The liquidation-floor reason
in the young cap is still all-or-nothing. K9d verify notes 3-4 (pre-K9d records keep the K9c split defect; a split
dated on computed_on with pre-split shares) are bounded and documented. A month-end projection drifts up to 7 days
for 53-week filers until SEC files (snapped then). Earlier opens unchanged.

Open after round K9d: R141's limitation (accepted). UNH keeps its 3.5-cap steps. A watchlist name promoted to holdings
starts without a record. Earlier opens unchanged.

Open after round K9c: UNH keeps 20 sweep steps one notch below its consensus rating while memory is in force (P capped
at 3.5 vs its consensus 5.0) - the remaining haircut by design. A watchlist name promoted to holdings starts without a
record. Earlier opens unchanged (MOH 58% rate, HIMS chip cliff, COST 16-week Q4, two-unfiled-quarter label, Drive token).

Open after round K9b: the K9 residual (8 steps) is closed when a record exists; on the first refresh without consensus
and no record (a row that lost consensus before K9b was deployed, or a new ticker) the K9 behaviour applies. MOH's 58%
effective rate, HIMS's young-DCF chip cliff, COST's 16-week Q4, the two-unfiled-quarter label corner and the two-scope
Drive token are unchanged.

Open after round K9: losing consensus can still raise a non-BUY rating where the history-based fair value is far above
the consensus one and the consensus row sits under a MoS cap: LLY x1.20-1.50 (HOLD -> HOLD / Accumulate, consensus MoS
-53% to -92% vs +13% to -9% without) and NVO x1.45 (HOLD -> HOLD / Accumulate); 8 of 504 consensus-row sweep steps. Closing it needs a
user choice: no-consensus rows at most HOLD, or keep the last consensus-backed fair value and value P and the MoS caps
on the lower of the two. MOH's 58% effective rate comes from a near-zero pre-tax base after the add-back (a rate up to
60% is accepted); not changed. HIMS P still jumps 4.5 -> 2.5 when the young-DCF uncertain chip toggles (NOT RATED either
way). The user must still mint the two-scope token (docs/drive_reauth.md). COST's 16-week Q4 and the two-unfiled-quarter
label corner (K8 verify finding 4) are unchanged.

Open after round K8: the user must still mint the two-scope token (docs/drive_reauth.md). COST's 16-week Q4 dated by
a period-end source before its 10-K is filed (112 days after Q3) still takes the report-date rule. The replay baseline
is pinned on ~/work/k8_out/store_rebuilt_k8.json; the user's store reports an input change until its next SEC refresh.
Earlier opens unchanged except F43 and the F23 test part (closed).

Open after round K7b: the user must still mint a refresh token with both scopes (docs/drive_reauth.md); once it is read,
11 FMP-uncovered rows take the import path (replay on the K6 rows: LLY FV 1063.33 -> 842.57, HOLD / Accumulate -> HOLD;
CELH and MELI -5.1%; the rest within 3.5%). The 17 import tickers outside the K6 store were checked on their real fiscal
year ends with synthetic revenue and price only. Earlier opens unchanged.

Open after round K7: the user must mint a refresh token with both scopes (docs/drive_reauth.md) before the import is
read in production; until then every FMP-refused row says so. A Testing-status OAuth app's token expires every 7 days.
Earlier opens unchanged: COST at -2% in every quarter shows coverage 131x (R96); KTOS FV falls as WACC falls; F19, F22,
F23, F25/F17; F43; N4 (GILD); N7 (HOG); ABBV's 9M spread; BMY's restructuring field.

Open after round K6: COST at -2% in every quarter shows coverage 131x (R96); KTOS FV falls as WACC falls; F19, F22, F23,
F25/F17; the cap-scan pairs AHCO 2024-12, NEOG 2025-11, VRTX 2026-03 and now TTWO 2025-06 (the year's own 25% cap binds);
GILD's rating still turns on its next quarter (N4: a Q4 at 28.8%, 33.4% or 35.0% gives SELL, 37.5% HOLD); HOG's
reverse DCF reads the generic 25% terminal margin while its DCF values on its 13.5% own median (N7: a flag says
"generic assumption - RevDCF verdict approximate"; not a one-line fix); a charge tag whose newest figure is the prior FY
is read as its TTM add-back (PEP $1.99B, AMGN $1.2B, CI $0.57B; FV-affecting, F43); a 9M figure with no earlier YTD is
still spread by revenue (ABBV $847M) although 19 of 27 such figures a sibling pins sit in their last quarter;
restructuring's annual field reads the ladder's first tag, not the group max (BMY), so the verifier's fysum still shows
13 K4-era rows against that field.
