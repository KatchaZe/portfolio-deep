"""
SEC EDGAR source adapter — the PRIMARY financial source (free, all US + 20-F filers).

Robust TTM = latest full fiscal year + current YTD - prior-year YTD, with
sum-of-4Q and latest-annual fallbacks. De-duplicates restated facts by keeping the
most recently filed value. Growth uses the clean annual series.

`extract` is table-driven: most fields are a tag ladder read under one period rule
(FIELD_LADDERS). The few fields that combine ladders or dates have their own step.
"""
import os
import re
import json
import math
import time
import logging
import threading
import datetime as dt

log = logging.getLogger("portfolio.sec")

# Throttle SEC requests across threads to honour SEC fair-access (<10 req/s).
_sec_lock = threading.Lock()
_sec_last = [0.0]


def _throttle(min_interval):
    with _sec_lock:
        wait = min_interval - (time.time() - _sec_last[0])
        if wait > 0:
            time.sleep(wait)
        _sec_last[0] = time.time()


USD = ("USD", "usd")
SHARES = ("shares",)


def _date(s):
    return dt.date.fromisoformat(s)


def _days(a, b):
    return (_date(b) - _date(a)).days


def _span(e):
    return _days(e["start"], e["end"])


def _is_annual(e):
    return bool(e.get("start")) and 350 <= _span(e) <= 380


def _is_quarter(e):
    return bool(e.get("start")) and 80 <= _span(e) <= 100


def _newest_first(es):
    return sorted(es, key=lambda e: e["end"], reverse=True)


def _one_per_year(es):
    """First entry per calendar year of `es` (already newest-first)."""
    out, seen = [], set()
    for e in es:
        yr = e["end"][:4]
        if yr not in seen:
            seen.add(yr)
            out.append(e)
    return out


def _units(node, prefer):
    if not node:
        return None, None
    u = node.get("units", {})
    for k in prefer:
        if k in u and u[k]:
            return u[k], k
    for k, arr in u.items():            # non-USD (IFRS filers like NVO/DKK)
        if arr and len(k) == 3:
            return arr, k
    for k, arr in u.items():
        if arr:
            return arr, k
    return None, None


# Financial statements come only from periodic reports. Companyfacts also carries facts
# from proxy statements, registration statements and 8-Ks; a DEF 14A pay-versus-
# performance table tags NetIncomeLoss with the sign flipped (INGN FY2025: +22.7M
# against the 10-K's -22.7M) and, filed later, won the latest-filing tie-break.
PERIODIC_FORMS = frozenset(("10-K", "10-K/A", "10-Q", "10-Q/A", "10-KT", "10-QT",
                            "20-F", "20-F/A", "40-F", "40-F/A"))
# A foreign private issuer (one that files 20-F or 40-F) publishes its annual and interim
# statements on 6-K as well: NVO's FY2015-2018 revenue and EBIT exist only there.
FOREIGN_FORMS = frozenset(("20-F", "20-F/A", "40-F", "40-F/A"))
FOREIGN_INTERIM_FORMS = frozenset(("6-K", "6-K/A"))
ANNUAL_FORMS = frozenset(("10-K", "10-K/A", "10-KT", "20-F", "20-F/A", "40-F", "40-F/A"))


def _periodic(e, foreign=False):
    """A fact from a periodic report. A fact with no form is a hand-built test fact."""
    f = e.get("form")
    return f is None or f in PERIODIC_FORMS or (foreign and f in FOREIGN_INTERIM_FORMS)


def _forms(ns):
    return {e.get("form") for node in ns.values() for arr in (node.get("units") or {}).values()
            for e in arr}


TTM_GAP_DAYS = (80, 100)   # same rule as pipeline/quarterly.GAP_DAYS (sources/ must not import pipeline/)


class _Xbrl:
    """Read-only views over one filer's companyfacts namespace (us-gaap, else ifrs-full).

    What "annual", "quarter" and "instant" mean is defined here once, for every field."""

    def __init__(self, facts, periodic_only=True):
        self.ns = facts.get("us-gaap") or facts.get("ifrs-full") or {}
        # every namespace, the filer's own included (client funds read custom concepts)
        self.all_ns = {k: v for k, v in facts.items() if k != "dei" and isinstance(v, dict)}
        self.periodic_only = periodic_only
        self.foreign = bool(_forms(self.ns) & FOREIGN_FORMS)
        self.standard = ("us-gaap" if facts.get("us-gaap") else
                         "ifrs" if facts.get("ifrs-full") else None)
        self.q4_derived = set()        # fiscal-year ends whose Q4 quarters() computed
        self.cik = None                # set by extract from the companyfacts header
        self._debt_book = None
        self.dei = {}                  # the dei namespace (cover page), set by extract
        self.preferred_read = False    # sec_gap read the filing's own preferred lines, set by extract

    def entries(self, concept, prefer=USD):
        """One entry per (start, end) period, keeping the most recently filed."""
        u, _ = _units(self.ns.get(concept), prefer)
        if not u:
            return []
        best = {}
        for x in u:
            if not x.get("end") or (self.periodic_only and not _periodic(x, self.foreign)):
                continue
            k = (x.get("start"), x["end"])
            if k not in best or x.get("filed", "") > best[k].get("filed", ""):
                best[k] = x
        return list(best.values())

    def instants(self, concept, prefer=USD):
        """{date: value} for a balance-sheet concept. A fiscal-year-end date takes the
        latest annual report that files it over any 10-Q comparative: AVGO's 10-Q of
        2022-06-09 re-tags FY2021 LongTermDebtNoncurrent at the principal 41,235M where the
        10-Ks file the carrying 39,440M. Among annual reports the latest wins, as entries()
        does: a later 10-K restates (ASU 2015-03 netted issuance costs into debt from FY2015)."""
        return {d: v for d, (_, v) in self.instant_picks(concept, prefer).items()}

    def instant_picks(self, concept, prefer=USD, annual=None):
        """instants() as {date: ((from an annual report, filed), value)}. `annual` True or
        False keeps only annual reports or only the others (E73: a filer can tag one concept
        as two different lines in its 10-K and its 10-Qs)."""
        u, _ = _units(self.ns.get(concept), prefer)
        best = {}
        for e in u or ():
            if e.get("start") or not e.get("end") or e.get("val") is None:
                continue
            if self.periodic_only and not _periodic(e, self.foreign):
                continue
            k = (e.get("form") in ANNUAL_FORMS, e.get("filed", ""))
            if annual is not None and k[0] != annual:
                continue
            if e["end"] not in best or k > best[e["end"]][0]:
                best[e["end"]] = (k, e["val"])
        return best

    def debt_book(self):
        if self._debt_book is None:
            self._debt_book = _DebtBook(self)
        return self._debt_book

    def currency(self, concept):
        return _units(self.ns.get(concept), USD)[1]

    def latest(self, concept, prefer=USD):
        es = self.entries(concept, prefer)
        return max(es, key=lambda x: (x["end"], x.get("filed", ""))) if es else None

    def latest_end(self, concept, prefer=USD):
        return max((e["end"] for e in self.entries(concept, prefer)), default=None)

    def ttm(self, concept, prefer=USD):
        return self._ttm(concept, prefer)[0]

    def ttm_gapped(self, concept, prefer=USD):
        """True when this concept's TTM is None because its last four quarters skip a period."""
        v, gapped = self._ttm(concept, prefer)
        return gapped and v is None

    def _ttm(self, concept, prefer=USD):
        """(value, quarters_not_contiguous). Pure: callers decide whether a gap matters."""
        es = [e for e in self.entries(concept, prefer) if e.get("start")]
        if not es:
            return None, False
        latest_end = max(e["end"] for e in es)
        cur = max((e for e in es if e["end"] == latest_end), key=_span)
        if _is_annual(cur):
            return cur["val"], False
        annual = max((e for e in es if _is_annual(e)), key=lambda e: e["end"], default=None)
        if annual:
            # latest FY + current YTD - the same YTD a year earlier
            prior = _year_earlier(es, latest_end, _span(cur))
            if prior and annual["end"] > prior["end"]:
                return annual["val"] + cur["val"] - prior["val"], False
        q4 = list(self.quarters(concept, prefer).items())[:4]
        if len(q4) == 4 and all(
                TTM_GAP_DAYS[0] <= _days(q4[i + 1][0], q4[i][0]) <= TTM_GAP_DAYS[1]
                for i in range(3)):
            return sum(v for _, v in q4), False
        # four quarters that skip a period are not a year (SPCX summed Q2'25+Q3'25+Q2'26+Q3'26)
        if annual and _days(annual["end"], latest_end) <= 100:
            return annual["val"], True
        return None, len(q4) == 4

    def annual_series_dated(self, concept, prefer=USD):
        """[[FY_end, value], ...] newest first, one per year."""
        annuals = _newest_first(e for e in self.entries(concept, prefer) if _is_annual(e))
        return [[e["end"], e["val"]] for e in _one_per_year(annuals)]

    def fy_series_dated(self, concept, prefer=USD):
        """{FY_end: value}, one per fiscal-year END DATE (latest filing wins). Unlike
        annual_series_dated this keeps two year ends in one calendar year (JNJ's FY2022
        ends 2023-01-01, FY2023 2023-12-31) and never drops a 52/53-week year."""
        best = {}
        for e in self.entries(concept, prefer):
            if _is_annual(e) and (e["end"] not in best or e.get("filed", "") > best[e["end"]].get("filed", "")):
                best[e["end"]] = e
        return {d: e["val"] for d, e in best.items()}

    def annual_series(self, concept, prefer=USD):
        return [v for _, v in self.annual_series_dated(concept, prefer)]

    def quarters(self, concept, prefer=USD):
        """{end_date: value} for single-quarter periods, newest first.

        Most US filers never tag a fiscal-Q4 quarter: Q4 is inside the 10-K. It is
        derived as FY - 9M YTD (else FY - Q1..Q3) for each fiscal year that has no
        reported Q4; a reported Q4 always wins."""
        es = self.entries(concept, prefer)
        out = {}
        for e in _newest_first(e for e in es if _is_quarter(e)):
            out.setdefault(e["end"], e["val"])
        for fy in _one_per_year(_newest_first(e for e in es if _is_annual(e))):
            if any(abs(_days(fy["end"], end)) <= 7 for end in out):
                continue
            q4 = _q4_from_year(es, fy)
            if q4 is not None:
                out[fy["end"]] = q4
                self.q4_derived.add(fy["end"])
        return dict(sorted(out.items(), reverse=True))

    def instant_series(self, concept, prefer=USD):
        """Balance-sheet values, one per calendar year, newest first."""
        insts = _newest_first(e for e in self.entries(concept, prefer) if not e.get("start"))
        return [e["val"] for e in _one_per_year(insts)]

    def instant_at_dates(self, concepts, dates, prefer=USD, tol_days=6):
        """Balance-sheet value AT each fiscal-year-end date -> ({date: value}, tag).

        Read at the income statement's FY-end dates (±tol_days), never "the newest
        instant in that calendar year": a June-year-end filer files four instants a
        year, and pairing a March balance sheet with a June income statement breaks
        the per-year ROIC.

        ONE concept is chosen for the whole series (most dates covered, ladder order
        on ties). A per-date merge across tags is wrong: AVGO's FY2022-23 would fill
        from LongTermDebtCurrent, the current portion only ($0.4B vs ~$39B), and ROIC
        would read 130-140%. A year the chosen concept misses is simply absent."""
        want = [d for d in dates if d]
        if not want:
            return {}, None
        best = None
        for tag in concepts:
            by_date = {e["end"]: e["val"] for e in self.entries(tag, prefer)
                       if not e.get("start") and e.get("val") is not None}
            if not by_date:
                continue
            hit = {}
            for d in want:
                if d in by_date:
                    hit[d] = by_date[d]
                else:
                    near = [(abs(_days(d, e)), e) for e in by_date if abs(_days(d, e)) <= tol_days]
                    if near:
                        hit[d] = by_date[min(near)[1]]
            if hit and (best is None or len(hit) > len(best[0])):
                best = (hit, tag)
        return best if best else ({}, None)


def _q4_from_year(es, fy):
    """FY minus the nine months before it: the 9M YTD entry if filed, else the three
    quarters inside the year. None unless the nine months are complete."""
    def in_year(e):
        return e.get("start") and abs(_days(fy["start"], e["start"])) <= 7 and e["end"] < fy["end"]
    ytd = [e for e in es if in_year(e) and 255 <= _span(e) <= 285]
    if ytd:
        nine = max(ytd, key=lambda e: e["end"])["val"]
    else:
        qs = {}
        for e in es:
            if (_is_quarter(e) and e["end"] < fy["end"]
                    and _days(fy["start"], e["start"]) >= -7):
                qs.setdefault(e["end"], e["val"])
        if len(qs) != 3:
            return None
        nine = sum(qs.values())
    q4 = fy["val"] - nine
    return q4 if isinstance(q4, int) else round(q4, 6)


def _year_earlier(es, latest_end, span):
    """The entry of the same length ending ~365 days before `latest_end`."""
    prior, gap = None, 999
    for e in es:
        if abs(_span(e) - span) <= 15:
            g = abs((_date(latest_end) - _date(e["end"])).days - 365)
            if g <= 25 and g < gap:
                gap, prior = g, e
    return prior


def _recent(end_str, ref_str, days=540):
    """True if `end_str` is within `days` before `ref_str` (the latest filing)."""
    if not end_str:
        return False
    if not ref_str:
        return True
    try:
        return _date(end_str) >= _date(ref_str) - dt.timedelta(days=days)
    except Exception:
        return True


def _sum(*xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    return sum(xs) if xs else None


def _or(values):
    """`a or b or c` over a lazy sequence: first truthy value, else the last one."""
    v = None
    for v in values:
        if v:
            return v
    return v


def _tag_units(ladder, prefer=USD):
    """A ladder item is a tag, or (tag, unit preference) for per-share/count units."""
    for item in ladder:
        yield (item, prefer) if isinstance(item, str) else item


# --------------------------------------------------------------------------- #
#  Tag ladders                                                                 #
# --------------------------------------------------------------------------- #
# Every ladder is written most-specific-first; `pick` and the period rules honour that
# order. IFRS variants go LAST so a US filer can never resolve to them by accident.
REV = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
       "RevenueFromContractWithCustomerIncludingAssessedTax", "Revenue", "SalesRevenueNet",
       "RevenuesNetOfInterestExpense"]
# Income-statement TOP LINES. ASC 606 contract revenue is a subset of them: it leaves out
# interest on a credit book (MELI $24.5B of $35.2B, SOFI $0.6B of $4.3B) and derivative
# or lease revenue (CEG). Filed for the same period and >5% larger, the top line wins.
REV_TOTALS = ("Revenues", "RevenuesNetOfInterestExpense")
OP = ["OperatingIncomeLoss", "OperatingIncome", "OperatingProfitLoss", "ProfitLossFromOperatingActivities"]
NI = ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"]
# EBIT fallback inputs — used ONLY when no OP concept above exists.
PRETAX = ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
          "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
          "ProfitLossBeforeTax"]
DA_TOTALS = ("DepreciationAndAmortization", "DepreciationDepletionAndAmortization",
             "DepreciationAmortizationAndAccretionNet",           # ELV, CEG
             "DepreciationAndAmortisationExpense")
# IFRS total that also holds impairments (NVO 2025: 21,982 against 14,666 without them)
DA_WITH_IMPAIRMENT = (
    "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",)
PRETAX_LEGS = ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic",
               "IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign")
INT_EXP = ["InterestExpense", "InterestAndDebtExpense", "InterestExpenseDebt", "InterestExpenseNonoperating"]

CFO_TAGS = ["NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
            "CashFlowsFromUsedInOperatingActivities"]
CAPEX_TAGS = ["PaymentsToAcquirePropertyPlantAndEquipment",
              "PurchaseOfPropertyPlantAndEquipment",
              "PaymentsToAcquireProductiveAssets",
              "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
              "PaymentsToAcquireOtherPropertyPlantAndEquipment"]      # LLY since 2025
GROSS_PROFIT_TAGS = ["GrossProfit"]
# ABBV and many pharma filers report no GrossProfit subtotal but do report the cost
# line, so gross profit is derived as revenue - cost (see domain/trend.py).
COST_OF_REV_TAGS = ["CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfSales",
                    "CostOfGoodsSold", "CostOfSalesExcludingAmortisation"]
# SBC per YEAR, not just TTM: CFO adds SBC back as a non-cash item, so FCF = CFO - capex
# is flattered unless SBC is deducted year by year (Damodaran: SBC is a real expense).
SBC_TAGS = ["ShareBasedCompensation",
            "AllocatedShareBasedCompensationExpense",
            "ShareBasedCompensationArrangementByShareBasedPaymentAwardCompensationCost",
            "ExpenseFromSharebasedPaymentTransactionsWithEmployees"]

# Debt is read off ONE balance-sheet date as us-gaap's calculation tree. Each bucket
# takes the first total the filer tagged on that date, else the sum of its disjoint
# parts on that date, so a total is never added to its own parts. A single concept is
# never carried across years: TMDX tags LongTermDebtNoncurrent to FY2022 and from FY2023
# ConvertibleDebtNoncurrent + OtherLongTermDebtNoncurrent; AMN tags no noncurrent total
# and files its notes and its revolver as two lines.
TOTAL_TOL = 0.01                 # a total within 1% of a part still counts as that total


class _Debt:
    """totals: concepts that each carry the whole bucket, most specific first.
    parts: _Debt buckets for disjoint instruments. alt: the same debt split another way
    (secured / unsecured), read only when no instrument part is filed."""

    def __init__(self, totals=(), parts=(), alt=()):
        self.totals, self.parts, self.alt = tuple(totals), tuple(parts), tuple(alt)

    def concepts(self):
        yield from self.totals
        for p in self.parts + self.alt:
            yield from p.concepts()

    def read(self, on):
        """(value, concepts used) from {concept: value} filed on one date, or (None, ()).
        A total below one of its own parts on that date is not the total and is passed
        over (AXON 2016-12-31: CapitalLeaseObligations 0.1M beside its noncurrent part 2.3M)."""
        parts = [[r for r in (p.read(on) for p in split) if r[0] is not None] for split in (self.parts, self.alt)]
        floor = max((v for got in parts for v, _ in got), default=0)
        hits = [(on[c], c) for c in self.totals if c in on]
        nonzero = [h for h in hits if h[0] and h[0] >= floor * (1 - TOTAL_TOL)]
        if nonzero:
            return nonzero[0][0], (nonzero[0][1],)
        for got in parts:
            if any(v for v, _ in got):
                return sum(v for v, _ in got), tuple(c for _, u in got for c in u)
        # a filed 0 counts only if no part carries a figure
        if hits and not floor:
            return hits[0][0], (hits[0][1],)
        zero = [r for got in parts for r in got]
        return (0, zero[0][1]) if zero else (None, ())


def _one(*tags):
    return _Debt(totals=tags)


DEBT_COMBINED = _one("DebtLongtermAndShorttermCombinedAmount",
                     "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities", "Borrowings")
DEBT_NONCURRENT = _Debt(
    totals=("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"),
    parts=(_one("ConvertibleDebtNoncurrent", "ConvertibleLongTermNotesPayable"),
           _Debt(totals=("LongTermNotesAndLoans",),
                 parts=(_one("LongTermNotesPayable"), _one("LongTermLoansPayable"))),
           _one("SeniorLongTermNotes"), _one("LongTermLineOfCredit"),
           _one("OtherLongTermDebtNoncurrent"), _one("CommercialPaperNoncurrent")),
    alt=(_one("SecuredLongTermDebt"), _one("UnsecuredLongTermDebt")))
# LongTermDebt = noncurrent + current maturities (the relation checked on each date)
DEBT_TOTAL_LT = _Debt(totals=("LongTermDebt",),
                      parts=(_one("ConvertibleDebt", "ConvertibleNotesPayable"),))
DEBT_CURRENT_TOTAL = _one("DebtCurrent")
DEBT_MATURITIES = _Debt(
    totals=("LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
    parts=(_one("ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent"),
           _one("OtherLongTermDebtCurrent"), _one("SeniorNotesCurrent")),
    alt=(_one("SecuredDebtCurrent"), _one("UnsecuredDebtCurrent")))
# Notes payable, current, repeats the current maturities of notes beside
# LongTermDebtCurrent (AXON 680.3 under both at 2024-12-31): read only in their place.
DEBT_NOTES_CURRENT = _one("NotesPayableCurrent", "NotesAndLoansPayableCurrent")
DEBT_SHORT = _one("ShortTermBorrowings", "CommercialPaper", "OtherShortTermBorrowings")
# Finance (capital) leases are debt too and sit outside LongTermDebt*: MSFT carries
# $66.6B of them. CapitalLeaseObligations* is the pre-ASC 842 name. As S5 reads
# operating leases: the total filed on the date, else the legs filed on it.
DEBT_FIN_LEASE = _Debt(totals=("FinanceLeaseLiability", "CapitalLeaseObligations"),
                       parts=(_one("FinanceLeaseLiabilityNoncurrent", "CapitalLeaseObligationsNoncurrent"),
                              _one("FinanceLeaseLiabilityCurrent", "CapitalLeaseObligationsCurrent")))
DEBT_LEASE_INCLUSIVE = frozenset(("LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
                                  "LongTermDebtAndCapitalLeaseObligations",
                                  "LongTermDebtAndCapitalLeaseObligationsCurrent"))
# The unamortized discount and issuance costs filed on a date: a combined figure that exceeds
# the balance-sheet lines by this much is the principal, not the carrying amount (AVGO FY2024
# 69,847M principal, 2,320M discount, 67,566M on the balance sheet).
DEBT_DISCOUNT = ("DebtInstrumentUnamortizedDiscountPremiumAndDebtIssuanceCostsNet",
                 "DebtInstrumentUnamortizedDiscount", "UnamortizedDebtIssuanceExpense",
                 "DebtInstrumentUnamortizedDiscountPremiumNet")
PRINCIPAL_TOL = (0.002, 0.15)    # of the combined figure, of the discount: the larger
# Interest accrued on borrowings. A balance-sheet date with interest payable and no debt line
# filed has its debt in the filer's own extension concepts: Ford files InterestPayableCurrent
# 1,346M at 2024-12-31 beside FinanceLeaseLiability 805M, its only us-gaap debt concept.
# Debt raised or repaid in the year is no such sign: revolvers drawn and repaid inside the
# year (OFIX 2020, 100M each way) and debt paid off (VRTX 2017) end at no debt.
INTEREST_PAYABLE = ("InterestPayableCurrent", "InterestPayableCurrentAndNoncurrent")
# Debt concepts the ladders above do not read (and a debt concept filed outside a periodic
# report, which the extract never reads, E30). A date that files one is not debt-free: NVO
# files ifrs ShorttermBorrowings 229M / 1,694M DKK at 2016 / 2017 year-end and no concept the
# tree reads; STAA and GAIA file LineOfCredit. Checked only for a filer whose other dates the
# tree reads: TSM files none of the tree's concepts on any date (its IFRS borrowings are unread
# throughout, a separate open defect), and stays as it was.
#
# E72: also the recognised debt tags the tree never reads as a value, evidence only. Cinemark
# files its borrowings since 2022-09 only as DebtInstrumentCarryingAmount (1,897.3M at
# 2025-12-31) beside FinanceLeaseLiability 110.2M, so the lease-only rule read 110.2M as its
# total debt. DebtInstrumentCarryingAmount is not read as a value: companyfacts carries no
# dimensions, so a single instrument cannot be told from the total, and CNK's figure equals
# the sum of its principal maturities (possibly principal, not carrying). The date is unread
# (total debt None, IC year left out) instead. DebtInstrumentFaceAmount is evidence only.
UNREAD_DEBT = ("LineOfCredit", "OtherLongTermDebt", "NotesPayable", "LoansPayable",
               "NotesPayableRelatedPartiesNoncurrent", "NotesPayableRelatedPartiesClassifiedCurrent",
               "ShorttermBorrowings", "LongtermBorrowings", "CurrentPortionOfLongtermBorrowings",
               "DebtInstrumentCarryingAmount", "DebtInstrumentFaceAmount", "LongTermDebtFairValue",
               "SecuredDebt", "UnsecuredDebt", "LinesOfCreditCurrent")
# Concepts filed only on a balance sheet (the statement of equity and the cash-flow statement
# also carry equity and cash for earlier dates): a date with one of these is a balance sheet.
# The liabilities side, not Assets (E74): NVO's 6-K of 2018-02-08 files Assets, Equity, cash
# and bank overdrafts for 2015-12-31 and no liability, so 2015 is no balance sheet.
BALANCE_SHEET_TAGS = ("LiabilitiesAndStockholdersEquity", "Liabilities", "EquityAndLiabilities")
# Finance-lease interest for a fiscal year (E74): a year-end where no debt concept is filed at
# all is not debt-free when the year ending there paid it. REGN FY2017 files
# InterestExpenseLesseeAssetsUnderCapitalLease 19.5M while its 703.5M of capital and facility
# lease obligations sit in an extension concept. A flow fills absence only: a debt line the
# filer itself files at 0 on the date stands (RKLB FY2020, 0.1M of lease interest).
LEASE_INTEREST = ("InterestExpenseLesseeAssetsUnderCapitalLease", "FinanceLeaseInterestExpense")
# Filers whose finance leases sit inside their debt lines with no XBRL value that shows it
# (the filing's lease table says so). CIK -> where the filing says it. Companyfacts cannot
# tell: HCA files the same LongTermDebt = noncurrent + current shape and the same lease legs
# as AAPL, DIS and MSFT, whose leases sit in other liabilities; and a ...CapitalLeaseObligations
# tag equal to the plain line is no sign either (ASML 2024 files both at 3,677.3M EUR, and its
# 20-F puts its finance lease in accrued and other liabilities).
FIN_LEASE_IN_DEBT = {
    1730168: "AVGO 10-K FY2021 lease note: short-term finance lease liabilities 26M in 'Current portion "
             "of long-term debt', long-term 39M in 'Long-term debt'; https://www.sec.gov/Archives/edgar/"
             "data/1730168/000173016821000153/avgo-20211031.htm",
    860730: "HCA 10-K FY2024 lease note: finance lease liabilities classified in 'Long-term debt "
            "due within one year' and 'Long-term debt'; https://www.sec.gov/Archives/edgar/data/"
            "860730/000095017025020134/hca-20241231.htm",
}
# E80: filers whose filing shows borrowings in extension concepts companyfacts does not carry,
# beside us-gaap lines the tree does read. CIK -> (first balance-sheet date the filing shows
# it, where it says so). From that date the debt is unread (R44's rule, with the filing as the
# evidence): total debt None, the IC year left out, the Thai reason in xbrl_flags.
DEBT_IN_EXTENSION = {
    2098: ("2025-12-31", "ACU 10-Q Q1 2026 balance sheet: 'Mortgage payable, net of current portion' "
                         "9,362 / 9,432 $K (2026-03-31 / 2025-12-31) beside 'Long-term debt'; "
                         "https://www.sec.gov/Archives/edgar/data/2098/000119312526209010/acu-20260331.htm"),
    783412: ("2025-09-30", "DJCO Q3 FY2026 release 2026-08-12: 'Investment margin account borrowings' "
                           "20,000 / 22,000 $K (2026-06-30 / 2025-09-30)"),
}
DEBT_LONG = (DEBT_COMBINED, DEBT_NONCURRENT, DEBT_TOTAL_LT)
DEBT_ALL = DEBT_LONG + (DEBT_CURRENT_TOTAL, DEBT_MATURITIES, DEBT_NOTES_CURRENT, DEBT_SHORT,
                        DEBT_FIN_LEASE)
DEBT_CONCEPTS = tuple(dict.fromkeys(c for b in DEBT_ALL for c in b.concepts()))
LEASE_CONCEPTS = frozenset(DEBT_FIN_LEASE.concepts())
LONG_DEBT_CONCEPTS = frozenset(c for b in DEBT_LONG for c in b.concepts())
BORROWING_CONCEPTS = frozenset(DEBT_CONCEPTS) - LEASE_CONCEPTS


def debt_on(on, ltd_is_total=False, leases_in_debt=False):
    """(total debt, concepts used) from {concept: value} filed on ONE date.

      combined total                                       -> as filed, unless it exceeds
           the balance-sheet lines below by the unamortized discount filed on the date:
           then it is the principal and the lines (the carrying amount) are read
      else noncurrent + (DebtCurrent | maturities + short-term borrowings)
      else LongTermDebt + short-term borrowings, when the filer's LongTermDebt is
           its total (_ltd_is_total); else LongTermDebt as the noncurrent line +
           (DebtCurrent | maturities + short-term borrowings): TSLA tags its
           5,535M noncurrent line LongTermDebt beside 2,343M DebtCurrent (2024-12-31);
           a current figure equal to LongTermDebt is all of it (PANW FY2015, 487.1M)
      else current debt alone
    LongTermDebt is read only without a noncurrent figure: where both are filed it is
    often a footnote figure (PFE 2020 4.6B beside a 39.1B noncurrent line).
    Plus finance leases, unless a ...CapitalLeaseObligations
    concept is among the lines read or `leases_in_debt` (FIN_LEASE_IN_DEBT: the filing's
    lease table says the leases are inside lines that carry no lease-inclusive tag)."""
    v, used = DEBT_COMBINED.read(on)
    nc, u_nc = DEBT_NONCURRENT.read(on)
    tot, u_tot = DEBT_TOTAL_LT.read(on)
    if v is not None and v < max(nc or 0, tot or 0) * (1 - TOTAL_TOL):
        v, used = None, ()           # a combined figure below the long-term line is not the total (BKD)
    if nc == 0 and tot:
        nc, u_nc = None, ()          # a zero revolver line beside a filed LongTermDebt (MD 2019)
    legs, u_legs = _debt_legs(on, nc, u_nc, tot, u_tot, ltd_is_total)
    if v is None or (nc is not None and legs is not None and _is_principal(on, v, legs)):
        v, used = legs, u_legs
    elif (nc is not None and legs is not None and "DebtCurrent" in u_legs
          and legs > v * (1 + TOTAL_TOL)):
        # E80: a combined figure below the balance-sheet lines is the notes alone. QCOM
        # FY2026: 14,613M combined = notes; the lines are 12,620M noncurrent + 2,492M
        # short-term debt, 499M of it commercial paper the note leaves out.
        v, used = legs, u_legs
    if not leases_in_debt and not DEBT_LEASE_INCLUSIVE & set(used):
        fin, u_fin = DEBT_FIN_LEASE.read(on)
        if fin:                      # a date with finance leases only is that much debt (INCY 2024)
            v, used = (v or 0) + fin, used + u_fin
    return v, used


def _is_principal(on, combined, legs):
    """True when `combined` exceeds the balance-sheet lines by the discount filed on the date."""
    disc = next((abs(on[c]) for c in DEBT_DISCOUNT if on.get(c)), None)
    gap = combined - legs
    return bool(disc) and gap > 0 and abs(gap - disc) <= max(PRINCIPAL_TOL[0] * combined,
                                                              PRINCIPAL_TOL[1] * disc)


def _debt_legs(on, nc, u_nc, tot, u_tot, ltd_is_total):
    """Debt from the balance-sheet lines on the date, without a combined total."""
    v, used = None, ()
    cur, u_cur = DEBT_CURRENT_TOTAL.read(on)
    mat, u_mat = DEBT_MATURITIES.read(on)
    if mat is None:
        mat, u_mat = DEBT_NOTES_CURRENT.read(on)
    short, u_short = DEBT_SHORT.read(on)
    if nc is not None:
        if cur is not None:
            v, used = nc + cur, u_nc + u_cur
        else:
            v, used = nc + (mat or 0) + (short or 0), u_nc + u_mat + u_short
    elif tot is not None and (ltd_is_total or (cur or mat) == tot):
        v, used = tot + (short or 0), u_tot + u_short
    elif tot is not None:
        v, used = ((tot + cur, u_tot + u_cur) if cur is not None else
                   (tot + (mat or 0) + (short or 0), u_tot + u_mat + u_short))
    elif cur is not None or mat is not None or short is not None:
        v = cur if cur is not None else (mat or 0) + (short or 0)
        used = u_cur if cur is not None else u_mat + u_short
    return v, used


TOTAL_EQUITY = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
EQUITY_TAGS = ("StockholdersEquity", "Equity", TOTAL_EQUITY)
NCI_TAGS = ("MinorityInterest", "MinorityInterestInConsolidatedSubsidiaries")
# The current-year and prior-year lookups share one ladder each, so the two can never
# resolve to different concepts and produce a bogus delta.
AR_TAGS = ("AccountsReceivableNetCurrent", "ReceivablesNetCurrent",
           "AccountsAndOtherReceivablesNetCurrent")
INV_TAGS = ("InventoryNet", "InventoryGross", "Inventories")
AP_TAGS = ("AccountsPayableCurrent", "AccountsPayableTradeCurrent",
           "AccountsPayableAndAccruedLiabilitiesCurrent")
CASH_TAGS = ("CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents",
             # TMDX tags only the restricted-cash-inclusive total since 2024-09
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents")
# Damodaran nets cash AND marketable securities out of debt and invested capital.
# Cash-only read GOOGL at $55.9B against $242.5B, MSFT $20.9B against $76.8B.
COMBINED_CASH = "CashCashEquivalentsAndShortTermInvestments"
# E81, the one cash definition (every EV, net debt and IC year reads this field): cash and
# equivalents plus the CURRENT marketable securities on the same balance sheet, as Damodaran
# nets them. Noncurrent investments, equity stakes (NVDA's EquitySecuritiesFvNi 42.8B) and
# restricted cash are not cash. The AFS-debt "excluding accrued interest" tag is the current
# line of filers that tag nothing else: INTU's 1,279M at 2026-10-31 was left out (cash-only
# 4,042M) while MU, MSFT and ADBE counted theirs. Health insurers keep cash only
# (cash_excludes_securities: the securities back claim reserves).
STI_TAGS = ("ShortTermInvestments", "MarketableSecuritiesCurrent", "DebtSecuritiesCurrent",
            # PFE files its balance-sheet line here; AFS debt below is one part of it
            "OtherShortTermInvestments",
            "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
            "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent",
            "HeldToMaturitySecuritiesCurrent")
DEFREV_TAGS = ("ContractWithCustomerLiabilityCurrent", "ContractWithCustomerLiability",
               "DeferredRevenueCurrent", "DeferredRevenue")
RND_TAGS = ("ResearchAndDevelopmentExpense",
            "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost")
# Operating leases (US GAAP) or the IFRS 16 lease liability, which covers every lease.
LEASE_TOTAL = ("OperatingLeaseLiability", "LeaseLiabilities")
LEASE_LEGS = (("OperatingLeaseLiabilityNoncurrent", "NoncurrentLeaseLiabilities"),
              ("OperatingLeaseLiabilityCurrent", "CurrentLeaseLiabilities"))
# Charges that are not the cost of running the business this year (Damodaran: normalize
# EBIT before valuing it). Impairments write down capital already spent, so they are
# always non-recurring cash-wise; restructuring and acquired IPR&D count only when they
# do not recur (see domain/one_time.py). Tags within a group overlap (PFE files the
# same 4.94B under two of them), so a group takes its largest TTM, never the sum.
IMPAIRMENT_TAGS = ("AssetImpairmentCharges", "GoodwillAndIntangibleAssetImpairment",
                   "GoodwillImpairmentLoss", "ImpairmentOfIntangibleAssetsExcludingGoodwill",
                   "ImpairmentOfIntangibleAssetsFinitelived",
                   "ImpairmentOfIntangibleAssetsIndefinitelivedExcludingGoodwill",
                   "ImpairmentOfLongLivedAssetsHeldForUse")
RESTRUCTURING_TAGS = ("RestructuringCharges", "RestructuringCosts",
                      "RestructuringCostsAndAssetImpairmentCharges")
ACQUIRED_IPRD_TAGS = ("ResearchAndDevelopmentInProcess",
                      "ResearchAndDevelopmentAssetAcquiredOtherThanThroughBusinessCombinationWrittenOff")
# E79: one-time GAINS inside operating income, the mirror of the add-backs above. A gain on
# selling a business, an asset or a facility, a step-acquisition remeasurement, a bargain
# purchase, a realized translation (CTA) release or a litigation gain is not run-rate
# EBIT. Gains on investments, securities and FX are left out of the list: they sit below
# operating income by definition (GOOGL's 129.6B of equity-security gains, NVDA's 30.6B).
# A listed gain is subtracted only where the filer's own lines put it inside operating
# income: OI - (GrossProfit - OperatingExpenses) or OI - (revenue - CostsAndExpenses), the
# lines filed for the same period, equals the gain. Elsewhere it is named, not subtracted.
GAIN_TAGS = ("GainLossOnSaleOfBusiness", "DisposalGroupNotDiscontinuedOperationGainLossOnDisposal",
             "GainLossOnDispositionOfAssets", "GainLossOnDispositionOfAssets1",
             "GainLossOnSaleOfPropertyPlantEquipment", "GainLossOnDispositionOfIntangibleAssets",
             "GainLossOnSaleOfOtherAssets", "GainsLossesOnSalesOfAssets",
             "BusinessCombinationBargainPurchaseGainRecognizedAmount",
             "BusinessCombinationStepAcquisitionEquityInterestInAcquireeRemeasurementGain",
             "OtherComprehensiveIncomeReclassificationAdjustmentForSaleOfForeignEntitiesBeforeTax",
             "GainLossRelatedToLitigationSettlement")
# E88: a filer with no total-opex line (NVST: gross profit, SG&A, R&D, operating profit)
# is checked by the sum of its listed opex lines, SG&A (or its two parts) and R&D first,
# then each further line cumulatively; a residual within GAIN_TOL of the gain places it.
# Several sums are tried, so the tolerance is what keeps a coincidence out: the residual
# must match the gain itself, not merely be positive.
OPEX_LINES = ("ResearchAndDevelopmentExpense", "AmortizationOfIntangibleAssets",
              "RestructuringCharges", "GoodwillImpairmentLoss", "OtherCostAndExpenseOperating")
SGA_TOTAL, SGA_PARTS = "SellingGeneralAndAdministrativeExpense", ("SellingAndMarketingExpense",
                                                                   "GeneralAndAdministrativeExpense")
GAIN_TOL = 0.10                 # of the gain: a residual this close to it is the gain
# E88 round 2 (HXL FY2022): only SG&A and R&D are taken as face lines on trust. A sum
# that adds amortization, restructuring, impairment or other cost (often notes-only
# disclosures) must reconcile operating income to FACE_TOL of the gain, or it is a
# coincidence: HXL's SG&A + R&D + amortization left 18.7 against a 19.4 gain because
# the gain sat, net of restructuring 7.6, in its "other operating income" line 11.9.
FACE_TOL = 0.01
OOI_LINES = ("OtherOperatingIncomeExpenseNet", "OtherOperatingIncome")
OOI_CHARGES = ("RestructuringCharges",)
GAIN_MIN_SHARE = 0.005          # of revenue: a smaller gain is left alone (and not named)
# E5 (plan step 5, the acquirer story): amortization of acquired intangibles, TTM
AMORTIZATION_TAGS = ("AmortizationOfIntangibleAssets",)
ACQUISITION_TAGS = ("PaymentsToAcquireBusinessesNetOfCashAcquired",
                    "PaymentsToAcquireBusinessesAndInterestInAffiliates",
                    "PaymentsToAcquireBusinessesGross")
# Per-share units: an IFRS filer reports EPS in its own currency.
EPS_DILUTED = ("EarningsPerShareDiluted", ("USD/shares",))


# --------------------------------------------------------------------------- #
#  Period rules: (xbrl, ladder, anchor) -> value                               #
# --------------------------------------------------------------------------- #
class _Anchor:
    """What every balance-sheet read is dated against."""

    def __init__(self, ref_end, fy_ends):
        self.ref_end = ref_end        # latest revenue period end
        self.fy_ends = fy_ends        # income-statement fiscal-year ends, newest first
        self.prior_fallbacks = set()  # tags whose prior-year value is the prior FY end
        self.notes = []               # flags raised while a field was read
        self.quarter_calendar = {}    # {quarter end: revenue}, set by _extract (E137)
        self.nonop_source = None      # what _share_of_assets read (C10 provenance)


def _live_tags(x, ladder, at):
    """The ladder's (tag, unit) pairs that are still being filed, freshest first.

    Ladder order alone is not enough: a filer that moves to a new concept leaves the old
    one in companyfacts with its last value, forever. NVDA's capex resolved to a 2020
    figure ($0.46B against $6.6B now), LLY's R&D to 2023 and 12 of 24 filers' interest
    expense to 2024. A tag whose newest period ends more than 540 days before the
    revenue anchor is dead and is skipped; among live tags the newest period wins and
    ladder order breaks ties."""
    live = []
    for i, (t, p) in enumerate(_tag_units(ladder)):
        end = x.latest_end(t, p)
        if end and _recent(end, at.ref_end):
            live.append((end, -i, t, p))
    return [(t, p) for _, _, t, p in sorted(live, reverse=True)]


def _ttm(x, ladder, at):
    """First truthy TTM among the live tags (a 0 falls through to the next tag)."""
    return _or(x.ttm(t, p) for t, p in _live_tags(x, ladder, at))


def _ttm_present(x, ladder, at):
    """First TTM that exists among the live tags (a filed 0 is kept)."""
    return next((v for v in (x.ttm(t, p) for t, p in _live_tags(x, ladder, at))
                 if v is not None), None)


def _ttm_max(x, ladder, at):
    """Largest TTM among the live tags of one group of overlapping concepts."""
    vals = [v for v in (x.ttm(t, p) for t, p in _live_tags(x, ladder, at)) if v]
    return max(vals) if vals else None


def _annual_max_dated(x, ladder, at):
    """Per fiscal-year end, the largest value among the live tags of one group of
    overlapping concepts (the annual twin of _ttm_max)."""
    out = {}
    for t, p in _live_tags(x, ladder, at):
        for d, v in x.annual_series_dated(t, p):
            if v and (d not in out or v > out[d]):
                out[d] = v
    return [[d, out[d]] for d in sorted(out, reverse=True)]


def _annual(x, ladder, at):
    return _or(x.annual_series(t, p) for t, p in _live_tags(x, ladder, at))


def _ytd_quarters(x, t, p):
    """x.quarters(t, p) plus each quarter filed only inside a year-to-date figure: the
    YTD to that quarter's end less the YTD to the quarter before it, same start (GILD's
    2026 10-Qs tag acquired IPR&D for 6M and 9M only; its $12.04B Q2 charge had no
    quarter of its own). A quarter that differences to 0 is kept: it is known to be 0."""
    out = dict(x.quarters(t, p))
    es = [e for e in x.entries(t, p) if e.get("start") and e.get("val") is not None]
    for e in es:
        if not 150 <= _span(e) <= 300 or any(abs(_days(e["end"], d)) <= 7 for d in out):
            continue
        prev = [b for b in es if b["start"] == e["start"] and 80 <= _days(b["end"], e["end"]) <= 100]
        if prev:
            out[e["end"]] = e["val"] - max(prev, key=lambda b: b["end"])["val"]
    return out


# E138: the quarters a charge group places inside a fiscal year never sum to more than
# FY_CAP_TOL above that year's group figure (the largest FY value among its tags).
FY_CAP_TOL = 0.01


def _inside(start, end, ds):
    return [d for d in ds if _days(start, d) >= 75 and _days(d, end) >= -7]


def _fy_capped(q, fys):
    """Scale the positive quarters inside each fiscal year (start, end, figure) down to
    the figure when they sum to more than FY_CAP_TOL above it (E138). A later 10-K
    restates what a 10-Q filed: INTC's Q1 2025 10-Q put $2.8B on GoodwillImpairmentLoss,
    its 10-K files the year at 0."""
    for st, end, v in fys:
        ins = [d for d in _inside(st, end, q) if q[d] and q[d] > 0]
        tot, cap = sum(q[d] for d in ins), max(v, 0.0)
        if tot > cap * (1 + FY_CAP_TOL):
            for d in ins:
                q[d] = q[d] * cap / tot
    return q


def _fy_figures(es):
    """[(start, end, value)] per fiscal year among `es`, the largest value where two
    entries end within 7 days of each other."""
    out = []
    for e in sorted((e for e in es if _is_annual(e)), key=lambda e: e["end"]):
        if out and abs(_days(out[-1][1], e["end"])) <= 7:
            if e["val"] > out[-1][2]:
                out[-1] = (e["start"], e["end"], e["val"])
        else:
            out.append((e["start"], e["end"], e["val"]))
    return out


def _attribute_ytd(q, es, cal):
    """E137/E138: a year-to-date or full-year figure of the group with no earlier one to
    difference against (ABBV's 2025 intangible impairment, $847M, filed for 9M and FY
    only) is attributed to the group's quarters on the revenue calendar `cal`. Its
    residual is the figure less the quarters the GROUP already knows inside it (after the
    max over the sibling tags: K5 read the known quarters from the one tag, so PEP's
    9M-only indefinite-lived tag spread $1.86B over a Q1 its siblings had left empty and
    Q1 2025 read an $820M charge). A full-year figure whose 9M is absent or 0 for every
    tag of the group goes to its Q4 (FY - 9M, the 9M being 0): F's $9.4B 2025
    impairment, filed in no 10-Q. Otherwise the residual goes to the one quarter without
    a value when there is one, else is spread over those quarters by revenue. Nothing is
    attributed when the residual is not positive or every quarter has a value."""
    cal_ds = sorted(d for d in cal if cal.get(d))
    for e in sorted((e for e in es if 150 <= _span(e) <= 380), key=lambda e: (e["end"], _span(e))):
        inside = _inside(e["start"], e["end"], cal_ds)
        if not inside:
            continue
        known = {d: next((v for k, v in q.items() if abs(_days(k, d)) <= 7), None) for d in inside}
        free = [d for d, v in known.items() if v is None]
        resid = e["val"] - sum(v for v in known.values() if v is not None)
        if not free or resid <= 0:
            continue
        last = inside[-1] if abs(_days(inside[-1], e["end"])) <= 7 else None
        if _is_annual(e) and last in free and not any(
                b["val"] > 0 for b in es if abs(_days(b["start"], e["start"])) <= 7
                and 250 <= _span(b) <= 290 and 80 <= _days(b["end"], e["end"]) <= 100):
            q[last] = resid
            continue
        rv = sum(cal[d] for d in free)
        for d in free:
            q[d] = resid * cal[d] / rv if rv > 0 else resid / len(free)


def _quarters_max(x, ladder, at):
    """Per quarter end, the largest value among the live tags of one group of
    overlapping concepts (the quarterly twin of _ttm_max), a fiscal Q4 derived as
    FY - 9M like every quarter series (E130: a year-end impairment lands in its Q4), each
    tag's quarters held to that tag's own FY (E138), a YTD or FY figure with no earlier
    one attributed against the group's quarters on the revenue calendar (E137, E138), and
    the group's quarters held to the group's FY figure (E138). The derived-Q4
    bookkeeping is left as it was: these series do not name the income statement's
    quarters."""
    keep = set(x.q4_derived)
    cal = getattr(at, "quarter_calendar", None)
    tags = _live_tags(x, ladder, at)
    es = [e for t, p in tags for e in x.entries(t, p) if e.get("start") and e.get("val") is not None]
    out = {}
    try:
        for t, p in tags:
            own = [e for e in x.entries(t, p) if e.get("start") and e.get("val") is not None]
            for d, v in _fy_capped(_ytd_quarters(x, t, p), _fy_figures(own)).items():
                if v is not None and (d not in out or v > out[d]):
                    out[d] = v
    finally:
        x.q4_derived.clear()
        x.q4_derived.update(keep)
    if cal:
        _attribute_ytd(out, es, cal)
    # the group's FY figure reads every tag of the group, a dead one too: AMAT's 2013
    # impairment year is filed only on AssetImpairmentCharges (FY $278M), dead since 2015,
    # beside GoodwillImpairmentLoss quarters of $224M + $224M
    _fy_capped(out, _fy_figures([e for t, p in _tag_units(ladder) for e in x.entries(t, p)
                                 if e.get("start") and e.get("val") is not None]))
    return {d: v for d, v in sorted(out.items(), reverse=True) if v}


def _annual_or_ytd_dated(x, ladder, at):
    """Annual series per fiscal year end, merged across the live tags, and for a fiscal
    year with no full-year value the largest year-to-date figure inside it. CELH's
    10-K carries no full-year M&A payment for 2025, only the 10-Q's $1.28B nine-month
    YTD, so the year it bought Alani Nu read as organic growth."""
    out = {}
    for t, p in _live_tags(x, ladder, at):
        for d, v in x.annual_series_dated(t, p):
            out.setdefault(d, v)
    for fy in at.fy_ends or []:
        if any(abs(_days(fy, d)) <= 7 for d in out):
            continue
        ytd = [e["val"] for t, p in _live_tags(x, ladder, at) for e in x.entries(t, p)
               if e.get("start") and e.get("val") is not None
               and 0 <= _days(e["end"], fy) <= 370 and 0 < _days(e["start"], fy) <= 380]
        if ytd:
            out[fy] = max(ytd)
    return [[d, out[d]] for d in sorted(out, reverse=True)]


def _annual_dated(x, ladder, at):
    return _or(x.annual_series_dated(t, p) for t, p in _live_tags(x, ladder, at))


def _trend_series(x, ladder, at):
    """First tag with >= 2 dated annual points, else [].

    Deliberately NOT a merge across tags: MSFT reports CostOfRevenue up to 2017 and
    CostOfGoodsAndServicesSold after, and a trend drawn across that break measures
    the accounting change, not the business."""
    for t, p in _live_tags(x, ladder, at):
        s = x.annual_series_dated(t, p)
        if len(s) >= 2:
            return s
    return []


def _quarters(x, ladder, at):
    return _or(x.quarters(t, p) for t, p in _live_tags(x, ladder, at))


def _latest_shares(x, ladder, at):
    """The newest share count. A 10-Q files two averages ending on the same day, the
    quarter's and the year-to-date's; the quarter's is the nearer to today's count (HCA
    2026-09-30: 217.2M against 222.2M over nine months of buybacks)."""
    e = next((e for e in (_newest_shortest(x, t, p) for t, p in _live_tags(x, ladder, at)) if e), None)
    return e.get("val") if e else None


def _newest_shortest(x, concept, prefer):
    es = x.entries(concept, prefer)
    if not es:
        return None
    end = max(e["end"] for e in es)
    return min((e for e in es if e["end"] == end), key=lambda e: _span(e) if e.get("start") else 0)


def _fresh(x, ladder, at):
    """Latest value among the ladder's tags measured CLOSEST TO THE PRESENT, within
    540d of the anchor. Ladder order breaks ties only.

    Date first, concept second: a balance-sheet stock must be read as near as possible
    to the period end of the flow it is divided by. ORCL files a combined debt tag
    annually and the split legs quarterly; ladder-first read debt off a 9-month-old
    balance sheet (-31%) and overstated ROIC by 5.5pp."""
    _, best = _fresh_pick(x, ladder, at)
    return best["val"] if best else None


def _fresh_pick(x, ladder, at):
    """(tag, entry) of the value _fresh reads, or (None, None)."""
    tag, best = None, None
    for t, p in _tag_units(ladder):
        e = x.latest(t, p)
        if not e or e.get("val") is None or not _recent(e.get("end"), at.ref_end):
            continue
        if best is None or (e.get("end") or "") > (best.get("end") or ""):
            tag, best = t, e
    return tag, best


# Damodaran's equity bridge adds non-operating assets the operating cash flows do not
# value: cross holdings in other companies (equity-method stakes, non-marketable equity,
# noncurrent marketable securities), at book (market value is not filed). Read as a share
# of total assets on the SAME balance sheet, so the number carries no currency and needs no
# FX step: the engine multiplies it by the (converted) total assets.
#
# Round 2 (review C8/C9). Filers tag these holdings very differently: MSFT files the
# aggregate LongTermInvestments (33.7B) with its equity-method (11.1B) and non-marketable
# (9.3B) parts beside it; ORCL files only the non-marketable equity (417M); NVDA its equity
# stakes as EquitySecuritiesFvNi; AAPL its noncurrent securities as
# MarketableSecuritiesNoncurrent. The rule, on ONE balance-sheet date:
#   * components = the sum of the disjoint groups below (inside a group the tags overlap,
#     so a group takes its largest value, never the sum);
#   * the aggregate line, when filed on that date and at least the components' sum, is the
#     reading (it already holds them); otherwise the components' sum is.
# The date: the newest balance sheet that carries a reading. A date that carries only the
# current equity-securities leg has no reading (the leg is only subtracted); it is skipped,
# never read as "nothing". When a line that made up the reading on an older date within a
# year (NONOP_AGGREGATE_WINDOW_DAYS) is not filed on the newest date at all (a 10-Q that
# re-tags only some lines), the lines present are read at their newest values and ONLY the
# missing line is carried forward from its latest date (round 4, review P2; round 3's rule
# kept the whole older reading, so a sale or an impairment never showed). Of an older
# aggregate, only the part the newest lines do not hold is carried (MSFT tagging
# LongTermInvestments only in its 10-K: 11.1B + 9.3B now + the 10-K's 6.5B of other
# securities). When the newest filing still tags the missing line for its comparative date,
# the line ended (sold or written off): it is zero now and nothing is carried. "Newest
# filing" is the newest balance sheet, the filing that files Assets at the freshest date
# (round 5, review Q3): when it tags no investment line for its own date, the newest date
# with a reading is older and each of its lines is carried from it, unless that filing
# tags the line only for its comparative date (a sold only stake reads 0). Only the
# lines that make up a reading count (review P1: a debt leg that
# MarketableSecuritiesNoncurrent subsumes is not missing when only the 10-K tags it). The
# provenance names every carried or ended line and every skipped date, and a Thai card
# flag names each carried or ended line (a short name, its amount with the filer's currency
# code, both dates; round 5, review Q6/Q7). An ended aggregate is not "sold": its flag says
# the newest filing no longer reports the total and which lines stand in for it.
# Round 6 (review R2/R4/R5/R6): the ended test covers EVERY filing whose own balance-sheet
# date lies after a line's last reading, up to the newest balance sheet (a stake sold in
# fiscal Q2 no longer comes back in the next fiscal year's Q1, whose comparative column is
# the new 10-K date); a line tagged at 0 there ended too, and the flag names the filing that
# showed it. The part of an older aggregate that is carried leaves out its parts that ended;
# an ended aggregate's own parts on that older date that did not end are carried in its
# place (on a stale date one omitted total no longer zeroes every cross holding).
NONOP_AGGREGATE_TAGS = ("LongTermInvestments",)
NONOP_EQUITY_METHOD = ("EquityMethodInvestments",
                       "InvestmentsInAffiliatesSubsidiariesAssociatesAndJointVentures",
                       "InvestmentsAccountedForUsingEquityMethod")      # ifrs-full
# IFRS splits the equity-method total into associates and joint ventures (round 3, review
# C8/N10: NVO files only InvestmentsInAssociatesAccountedForUsingEquityMethod, DKK 366M at
# 2025-12-31). The two are disjoint, so together they are one equity-method reading; the
# group takes the larger of that sum and any total tag. IFRS lines that can hold loans or
# receivables (OtherNoncurrentFinancialAssets, NoncurrentFinancialAssets, the amortised-cost
# and FVOCI financial-asset lines) are NOT read: they are not known to be cross holdings.
NONOP_IFRS_EQUITY_METHOD_PARTS = ("InvestmentsInAssociatesAccountedForUsingEquityMethod",
                                  "InvestmentsInJointVenturesAccountedForUsingEquityMethod")
NONOP_NONMARKETABLE = ("EquitySecuritiesWithoutReadilyDeterminableFairValueAmount",)
# Equity securities at fair value: the noncurrent leg when filed; the undivided total only
# when no current leg is filed (a current leg is subtracted, since current securities are
# cash, E81). Caveat: an undivided total that sits in current assets would also be in cash.
NONOP_EQUITY_FV_NONCURRENT = "EquitySecuritiesFvNiNoncurrent"
NONOP_EQUITY_FV_TOTAL = "EquitySecuritiesFvNi"
NONOP_EQUITY_FV_CURRENT = "EquitySecuritiesFvNiCurrent"
NONOP_DEBT_NONCURRENT = ("AvailableForSaleSecuritiesDebtSecuritiesNoncurrent",)
# MarketableSecuritiesNoncurrent can hold the noncurrent debt AND equity securities above,
# so the securities part is the larger of it and (debt + equity at fair value), never both.
NONOP_MARKETABLE_NONCURRENT = ("MarketableSecuritiesNoncurrent",)
NONOP_INVESTMENT_TAGS = (NONOP_AGGREGATE_TAGS + NONOP_EQUITY_METHOD
                         + NONOP_IFRS_EQUITY_METHOD_PARTS + NONOP_NONMARKETABLE
                         + (NONOP_EQUITY_FV_NONCURRENT, NONOP_EQUITY_FV_TOTAL,
                            NONOP_EQUITY_FV_CURRENT)
                         + NONOP_DEBT_NONCURRENT + NONOP_MARKETABLE_NONCURRENT)
NONOP_AGGREGATE_WINDOW_DAYS = 370     # a 52/53-week fiscal year back from the newest date
# The provenance written when the filer has a recent balance sheet but none of these lines
# in its own currency: the only case the card may say SEC data has no such line
# (domain.facts.NONOP_NONE_FILED, the same literal; sources may not import domain). Round 4
# (review P5): it read "no investment line filed", untrue when a line is filed only in
# another currency than total assets.
NONOP_NONE_FILED = "sec: no investment line the app reads"
# ... and when the only line on every recent date is the current equity-securities leg,
# which is a current asset, not a cross holding (round 3, review N1; domain.facts has the
# same literal).
NONOP_CURRENT_ONLY = "sec: only current equity securities filed"


# Which lines a reading is made of. Each line covers some of four disjoint holdings; the
# aggregate covers them all and MarketableSecuritiesNoncurrent covers both securities legs.
# A line on an older date is "missing" on the newest date only when none of the newest
# date's filed lines covers it (round 4, review P1: an unused line, such as a debt leg that
# MarketableSecuritiesNoncurrent subsumes, never makes a date partial).
_NONOP_COVERS = {
    "equity-method": frozenset({"equity-method"}),
    "non-marketable": frozenset({"non-marketable"}),
    "debt": frozenset({"debt"}),
    "equity-fv": frozenset({"equity-fv"}),
    "marketable": frozenset({"debt", "equity-fv"}),
    "aggregate": frozenset({"equity-method", "non-marketable", "debt", "equity-fv"}),
}
_NONOP_KIND_TAGS = {
    "equity-method": NONOP_EQUITY_METHOD + NONOP_IFRS_EQUITY_METHOD_PARTS,
    "non-marketable": NONOP_NONMARKETABLE,
    "debt": NONOP_DEBT_NONCURRENT,
    "equity-fv": (NONOP_EQUITY_FV_NONCURRENT, NONOP_EQUITY_FV_TOTAL),
    "marketable": NONOP_MARKETABLE_NONCURRENT,
    "aggregate": NONOP_AGGREGATE_TAGS,
}


class _NonopReading:
    """The cross holdings filed on one date: `value` (None when the date carries no
    reading), `filed` ({line kind: (value, tags)}, every line filed on the date), `used`
    (the line kinds the value is made of, in order) and `note` (an aggregate below its
    components)."""

    def __init__(self, value, filed, used, note=None):
        self.value, self.filed, self.used, self.note = value, filed, used, note

    def tags(self, kinds=None):
        return [self.filed[k][1] for k in (self.used if kinds is None else kinds)]


def _nonop_combine(filed):
    """(value, used kinds, aggregate-below-components amounts or None) from {kind: (value,
    tags)}: the components are the disjoint lines summed (the securities part is the larger
    of MarketableSecuritiesNoncurrent and its two legs, never both); the aggregate, when
    filed and at least the components, is the value instead."""
    parts, used = [], []
    for k in ("equity-method", "non-marketable"):
        if k in filed:
            parts.append(filed[k][0])
            used.append(k)
    split = [k for k in ("debt", "equity-fv") if k in filed]
    split_sum = sum(filed[k][0] for k in split)
    if "marketable" in filed and filed["marketable"][0] >= split_sum:
        parts.append(filed["marketable"][0])
        used.append("marketable")
    elif split:
        parts.append(split_sum)
        used += split
    comp = sum(parts) if parts else None
    if "aggregate" not in filed:
        return comp, used, None
    agg = filed["aggregate"][0]
    if comp is None or agg >= comp:
        return agg, ["aggregate"], None
    return comp, used, (agg, comp)


def _nonop_reading(vals, date, ccy=None):
    """The cross holdings filed on `date` (a _NonopReading).
    `vals` is {tag: {date: value}}, values already matched to `date`; `ccy` (the filer's
    currency) labels the amounts in the card note."""
    def at(tag):
        v = vals.get(tag, {}).get(date)
        return v if isinstance(v, (int, float)) and v >= 0 else None

    def group(tags):
        hits = [(at(t), t) for t in tags if at(t) is not None]
        return max(hits) if hits else (None, None)

    def equity_method():
        hits = [(at(t), t) for t in NONOP_EQUITY_METHOD if at(t) is not None]
        legs = [(at(t), t) for t in NONOP_IFRS_EQUITY_METHOD_PARTS if at(t) is not None]
        if legs:
            hits.append((sum(v for v, _ in legs), " + ".join(t for _, t in legs)))
        return max(hits) if hits else (None, None)

    filed = {}
    eq_fv, eq_tag = at(NONOP_EQUITY_FV_NONCURRENT), NONOP_EQUITY_FV_NONCURRENT
    if eq_fv is None and at(NONOP_EQUITY_FV_TOTAL) is not None:
        cur = at(NONOP_EQUITY_FV_CURRENT)
        eq_fv = max(0, at(NONOP_EQUITY_FV_TOTAL) - (cur or 0))
        eq_tag = NONOP_EQUITY_FV_TOTAL + (" - " + NONOP_EQUITY_FV_CURRENT if cur else "")
    for kind, (v, t) in (("equity-method", equity_method()),
                         ("non-marketable", group(NONOP_NONMARKETABLE)),
                         ("debt", group(NONOP_DEBT_NONCURRENT)),
                         ("equity-fv", (eq_fv, eq_tag)),
                         ("marketable", group(NONOP_MARKETABLE_NONCURRENT)),
                         ("aggregate", group(NONOP_AGGREGATE_TAGS))):
        if v is not None:
            filed[kind] = (v, t)
    value, used, small = _nonop_combine(filed)
    note = None
    if small:
        # Review N12: an aggregate below its components cannot hold them all; it may be a
        # separate line (long-term debt securities beside an equity-method stake). The
        # larger (the components) is read, and the card says the reading may be a lower bound.
        note = ("non-operating investments: %s %s is smaller than its components' sum %s on %s - "
                "the larger (the components) is used; the aggregate may be a separate line, so "
                "cross holdings may be understated" % (filed["aggregate"][1], _fmt_amount(small[0], ccy),
                                                       _fmt_amount(small[1], ccy), date))
    return _NonopReading(value, filed, used, note)


def _fmt_amount(v, ccy=None):
    """A filed amount in the filer's own currency, short: 33.68B, 417M (an amount below
    one million, as in a hand-built test, in units: 417), followed by the currency code
    when given (round 5, review Q7: "2.00B DKK", not a bare figure on a card whose other
    numbers are dollars)."""
    if abs(v) >= 1e9:
        s = "%.2fB" % (v / 1e9)
    else:
        s = "%.0fM" % (v / 1e6) if abs(v) >= 1e6 else "%.0f" % v
    return "%s %s" % (s, ccy) if ccy else s


_TH_MONTHS = ("ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
              "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค.")


def _th_date(d):
    """"2025-05-31" -> "31 พ.ค. 2025", the dashboard's date style (static/js/strip.js
    thDay) with the year always shown: the two dates of a cross-holdings flag can be in
    different years."""
    try:
        y, m, day = (int(p) for p in str(d)[:10].split("-"))
        return "%d %s %d" % (day, _TH_MONTHS[m - 1], y)
    except (ValueError, IndexError):
        return str(d)


# The card's Data-tab flags about cross holdings (round 5, review Q6/Q7/X5): Thai, a short
# name for each line kind instead of the raw XBRL tag, the amount with its currency code.
NONOP_TH = "เงินลงทุนนอกธุรกิจหลัก: "
_NONOP_KIND_TH = {
    "equity-method": "เงินลงทุนในบริษัทร่วม",
    "non-marketable": "หุ้นที่ไม่มีราคาตลาด",
    "debt": "หลักทรัพย์หนี้ AFS ส่วนไม่หมุนเวียน",
    "equity-fv": "หุ้นมูลค่ายุติธรรมส่วนไม่หมุนเวียน",
    "marketable": "หลักทรัพย์ส่วนไม่หมุนเวียน",
    "aggregate": "ยอดรวมเงินลงทุนระยะยาว",
}


def _nonop_facts(x, unit, tags):
    """The instant facts of `tags` in `unit` (periodic reports only, as entries() reads)."""
    for t in tags:
        node = x.ns.get(t) or {}
        for e in (node.get("units") or {}).get(unit) or ():
            if (e.get("end") and not e.get("start") and e.get("val") is not None
                    and (not x.periodic_only or _periodic(e, x.foreign))):
                yield e


def _nonop_filing_dates(x, unit):
    """{accession number: the filing's own balance-sheet date}: the newest date at which
    the filing files Assets or an investment line (periodic reports only). A filing that
    files only comparative-column facts and no Assets has no known own date beyond them, so
    it is never read as showing a later line ended."""
    own = {}
    facts = [e for u in ((x.ns.get("Assets") or {}).get("units") or {}).values() for e in u
             if e.get("end") and not e.get("start")
             and (not x.periodic_only or _periodic(e, x.foreign))]
    facts += list(_nonop_facts(x, unit, NONOP_INVESTMENT_TAGS))
    for e in facts:
        a = e.get("accn")
        if a and e["end"] > own.get(a, ""):
            own[a] = e["end"]
    return own


def _nonop_end_evidence(x, unit, kind, after, upto, own):
    """The evidence that line `kind`, last read at `after`, ended before `upto` (round 6,
    review R2): (filing date, comparative date) of the EARLIEST filing whose own balance-
    sheet date is after `after` (+6 days) and up to `upto` (+6 days) that tags the line
    only for an earlier date (it still shows the line for a prior period but no longer for
    its own: sold or written off), or (filing date, None) for one that tags it at 0 for its
    own date. None when no such filing exists.

    Round 5 looked only at the newest balance sheet and at the filing of the date read, so a
    stake sold in fiscal Q2 read 0 through Q2, Q3 and the 10-K and then came back at its old
    value in the next Q1, whose comparative column (the new 10-K date) no longer names it."""
    hits = []
    by_accn = {}
    for e in _nonop_facts(x, unit, _NONOP_KIND_TAGS[kind]):
        if e.get("accn"):
            by_accn.setdefault(e["accn"], []).append(e)
    for accn, es in by_accn.items():
        d = own.get(accn)
        if not d or _days(after, d) <= 6 or _days(upto, d) > 6:
            continue
        mine = [e for e in es if abs(_days(e["end"], d)) <= 6]
        if mine:
            if all(e["val"] == 0 for e in mine):
                hits.append((d, None))
            continue
        earlier = [e["end"] for e in es if _days(e["end"], d) > 6]
        if earlier:
            hits.append((d, max(earlier)))
    return min(hits, key=lambda h: h[0]) if hits else None


def _newest_balance_sheet(x, unit, at):
    """(date, accession numbers) of the newest balance sheet: the freshest Assets within
    540 days of the anchor (the date _fresh reads the denominator at) and the filing(s)
    that file Assets at that date. (None, set()) when there is none."""
    a = x.latest("Assets")
    end = a.get("end") if a else None
    if not end or not _recent(end, at.ref_end):
        return None, set()
    accns = {e.get("accn") for u in ((x.ns.get("Assets") or {}).get("units") or {}).values()
             for e in u if e.get("end") == end and not e.get("start") and e.get("accn")
             and (not x.periodic_only or _periodic(e, x.foreign))}
    return end, accns


def _share_of_assets(x, ladder, at):
    """Cross holdings over total assets (rule above), or None.

    Sets at.nonop_source to what was read ("<tags> at <date>", any line carried from an
    older date, any line counted as ended, and any newer date skipped and why), to
    NONOP_NONE_FILED when the filer has a recent balance sheet but none of the tags in its
    own currency (review C10), or to NONOP_CURRENT_ONLY when the only line filed is the
    current equity-securities leg (review N1). A line carried from an older date, or
    counted as 0 because it ended, also raises a card flag (Thai) that names it, its amount
    and both dates (round 4, review P2; round 5, review Q6/Q7)."""
    assets_ccy = x.currency("Assets")
    vals = {}
    for t, p in _tag_units(ladder):
        # The ratio carries no currency only when both lines are in the same one. A tag
        # that also carries facts in another currency is read in the assets' currency
        # (round 4, review P5: NVO's associates in DKK beside USD convenience facts).
        if assets_ccy:
            node_units = ((x.ns.get(t) or {}).get("units") or {})
            if not node_units.get(assets_ccy):
                continue
            p = (assets_ccy,)
        got = {d: v for d, v in x.instants(t, p).items()
               if v is not None and _recent(d, at.ref_end)}
        if got:
            vals[t] = got
    dates = sorted({d for got in vals.values() for d in got}, reverse=True)
    if not dates:
        assets_now = x.latest("Assets")
        if assets_now and _recent(assets_now.get("end"), at.ref_end):
            at.nonop_source = NONOP_NONE_FILED
        return None

    def matched(date):
        out = {}
        for t, got in vals.items():
            if date in got:
                out[t] = {date: got[date]}
            else:
                near = [(abs(_days(date, d)), d) for d in got if abs(_days(date, d)) <= 6]
                if near:
                    out[t] = {date: got[min(near)[1]]}
        return out

    readings = {d: _nonop_reading(matched(d), d, assets_ccy) for d in dates}
    skipped, pick = [], None
    for d in dates:
        if readings[d].value is None:
            skipped.append("%s skipped: only %s (a current asset)" % (d, NONOP_EQUITY_FV_CURRENT))
            continue
        pick = d
        break
    if pick is None:
        at.nonop_source = NONOP_CURRENT_ONLY
        return None
    r = readings[pick]
    # The denominator only carries the currency: it is the total_assets field itself (the
    # freshest Assets), which the engine multiplies back, so the bridge adds exactly the
    # filed book value. Dividing an older reading by that date's assets would scale it by
    # the asset growth since (ORCL's 417M of 2025-05-31 read as 0.61B).
    a = _fresh(x, ("Assets",), at)
    if not a or a <= 0:
        return None
    unit = assets_ccy or "USD"
    # Round 5 (review Q3): the "ended" test runs against the newest balance sheet (the
    # filing that files Assets at the freshest date), not only the filing of the date that
    # was read. When that filing tags no investment line for its own date, the newest date
    # with a reading is an older one (the 10-K's) and its lines are read as carried from
    # it; a line a later filing still tags for its comparative date ended and is 0 (a sold
    # stake that was the filer's only line read at its old value, and the proceeds sat in
    # the fresh cash: counted twice).
    bs_date, bs_accns = _newest_balance_sheet(x, unit, at)
    stale = bool(bs_date and bs_accns and _days(pick, bs_date) > 6)
    newest = bs_date if stale else pick
    # Round 6 (review R2): before a line is carried from its last reading, EVERY filing
    # whose own balance-sheet date lies after that reading, up to the newest balance sheet,
    # is checked. One that tags the line only for an earlier date (or at 0) shows it ended:
    # 0, never carried, and the flag names that filing. Round 5 looked only at the newest
    # filing and at pick's, so a stake sold in fiscal Q2 came back at its old value in the
    # next fiscal year's Q1, whose comparative column (the new 10-K date) no longer names it.
    own = _nonop_filing_dates(x, unit)
    evidence = {}

    def ended_by(kind, date):
        if (kind, date) not in evidence:
            evidence[kind, date] = _nonop_end_evidence(x, unit, kind, date, newest, own)
        return evidence[kind, date]

    def same(d1, d2):
        return abs(_days(d1, d2)) <= 6

    extra = []                  # provenance parts
    flags = []                  # card flags (Thai) for the carried and ended lines
    th_new = _th_date(newest)

    def end_line(kind, tag, old, date, ev, parts=((), None)):
        """A line `ev` = (filing date, its comparative date or None for a 0) shows ended:
        0. The flag names the filing that showed it (round 6, review R5: it named the newest
        filing and dated the old reading as if it were that filing's comparative column). An
        aggregate is not "sold": the filing stopped reporting the total, and the lines the
        newest filing tags, or the older date's own parts of it (`parts`: kinds and their
        sum, carried), stand in for it (round 5, review Q6; round 6, review R6)."""
        fdate, comp = ev
        name, amt = _NONOP_KIND_TH[kind], _fmt_amount(old, unit)
        th_f, th_old = _th_date(fdate), _th_date(date)
        if comp is None:
            how_en = "%s tagged at 0 at %s" % (tag, fdate)
        else:
            how_en = "%s tagged for an earlier date but not at %s in the same filing" % (tag, fdate)
        if comp is None:
            paren = "ค่าล่าสุดก่อนหน้า งบ %s: %s" % (th_old, amt)
        elif same(comp, date):
            paren = "งบ %s: %s" % (th_old, amt)
        else:
            paren = "งบ %s; ค่าล่าสุดคืองบ %s: %s" % (_th_date(comp), th_old, amt)
        here = "งบนี้" if same(fdate, newest) else "งบ %s " % th_new      # "งบ 28 ก.พ. 2026 แท็ก"
        if kind == "aggregate":
            lines = [] if stale else [k for k in r.used if k != "aggregate"]
            p_used, p_val = parts
            said = []
            if lines:
                said.append("the lines filed at %s are used" % newest)
            if p_used:
                said.append("its parts filed at %s are carried" % date)
            extra.append("%s: counted as 0 (the total is no longer reported; %s)"
                         % (how_en, " and ".join(said) if said
                            else "no other line is filed, so nothing stands in for it"))
            instead = []
            if lines:
                instead.append("ใช้บรรทัดที่%sแท็กแทน (%s รวม %s)" % (
                    here, " + ".join(_NONOP_KIND_TH[k] for k in lines), _fmt_amount(r.value, unit)))
            if p_used:
                instead.append("ยกบรรทัดย่อยจากงบ %s แทน (%s รวม %s)" % (
                    th_old, " + ".join(_NONOP_KIND_TH[k] for k in p_used), _fmt_amount(p_val, unit)))
            instead = (" และ".join(instead) + " ส่วนอื่นของยอดรวมเดิมนับเป็น 0" if instead
                       else "%sไม่แท็กบรรทัดเงินลงทุนอื่นแทน จึงนับเป็น 0" % here)
            if comp is None:
                flags.append(NONOP_TH + "งบ %s แท็ก%sเป็น 0 (%s) — %s" % (th_f, name, paren, instead))
            else:
                flags.append(NONOP_TH + "งบ %s ไม่รายงาน%sแล้ว (มีเฉพาะงวดเปรียบเทียบ %s) — %s"
                             % (th_f, name, paren, instead))
            return
        extra.append("%s: counted as 0 (sold or written off)" % how_en)
        if comp is None:
            flags.append(NONOP_TH + "%s นับเป็น 0 — งบ %s แท็กบรรทัดนี้เป็น 0 (%s) "
                         "จึงถือว่าขายหรือตัดออกแล้ว" % (name, th_f, paren))
        else:
            flags.append(NONOP_TH + "%s นับเป็น 0 — งบ %s แสดงบรรทัดนี้เฉพาะงวดเปรียบเทียบ "
                         "(%s) ไม่มีใน%s จึงถือว่าขายหรือตัดออกแล้ว"
                         % (name, th_f, paren, "งวดนี้" if same(fdate, newest) else "งวดนั้น"))

    def carry(kind, tag, part, date, whole=True, net=False):
        """`whole`: the line's own value; else the rest of a multi-line kind (an aggregate)
        that the newest lines do not hold; `net`: less its parts that ended (round 6,
        review R4)."""
        label = tag if whole and not net else "rest of %s" % tag
        extra.append("+ %s %s carried from %s (not tagged at %s)"
                     % (label, _fmt_amount(part), date, newest))
        name = _NONOP_KIND_TH[kind]
        if not whole and net:
            name = ("ส่วนอื่นของ%s (ส่วนที่บรรทัดในงบ %s ไม่ครอบคลุม หักบรรทัดที่นับเป็น 0 แล้ว)"
                    % (name, th_new))
        elif not whole:
            name = "ส่วนอื่นของ%s (ส่วนที่บรรทัดในงบ %s ไม่ครอบคลุม)" % (name, th_new)
        elif net:
            name = "ส่วนอื่นของ%s (หักบรรทัดที่นับเป็น 0 แล้ว)" % name
        flags.append(NONOP_TH + "%s %s ยกมาจากงบ %s — งบ %s ไม่ได้แท็กบรรทัดนี้ "
                     "ส่วนนี้อาจไม่เป็นปัจจุบัน" % (name, _fmt_amount(part, unit),
                                                 _th_date(date), th_new))

    value, counted, covered = 0, [], frozenset()

    def take(k, re_, e):
        """Line k of the reading `re_` at the older date e, missing at the newest date:
        carried, unless a later filing shows it ended. Of a multi-line kind (an aggregate),
        only the part the newer lines do not hold is carried, less its parts that ended
        (review R4); when the multi-line kind itself ended, its own parts on date e that
        did not end are carried instead (review R6)."""
        nonlocal value, covered
        cov = _NONOP_COVERS[k]
        old, tag = re_.filed[k]
        overlap = cov & covered
        sub = ({j: re_.filed[j] for j in re_.filed
                if j != k and _NONOP_COVERS[j] <= cov - overlap} if len(cov) > 1 else {})
        gone = {j: v for j, v in sub.items() if ended_by(j, e)}
        g_v, g_used, _ = _nonop_combine(gone)
        ev = ended_by(k, e)
        if ev:
            live = {j: v for j, v in sub.items() if j not in gone}
            l_v, l_used, _ = _nonop_combine(live)
            covered |= cov
            end_line(k, tag, old, e, ev, (l_used, l_v))
            for j in g_used:
                end_line(j, gone[j][1], gone[j][0], e, ended_by(j, e))
            for j in l_used:
                counted.append((_NONOP_COVERS[j], live[j][0]))
                value += live[j][0]
                carry(j, live[j][1], live[j][0], e)
            return
        part, whole = old, True
        if overlap:
            # Only the part of an older aggregate the newest lines do not hold is
            # carried: the older date's own lines for that part when it filed them,
            # else what the newer date already counts there.
            sub_v, sub_used, _ = _nonop_combine(
                {j: re_.filed[j] for j in re_.filed if j != k and _NONOP_COVERS[j] <= overlap})
            if sub_v is not None and frozenset().union(
                    *(_NONOP_COVERS[j] for j in sub_used)) == overlap:
                base = sub_v
            else:
                base = sum(v for c, v in counted if c <= overlap)
            part, whole = max(0, old - base), False
        for j in g_used:
            end_line(j, gone[j][1], gone[j][0], e, ended_by(j, e))
        if g_v:
            part = max(0, part - g_v)
        covered |= cov
        if part <= 0:
            return
        counted.append((cov - overlap, part))
        value += part
        carry(k, tag, part, e, whole, bool(g_v))

    if stale:
        # Nothing is filed at the newest date: each line of the older reading is carried,
        # unless a filing after it shows it ended.
        for k in r.used:
            take(k, r, pick)
        head = "no investment line at %s" % newest
    else:
        value = r.value
        counted = [(_NONOP_COVERS[k], r.filed[k][0]) for k in r.used]
        head = "%s at %s" % (" + ".join(r.tags()), pick)
    covered = frozenset().union(*(_NONOP_COVERS[k] for k in r.filed))
    for e in dates:
        re_ = readings[e]
        if e >= pick or re_.value is None or _days(e, pick) > NONOP_AGGREGATE_WINDOW_DAYS:
            continue
        for k in re_.used:
            if _NONOP_COVERS[k] <= covered:
                continue
            take(k, re_, e)
    at.nonop_source = head + "".join("; " + s for s in extra + skipped)
    if r.note:
        at.notes.append(r.note)
    at.notes.extend(flags)
    return round(value / a, 6)


PRIOR_TOLERANCE_DAYS = 45


def _year_before(dates, current):
    """The date in `dates` nearest one year before `current`, within 45 days, or None.

    "Prior year" means the same balance-sheet date a year earlier, so a change sits
    beside the year-over-year growth it is compared with. The newest instant of the
    previous calendar year was 3 to 6 months back for a quarterly filer, and for UNH
    an equity figure from 2014."""
    if not current:
        return None
    target = _date(current) - dt.timedelta(days=365)
    best = None
    for d in dates:
        gap = abs((_date(d) - target).days)
        if gap <= PRIOR_TOLERANCE_DAYS and (best is None or gap < best[0]):
            best = (gap, d)
    return best[1] if best else None


def _instants(x, t, p):
    return {e["end"]: e["val"] for e in x.entries(t, p)
            if not e.get("start") and e.get("val") is not None}


def _prior_year(x, ladder, at):
    """The balance-sheet value one year before the current one (_fresh's date), from
    the first live tag that filed it."""
    pick = _prior_pick(x, ladder, at)
    if pick and pick[3]:
        at.prior_fallbacks.add(pick[0])
    return pick[2] if pick else None


def _prior_pick(x, ladder, at):
    """(tag, date, value, whether it is the fiscal-year-end stand-in) or None."""
    live = _live_tags(x, ladder, at)
    current = max((x.latest_end(t, p) for t, p in live), default=None)
    for t, p in live:
        series = _instants(x, t, p)
        d = _year_before(series, current)
        if d:
            return t, d, series[d], False
    # not filed a year back (quarter-end instants are optional): the previous fiscal
    # year-end balance, which every 10-K carries, rather than nothing
    fy = next((e for e in at.fy_ends if current and _days(e, current) > 60), None)
    if fy:
        for t, p in live:
            series = _instants(x, t, p)
            near = [e for e in series if abs(_days(e, fy)) <= 7]
            if near:
                return t, near[0], series[near[0]], True
    return None


def _total_else_legs(rule):
    """Rule over (total ladder, *leg ladders): the filed total, else the sum of legs."""
    def read(x, ladders, at):
        total, *legs = ladders
        return rule(x, total, at) or _sum(*(rule(x, leg, at) for leg in legs))
    return read


def _depreciation_amortization(x, ladders, at):
    """The largest filed total, unless none is live or it is below depreciation alone (MCD's
    DepreciationDepletionAndAmortization is one segment line): then depreciation plus
    intangible amortization. ABBV, AVGO, ORCL and MSFT tag only those two legs."""
    totals, dep_tags, amort_tags, last_resort = ladders
    total, dep = _ttm_max(x, totals, at), _ttm(x, dep_tags, at)
    if total and total >= (dep or 0):
        return total
    if dep:
        return dep + (_ttm(x, amort_tags, at) or 0)
    return _ttm(x, last_resort, at)


def _ltd_relations(by_date):
    """[(date, is_total)] on the dates where this filer tagged LongTermDebt, a
    noncurrent figure and a current one together and LongTermDebt equals either
    noncurrent + current (its total) or the noncurrent figure alone."""
    out = []
    for d, on in sorted(by_date.items()):
        tot = on.get("LongTermDebt")
        nc = DEBT_NONCURRENT.read(on)[0]
        cur = on.get("DebtCurrent")
        cur = cur if cur is not None else DEBT_MATURITIES.read(on)[0]
        if not tot or nc is None or not cur:
            continue
        if abs(tot - nc - cur) <= 0.01 * abs(tot):
            out.append((d, True))
        elif abs(tot - nc) <= 0.01 * abs(tot):
            out.append((d, False))
    return out


LTD_RELATION_DAYS = 730


def _ltd_is_total(relations, d):
    """Whether LongTermDebt on date `d` is the total: the relation on the nearest date
    within two years that shows it, else the noncurrent line. TSLA's LongTermDebt was
    its total in 2011-12 and has been its noncurrent line since (5,535M beside 2,343M
    DebtCurrent at 2024-12-31); PANW's FY2022 LongTermDebt is its total, all current."""
    near = [(abs(_days(d, r)), tot) for r, tot in relations if abs(_days(d, r)) <= LTD_RELATION_DAYS]
    return min(near)[1] if near else False


class _DebtBook:
    """Every debt fact of one filer, by balance-sheet date, read once (x.debt_book()).

    on:      {date: {concept: value}}, debt concepts and the discount (x.instants: an
             annual report's figure over a 10-Q comparative for the same date)
    interest: dates with interest payable filed (INTEREST_PAYABLE)
    sheets:  dates a balance sheet was filed for (BALANCE_SHEET_TAGS)

    read(d) is the one debt rule for total_debt, total_debt_prior and every IC year (S5):
    debt_on over the concepts filed on d, or None when no debt line is filed on d while
    interest payable is (the debt is in extension concepts)."""

    def __init__(self, x):
        self.on = {}
        for c in DEBT_CONCEPTS + DEBT_DISCOUNT:
            for d, v in x.instants(c).items():
                self.on.setdefault(d, {})[c] = v
        self.interest = {d for c in INTEREST_PAYABLE for d, v in x.instants(c).items() if v}
        self.unread = {}             # {date: concepts}: debt filed where the tree does not read it
        for c in UNREAD_DEBT:
            for d, v in x.instants(c).items():
                if v:
                    self.unread.setdefault(d, []).append(c)
        # a debt figure filed for the date outside a periodic report (HIMS: DebtCurrent 1.5M at
        # 2019-12-31 in an 8-K only; its 10-K line "Term loan, current" is untagged)
        for c in BORROWING_CONCEPTS:
            for e in _units(x.ns.get(c), USD)[0] or ():
                if not e.get("start") and e.get("val") and e.get("end") and not _periodic(e, x.foreign):
                    self.unread.setdefault(e["end"], []).append(c + " (%s)" % e.get("form"))
        self.readable = any(BORROWING_CONCEPTS & set(on) for on in self.on.values())

        self.sheets = {d for c in BALANCE_SHEET_TAGS for d in x.instants(c)}
        self.lease_interest = {e["end"] for c in LEASE_INTEREST for e in x.entries(c)
                               if e.get("start") and e.get("val") and 340 <= _span(e) <= 380}
        self.leases_in_debt = x.cik in FIN_LEASE_IN_DEBT
        self.cik = x.cik
        # LongTermDebt's relation (total or noncurrent) is learnt per kind of report and read
        # for the kind the date's LongTermDebt came from (E73): Biogen's 10-K tags it as the
        # total (6,295.8M = 4,547.2 + 1,748.6 at 2024-12-31), its 10-Qs as the noncurrent line
        # (4,547.2M for the same date; 7,292.0M beside 400.0M current at 2026-09-30).
        self.ltd_annual = {d: k[0] for d, (k, _) in x.instant_picks("LongTermDebt").items()}
        self.relations = {}
        for annual in (True, False):
            by_date = {}
            for c in DEBT_CONCEPTS:
                for d, (_, v) in x.instant_picks(c, annual=annual).items():
                    by_date.setdefault(d, {})[c] = v
            self.relations[annual] = _ltd_relations(by_date)

    def dates(self, concepts):
        return {d for d, on in self.on.items() if concepts & set(on)}

    def near(self, dates, d, tol_days):
        """`d` if in `dates`, else the nearest within tol_days, else None."""
        if d in dates:
            return d
        hit = min(((abs(_days(d, e)), e) for e in dates if abs(_days(d, e)) <= tol_days), default=None)
        return hit[1] if hit else None

    def untagged(self, d, tol_days=6):
        """No borrowing read on d, yet the filer shows debt there. Returns the Thai reason, or None.

        A borrowing line filed non-zero on d is read. Otherwise d is unread when: a debt
        balance outside the ladders (UNREAD_DEBT) is filed non-zero near d at a filer the
        ladders read elsewhere, even beside a line filed at 0 (UTHR 2024: LinesOfCreditCurrent
        300M, LongTermLineOfCredit 0; E74); no borrowing line is filed and interest payable is;
        or no debt concept at all is filed and the year ending on d paid finance-lease
        interest (REGN FY2017, E74)."""
        ext = DEBT_IN_EXTENSION.get(self.cik)
        if ext and d >= ext[0]:
            return "หนี้บางส่วนอยู่ในแท็กเฉพาะของผู้ยื่นที่ companyfacts ไม่มี (%s)" % ext[1]
        on = self.on.get(d, {})
        filed = BORROWING_CONCEPTS & set(on)
        if any(on[c] for c in filed):
            return None
        u = self.readable and self.near(self.unread, d, tol_days)
        if u:
            return "ผู้ยื่นแท็กหนี้ไว้ใน %s ซึ่งระบบไม่อ่านเป็นมูลค่า" % ", ".join(sorted(set(self.unread[u])))
        if filed:
            return None
        if self.near(self.interest, d, tol_days):
            return "มีดอกเบี้ยค้างจ่าย (InterestPayable) แต่ไม่มีแท็กหนี้ที่ระบบอ่านเป็นมูลค่า"
        if not on and self.near(self.lease_interest, d, tol_days):
            return "มีดอกเบี้ยสัญญาเช่าการเงินในปีที่สิ้นสุด ณ วันนี้ แต่ไม่มีแท็กหนี้หรือสัญญาเช่าที่ระบบอ่านได้"
        return None

    def read(self, d):
        if self.untagged(d):
            return None, ()
        return debt_on(self.on.get(d, {}), self.ltd_is_total(d), self.leases_in_debt)

    def ltd_is_total(self, d):
        """_ltd_is_total over the relations of the kind of report d's LongTermDebt came from."""
        return _ltd_is_total(self.relations[self.ltd_annual.get(d, True)], d)


def _total_debt(x, ladders, at, prior=False):
    """Total debt read off ONE balance-sheet date by _DebtBook.read: the newest date with a
    long-term or combined figure (with `prior`, the date a year before it); a filer with
    no long-term concept is read off its newest current-debt date, and a filer with
    finance leases only off its newest lease date (INCY: leases are its debt, as they are
    in its invested capital). Ford, whose borrowings are in extension concepts, reads None.

    The legs must never be summed across dates. ORCL files the combined amount
    annually (92.6B @ 2025-05-31) and the legs quarterly (134.6B @ 2026-02-28); either
    shortcut understated debt by 31%, which flowed into invested capital, net debt,
    EV and every multiple."""
    book = x.debt_book()
    days = 540 + (400 if prior else 0)
    recent = {d for d in book.on if _recent(d, at.ref_end, days=days)}
    dates = sorted((recent & book.dates(LONG_DEBT_CONCEPTS)) or (recent & book.dates(BORROWING_CONCEPTS))
                   or (recent & book.dates(LEASE_CONCEPTS)), reverse=True)
    if prior and dates:
        d0 = _year_before(dates, dates[0])
        dates = [d0] if d0 else []
    for d in dates:
        why = book.untagged(d)
        if why:
            at.notes.append("หนี้สินรวม%s ณ %s ไม่ทราบ: %s (ไม่ใช้ 0 หรือค่าสัญญาเช่าการเงินอย่างเดียวแทน)"
                            % (" ปีก่อน" if prior else "", d, why))
        return book.read(d)[0]
    return None


def _cash_and_securities(x, ladders, at, prior=False):
    """Cash plus short-term marketable securities, read off ONE balance-sheet date.

    The filed combined amount wins on its date; otherwise cash plus the first
    securities tag filed on that SAME date. Legs from different dates are never
    summed: NVDA's MarketableSecuritiesCurrent stops in 2025 while its cash is 2026."""
    combined, cash_tags, sti_tags = ladders

    def by_end(tags):
        out = {}
        for tag in tags:
            for e in x.entries(tag):
                d, v = e.get("end"), e.get("val")
                if d and v is not None and not e.get("start") and d not in out and _recent(d, at.ref_end):
                    out[d] = v
        return out

    comb, cash, sti = by_end(combined), by_end(cash_tags), by_end(sti_tags)
    dates = sorted(set(comb) | set(cash), reverse=True)
    if prior and dates:
        # the same date rule as every other *_prior field (one year before the
        # current balance sheet), so prior invested capital is read off one date
        d0 = _year_before(dates, dates[0])
        dates = [d0] if d0 else []
    for d in dates:
        return comb[d] if d in comb else cash[d] + sti.get(d, 0)
    return None


def _leases(x, ladders, at, prior=False):
    """Operating leases read off ONE balance-sheet date (with `prior`, the date a year
    before it): the total filed on that date, else noncurrent + current filed on it.

    "Total else legs" read each from its own newest date. BJ's OperatingLeaseLiability
    of 93.6M at 2026-07-31 is a footnote figure beside the 2,144M balance sheet of
    2026-08-01; DG and EBAY file the total only in the 10-K, so a nine-month-old
    total beat this quarter's legs.

    A date with the noncurrent leg alone is incomplete when the filer files a current
    leg elsewhere: BIIB's and HCA's 10-Qs leave the current part untagged (HCA 1.93B
    noncurrent against a 2.21B total). The newest complete date is read instead, and a
    flag says it is older than the balance sheet."""
    window = 540 + (400 if prior else 0)

    def by_end(tags):
        out = {}
        for tag in tags:
            for e in x.entries(tag):
                d, v = e.get("end"), e.get("val")
                if (d and v is not None and not e.get("start") and d not in out
                        and _recent(d, at.ref_end, days=window)):
                    out[d] = v
        return out

    total, non, cur = (by_end(tags) for tags in ladders)
    dates = sorted(set(total) | {d for d in non if d in cur or not cur}, reverse=True)
    if prior and dates:
        d0 = _year_before(dates, dates[0])
        if d0 is None:
            # no balance filed a year back: the previous fiscal year end, as _prior_year
            fy = next((e for e in at.fy_ends if _days(e, dates[0]) > 60), None)
            d0 = next((d for d in dates if fy and abs(_days(d, fy)) <= 7), None)
            if d0:
                at.prior_fallbacks.add("operating leases")
        dates = [d0] if d0 else []
    for d in dates:
        newest = max(non, default=d)
        if not prior and newest > d:
            at.notes.append("operating leases from %s, the latest date with the current part "
                            "filed (noncurrent alone at %s)" % (d, newest))
        return total[d] if d in total else _sum(non.get(d), cur.get(d))
    return None


def _ic_components(x, ladders, at, tol_days=6):
    """{FY_end: {"equity", "debt", "cash", "lt_source"}} at the income-statement
    year-ends, for the per-year ROIC series.

    A year is returned ONLY when every leg is filed: invested capital from a partial
    balance sheet reads as a real change in the capital base. Debt is _DebtBook.read at
    each year-end (lt_source names the concepts used). A year-end with no debt concept
    filed is debt-free (0) when a balance sheet was filed for it and no borrowing was
    interest payable is filed for it (AXON FY2019-21, TTWO FY2020-21); without a balance
    sheet it is a filing gap, and with interest payable the debt is untagged (Ford): left out."""
    (eq, _), (cash, _) = (x.instant_at_dates(list(tags), at.fy_ends) for tags in ladders[:2])
    # securities tags are alternatives for ONE line, so each date takes the first filed
    sti = {}
    for tag in ladders[2]:
        for d, v in x.instant_at_dates([tag], at.fy_ends)[0].items():
            sti.setdefault(d, v)
    book = x.debt_book()
    debt_dates = book.dates(frozenset(DEBT_CONCEPTS))
    out = {}
    for d in at.fy_ends:
        if d not in eq or d not in cash:
            continue
        dd = book.near(debt_dates, d, tol_days)
        if dd is None:
            if book.near(book.sheets, d, tol_days) is None or book.untagged(d, tol_days):
                continue
            v, used = 0, ()
        elif book.untagged(dd):
            continue
        else:
            v, used = book.read(dd)
        out[d] = {"equity": eq[d], "cash": cash[d] + (sti.get(d) or 0),
                  "debt": v or 0, "lt_source": "+".join(used) or None}
    return out


LEASE_LADDERS = (LEASE_TOTAL, *LEASE_LEGS)

# field -> (period rule, tag ladder), in evaluation order. Reported currency;
# normalize converts to USD.
FIELD_LADDERS = {
    "eps_quarters": (_quarters, (EPS_DILUTED, ("DilutedEarningsLossPerShare",
                                               ("USD/shares", "DKK/shares")))),
    # scalar eps_gaap is set against the USD listed price, so it is FX converted
    # downstream; eps_annuals_dated pairs with a LOCAL-currency price and is not.
    "eps_gaap": (_ttm, (EPS_DILUTED, ("DilutedEarningsLossPerShare",
                                      ("USD/shares", "DKK/shares", "EUR/shares")))),
    "shares_diluted": (_latest_shares, tuple((t, SHARES) for t in (
        "WeightedAverageNumberOfDilutedSharesOutstanding", "AdjustedWeightedAverageShares",
        "WeightedAverageShares", "CommonStockSharesOutstanding"))),
    # The actual diluted count NET of buybacks, year by year. The SBC$/market-cap proxy
    # measures GROSS grants and disagrees in SIGN for MSFT and ABBV. A count, never
    # FX-converted.
    "shares_diluted_annuals": (_annual, (("WeightedAverageNumberOfDilutedSharesOutstanding", SHARES),)),
    "total_debt": (_total_debt, DEBT_ALL),
    "cash": (_cash_and_securities, ((COMBINED_CASH,), CASH_TAGS, STI_TAGS)),
    "equity": (_fresh, EQUITY_TAGS),
    "capex": (_ttm_present, CAPEX_TAGS),
    # Dated, not bare lists: two tags need not cover the same fiscal years, and
    # zipping by INDEX would divide FY2025 gross profit by FY2017 revenue. The date
    # forces domain/trend.py to align on it.
    "cfo_annuals_dated": (_trend_series, CFO_TAGS),
    "sbc_annuals_dated": (_trend_series, SBC_TAGS),
    "capex_annuals_dated": (_trend_series, CAPEX_TAGS),
    "gross_profit_annuals_dated": (_trend_series, GROSS_PROFIT_TAGS),
    "cost_of_revenue_annuals_dated": (_trend_series, COST_OF_REV_TAGS),
    "ic_components_dated": (_ic_components, (EQUITY_TAGS, CASH_TAGS, STI_TAGS)),
    "dep_amort": (_depreciation_amortization, (DA_TOTALS, ("Depreciation",),
                                               ("AmortizationOfIntangibleAssets",),
                                               DA_WITH_IMPAIRMENT)),
    # ORCL stopped filing the total in 2018 and tags only the domestic and foreign legs
    "income_before_tax": (_total_else_legs(_ttm), (tuple(PRETAX), PRETAX_LEGS[:1], PRETAX_LEGS[1:])),
    "tax_expense": (_ttm, ("IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations")),
    "cfo": (_ttm_present, CFO_TAGS),
    "sbc": (_ttm_present, SBC_TAGS),
    "total_assets": (_fresh, ("Assets",)),
    "receivables": (_fresh, AR_TAGS),
    "receivables_prior": (_prior_year, AR_TAGS),
    # Working capital comes from the BALANCE SHEET, not IncreaseDecreaseInOperatingCapital,
    # whose sign convention varies by filer. (AR + inventory - AP) has one reading.
    "inventory": (_fresh, INV_TAGS),
    "inventory_prior": (_prior_year, INV_TAGS),
    "accounts_payable": (_fresh, AP_TAGS),
    "accounts_payable_prior": (_prior_year, AP_TAGS),
    "interest_expense": (_ttm, tuple(INT_EXP)),
    "rnd_expense": (_ttm, RND_TAGS),
    "rnd_annuals": (_annual, RND_TAGS),
    "equity_prior": (_prior_year, EQUITY_TAGS),
    "total_debt_prior": (lambda x, ladders, at: _total_debt(x, ladders, at, prior=True),
                         DEBT_ALL),
    "cash_prior": (lambda x, ladders, at: _cash_and_securities(x, ladders, at, prior=True),
                   ((COMBINED_CASH,), CASH_TAGS, STI_TAGS)),
    "acquisitions_net": (_ttm, ACQUISITION_TAGS),
    "intangible_amortization": (_ttm, AMORTIZATION_TAGS),
    "acquisitions_annuals_dated": (_annual_or_ytd_dated, ACQUISITION_TAGS),
    "impairment_ttm": (_ttm_max, IMPAIRMENT_TAGS),
    "impairment_annuals_dated": (_annual_max_dated, IMPAIRMENT_TAGS),
    "impairment_quarters": (_quarters_max, IMPAIRMENT_TAGS),
    "restructuring_quarters": (_quarters_max, RESTRUCTURING_TAGS),
    "acquired_iprd_quarters": (_quarters_max, ACQUIRED_IPRD_TAGS),
    "restructuring_ttm": (_ttm_max, RESTRUCTURING_TAGS),
    "restructuring_annuals_dated": (_annual_dated, RESTRUCTURING_TAGS),
    "acquired_iprd_ttm": (_ttm_max, ACQUIRED_IPRD_TAGS),
    "acquired_iprd_annuals_dated": (_annual_dated, ACQUIRED_IPRD_TAGS),
    "deferred_revenue": (_fresh, DEFREV_TAGS),
    "deferred_revenue_prior": (_prior_year, DEFREV_TAGS),
    # Leases are debt (Damodaran); the prior year too, or a lease-heavy filer is
    # compared against its own lease-free past and reads as deteriorating.
    "operating_leases": (_leases, LEASE_LADDERS),
    "operating_leases_prior": (lambda x, ladders, at: _leases(x, ladders, at, prior=True),
                               LEASE_LADDERS),
    "eps_annuals_dated": (_annual_dated, (EPS_DILUTED,)),
    # Noncontrolling interest at book, the latest balance sheet: a claim on the
    # consolidated firm that is not the common shareholder's (deducted like debt).
    "minority_interest": (_fresh, NCI_TAGS),
    "nonop_investments_to_assets": (_share_of_assets, NONOP_INVESTMENT_TAGS),
}


# --------------------------------------------------------------------------- #
#  Headline income-statement lines                                             #
# --------------------------------------------------------------------------- #
# A concept whose newest period ends more than CURRENT_DAYS before the newest revenue
# period is no longer being filed: ASTS last tagged OperatingIncomeLoss for 2021-03-31
# and its TTM read -2.4M, KLAC's for 2015-03-31 read a 4.4% margin against ~44%. A
# concept filed only in the 10-K is current when its newest period is the latest
# fiscal year end (LLY's InterestExpenseNonoperating).
CURRENT_DAYS = 200


class _Clock:
    """The newest revenue period and the latest revenue fiscal-year end."""

    def __init__(self, ref_end, fy_end):
        self.ref_end, self.fy_end = ref_end, fy_end

    def current(self, x, concept):
        le = x.latest_end(concept)
        if not le or not self.ref_end:
            return bool(le)
        return (_days(le, self.ref_end) <= CURRENT_DAYS
                or bool(self.fy_end and abs(_days(le, self.fy_end)) <= 7))


def _newest_current(x, concepts, clock):
    """The current concepts, newest period first, ladder order on ties."""
    live = [(x.latest_end(c), -i, c) for i, c in enumerate(concepts) if clock.current(x, c)]
    return [c for _, _, c in sorted(live, reverse=True)]


def _stale_note(x, field, concepts, chosen, clock, instead):
    """The flag for a concept the clock rejected that would otherwise have been read."""
    old = [c for c in concepts if x.latest_end(c) and not clock.current(x, c)
           and (chosen is None or x.latest_end(c) > (x.latest_end(chosen) or ""))]
    return ["%s: %s last filed for %s, revenue for %s - not current, %s"
            % (field, c, x.latest_end(c), clock.ref_end, instead) for c in old]


def _pick(x, concepts, clock=None):
    """(value, concept, same-period alternatives that disagree by >5%).

    The concept with the FRESHEST data wins (AVGO moved net income from NetIncomeLoss
    to ProfitLoss), then LIST ORDER. Not the larger |TTM|: a filer tagging both
    `Revenues` and the ASC 606 core concept would get the broader number, which can
    carry other income, deflate every margin and make the reverse DCF too kind.
    With a clock, a concept that is not current is never picked."""
    best = None                      # ((end, -list_index), value, concept)
    for i, c in enumerate(concepts):
        if clock and not clock.current(x, c):
            continue
        le, v = x.latest_end(c), x.ttm(c)
        if le and v is not None:
            key = (le, -i)
            if best is None or key > best[0]:
                best = (key, v, c)
    if best is None:
        return None, None, []
    _, val, concept = best
    end = x.latest_end(concept)
    alts = [(c, x.ttm(c)) for c in concepts
            if c != concept and x.latest_end(c) == end and x.ttm(c) is not None
            and val and abs(x.ttm(c) - val) / abs(val) > 0.05]
    return val, concept, alts


def _prefer_top_line(x, val, concept, alts):
    """Swap ASC 606 contract revenue for the income statement's total when both cover
    the same latest period and the total is larger (REV_TOTALS). The contract figure
    stays listed as the alternative, so the conflict line still shows both."""
    if not concept or concept in REV_TOTALS:
        return val, concept, alts
    for c, v in alts:
        if c in REV_TOTALS and val and v > val:
            rest = [(a, av) for a, av in alts if a != c] + [(concept, val)]
            return v, c, rest
    return val, concept, alts


def _conflicts(*picked):
    """Two concepts covering the SAME period that disagree by >5% are a real ambiguity;
    list order resolves it predictably, and this says so."""
    return [f"{fld}: used {used} ({base/1e9:.2f}B) but {alt} covers the same "
            f"period at {av/1e9:.2f}B"
            for fld, (base, used, alts) in picked
            if alts and base for alt, av in alts]


def _ebit_concepts(x, clock):
    """(pretax concept, TTM interest concept, interest concepts for history) for
    EBIT = pretax + interest. Pretax and the TTM interest are the newest current
    concepts: DDS's first pretax entry stopped at 2025-11-01, and InterestExpense, the
    first interest entry, ends 2024-03-31 for LLY, KLAC and AIR. History reads the
    newest concept first and fills the years before it from the older ones, which carry
    the same line under its old name (LLY 2021 from InterestExpense)."""
    pre = _newest_current(x, PRETAX, clock)
    cur = _newest_current(x, INT_EXP, clock)
    hist = cur + sorted((t for t in INT_EXP if t not in cur and x.latest_end(t)),
                        key=x.latest_end, reverse=True)
    return (pre[0] if pre else None), (cur[0] if cur else None), hist


def _merged(series, concepts):
    """{date: value} across concepts, the first concept that files a date winning."""
    out = {}
    for c in concepts:
        for d, v in series(c).items():
            out.setdefault(d, v)
    return out


def _derived_ebit(x, clock):
    """EBIT = pretax income + interest expense, for filers with no current OP concept.

    LLY and PFE tag no operating-income subtotal; without it the engine mistakes a very
    profitable company for a pre-profit one. Approximate (pretax carries non-operating
    items), so it is flagged via provenance."""
    out = {"operating_income": None, "operating_income_annuals": [],
           "operating_income_annuals_dated": [], "operating_income_quarters": {}}
    pre_c, int_c, int_hist = _ebit_concepts(x, clock)
    if pre_c:
        p_ttm = x.ttm(pre_c)
        if p_ttm is not None:
            out["operating_income"] = p_ttm + ((x.ttm(int_c) or 0) if int_c else 0)
            # a gapped interest TTM reads as 0 here; _gap_flags gates the row on it
            out["interest_ttm_gapped"] = bool(int_c and x.ttm_gapped(int_c))
        pa = dict(x.annual_series_dated(pre_c))
        ia = _merged(lambda c: dict(x.annual_series_dated(c)), int_hist)
        dated = [[d, pa[d] + ia.get(d, 0)] for d in sorted(pa, reverse=True)]
        iq = _merged(x.quarters, int_hist)
        out["operating_income_annuals"] = [v for _, v in dated]
        out["operating_income_annuals_dated"] = dated
        out["operating_income_quarters"] = {d: v + iq.get(d, 0)
                                            for d, v in x.quarters(pre_c).items()}
    out["operating_income_derived"] = out["operating_income"] is not None
    return out


# The TTM fields a fair value is built from. A gap in one of these means the year is
# not a year, and the row is NOT RATED (deep_v82.not_rated_reasons matches GAP_FLAG).
# Interest drives value only when EBIT is derived as pretax + interest (LLY, PFE).
VALUE_DRIVING_TTM = ("revenue", "operating_income", "net_income", "cfo", "capex")
GAP_FLAG = "TTM: quarters not contiguous (%s)"
# Sporadic items (restructuring, impairments, acquisitions) skip quarters normally:
# shown, never a reason to withhold the rating.
GAP_INFO = "TTM gap (info): %s quarters not contiguous - read as none"


def _gap_flags(x, at, rev_tags, op_tags, ni_tags, out):
    """GAP_FLAG for each value-driving field that ended with NO value because a
    candidate tag's last four quarters skip a period; GAP_INFO for any other TTM field.
    A probe that lost to a tag with a good TTM raises nothing."""
    cands = {"revenue": rev_tags, "operating_income": op_tags, "net_income": ni_tags}
    for field, (rule, ladder) in FIELD_LADDERS.items():
        if rule in (_ttm, _ttm_present, _ttm_max) and out.get(field) is None:
            cands[field] = [t for t, _ in _live_tags(x, ladder, at)]
    driving = set(VALUE_DRIVING_TTM)
    if out.get("operating_income_derived"):
        driving.add("interest_expense")
    gapped = {f for f, tags in cands.items() if tags and any(x.ttm_gapped(t) for t in tags)}
    if out.get("interest_ttm_gapped"):
        gapped.add("interest_expense")
    return sorted((GAP_FLAG if f in driving else GAP_INFO) % f for f in gapped)


# --------------------------------------------------------------------------- #
#  Fiscal-year series for the peer panel (display only)                        #
# --------------------------------------------------------------------------- #
FY_FILL_AGREE = 0.02            # a fill concept must match the primary within 2% where both are filed


def _dated(m):
    return [[d, m[d]] for d in sorted(m, reverse=True)]


def _merged_fy(x, primary, ladder):
    """The primary concept's fiscal years, each year it lacks filled from the next
    concept of the ladder that files it, provided that concept agrees with the merged
    series within FY_FILL_AGREE on every year both file (and shares at least one).
    GOOGL moved revenue to `Revenues` in its FY2025 10-K: FY2022 is filed only under the
    ASC 606 concept, which matches `Revenues` exactly where both exist. MELI's ASC 606
    figure leaves out credit income and disagrees by 20%+, so it never fills."""
    out = x.fy_series_dated(primary) if primary else {}
    for c in ladder:
        if c == primary:
            continue
        alt = x.fy_series_dated(c)
        both = set(alt) & set(out)
        if not both or not (set(alt) - set(out)):
            continue
        if all(out[d] and abs(alt[d] - out[d]) <= FY_FILL_AGREE * abs(out[d]) for d in both):
            out.update({d: v for d, v in alt.items() if d not in out})
    return _dated(out)


def _first_fy(x, ladder, at):
    """The first live tag with two or more fiscal years (no merge: see _trend_series)."""
    for t, p in _live_tags(x, ladder, at):
        s = x.fy_series_dated(t, p)
        if len(s) >= 2:
            return _dated(s)
    return []


def panel_fy_series(x, rev_concept, op_concept, at, clock):
    """The peer panel's fiscal-year series, one value per year-end DATE: revenue merged
    across the revenue ladder (_merged_fy), gross profit and cost of revenue from their
    first live tag, operating income from the chosen concept or pretax + interest
    (_derived_ebit's rule). The scored *_annuals_dated series are left as they are."""
    if op_concept:
        oi = _dated(x.fy_series_dated(op_concept))
    else:
        pre_c, _, int_hist = _ebit_concepts(x, clock)
        pa = x.fy_series_dated(pre_c) if pre_c else {}
        ia = _merged(x.fy_series_dated, int_hist)
        oi = _dated({d: v + ia.get(d, 0) for d, v in pa.items()})
    return {"revenue_fy_dated": _merged_fy(x, rev_concept, REV),
            "gross_profit_fy_dated": _first_fy(x, GROSS_PROFIT_TAGS, at),
            "cost_of_revenue_fy_dated": _first_fy(x, COST_OF_REV_TAGS, at),
            "operating_income_fy_dated": oi}


def _series(x, concept, name):
    return {name + "_annuals": x.annual_series(concept),
            name + "_annuals_dated": x.annual_series_dated(concept),
            name + "_quarters": x.quarters(concept)}


def _nonperiodic_forms(x):
    return sorted(f for f in _forms(x.ns) if not _periodic({"form": f}, x.foreign))


TREND_YEARS = 12                 # fiscal years kept in the dated series


def extract(companyfacts, splits=None, cash_excludes_securities=False, fy_years=TREND_YEARS):
    """Return a dict of SEC-derived financial values (in reported currency).

    `splits`: [(ex-date, ratio)] from the market (Yahoo), oldest first; per-share
    history is then restated by filing date (see _split_adjust_dated).
    `cash_excludes_securities`: for firms whose short-term investments back their
    liabilities (health insurers' claim reserves), cash is cash and equivalents only.
    `fy_years`: how many fiscal years of balance sheets to read (tools/moat_durability.py
    asks for all of them).

    Only periodic-report facts are read (PERIODIC_FORMS). When the ignored facts would
    have changed a value, a DATA note names the fields: the file is read a second time
    with them, so the note is exact rather than a guess from the facts' periods."""
    facts = companyfacts.get("facts", companyfacts)
    x = _Xbrl(facts)
    x.cik = companyfacts.get("cik")
    x.dei = facts.get("dei") or {}
    x.preferred_read = bool(companyfacts.get("_preferred_read"))
    out = _extract(x, splits, cash_excludes_securities, fy_years)
    forms = _nonperiodic_forms(x)
    if forms:
        xu = _Xbrl(facts, periodic_only=False)
        xu.cik = x.cik
        xu.dei = x.dei
        xu.preferred_read = x.preferred_read
        unfiltered = _extract(xu, splits, cash_excludes_securities, fy_years)
        changed = sorted(k for k in set(out) | set(unfiltered)
                         if k != "xbrl_flags" and out.get(k) != unfiltered.get(k))
        if changed:
            out["xbrl_flags"].append(
                "DATA[info] SEC facts from non-periodic filings (%s) ignored; they would have "
                "changed %s" % (", ".join(forms), ", ".join(changed)))
    return out


# E77: a share count filed as the "in thousands" table figure. Companyfacts carries the
# value as the filer tagged it; NTNX's diluted weighted count reads 292,183 for FY2026
# (10-K: 292,183 thousand), so price x shares put its market cap at $16.8M against $2.85B
# of revenue. Two figures filed in the same companyfacts check the count: the cover page's
# shares outstanding (dei) and TTM net income / TTM diluted EPS. A count about 1000x below
# a check, with no check agreeing with it as filed, is restated x1000 and flagged; a count
# that disagrees with the cover page (and is not the 1000x pattern) is left unknown with the
# reason. LOAR, a holding's peer, files 95,647 against a cover count of 93,690,471.
SHARE_SCALES = (1000, 1000000)          # "in thousands", "in millions" (MCD files 712 for 712M)
SHARE_AGREE = (0.5, 2.0)                 # check / filed count read as "the same count"
SHARE_SCALE_BAND = (0.6, 1.6)            # check / (filed x scale) read as the scale pattern
COVER_SHARES = "EntityCommonStockSharesOutstanding"


def cover_shares(dei):
    """(date, shares) from the newest cover page, every class filed on it summed, or None.
    Companyfacts keeps one undimensioned cover figure per class only when the filer tagged
    them so; a dimensioned per-class count is not in companyfacts at all."""
    es = [e for e in ((dei or {}).get(COVER_SHARES, {}).get("units", {}).get("shares") or [])
          if e.get("end") and isinstance(e.get("val"), (int, float)) and _periodic(e)]
    if not es:
        return None
    top = max(es, key=lambda e: (e.get("filed", ""), e["end"]))
    same = {(e["end"], e["val"]) for e in es if e.get("accn") == top.get("accn") and e["end"] == top["end"]}
    return top["end"], sum(v for _, v in same)


# E78: a two-class or Up-C filer (VERX, YOU) tags its weighted counts per class, on the
# class axis, and companyfacts carries no dimensioned fact. The cover page's count, when it
# is filed undimensioned (one entry per class on one cover), is the total; else unknown.
NO_SHARES_REASON = ("no undimensioned diluted share count or cover-page count filed (a two-class or "
                    "Up-C filer tags its counts per class, which companyfacts does not carry)")


def _shares_fallback(x, out):
    if out.get("shares_diluted") is not None:
        return []
    cov = cover_shares(getattr(x, "dei", None))
    if cov and cov[1] > 0:
        out["shares_diluted"] = cov[1]
        return ["DATA[info] no diluted weighted share count filed: cover-page shares outstanding "
                "%s (%s, every class filed on that cover summed) used" % (f"{cov[1]:,.0f}", cov[0])]
    out["shares_unknown_reason"] = NO_SHARES_REASON
    return []


def _check_share_scale(x, out):
    s = out.get("shares_diluted")
    if not isinstance(s, (int, float)) or s <= 0:
        return _shares_fallback(x, out)
    checks = []
    cov = cover_shares(getattr(x, "dei", None))
    if cov and cov[1] > 0:
        checks.append(("cover-page shares outstanding %s %s" % (cov[0], f"{cov[1]:,.0f}"), cov[1]))
    ni, eps = out.get("net_income"), out.get("eps_gaap")
    if isinstance(ni, (int, float)) and isinstance(eps, (int, float)) and abs(eps) >= 0.01 and abs(ni) >= 1e6:
        implied = ni / eps
        if implied > 0:
            checks.append(("TTM net income / diluted EPS %s" % f"{implied:,.0f}", implied))
    if not checks:
        return []
    agree = [n for n, c in checks if SHARE_AGREE[0] <= c / s <= SHARE_AGREE[1]]
    if agree:
        return []
    scaled = []
    for k in SHARE_SCALES:
        scaled = [n for n, c in checks if SHARE_SCALE_BAND[0] <= c / (s * k) <= SHARE_SCALE_BAND[1]]
        if scaled and len(scaled) == len(checks):
            out["shares_diluted"] = s * k
            out["shares_diluted_annuals"] = [v * k if v and 0.2 <= v / s <= 5 else v
                                             for v in (out.get("shares_diluted_annuals") or [])]
            out["shares_scale_restated"] = k
            return ["DATA[warn] SEC diluted shares %s filed as an 'in %s' table figure: restated x%d "
                    "to %s, matching %s" % (f"{s:,.0f}", "thousands" if k == 1000 else "millions", k,
                                            f"{s * k:,.0f}", "; ".join(scaled))]
    # Net income / EPS alone decides nothing beyond the 1000x pattern: a two-class or Up-C
    # filer's EPS is per Class A share (TKO: 77.0M implied against 192.3M diluted, filed).
    if not cov or scaled:
        return []
    out["shares_diluted"] = None
    out["shares_unknown_reason"] = ("SEC diluted shares %s disagree with %s; share count left unknown"
                                    % (f"{s:,.0f}", "; ".join(n for n, _ in checks)))
    return ["DATA[warn] " + out["shares_unknown_reason"]]


# The count value per share is divided by. A weighted average is the count at the middle of
# its period; the cover page is a few weeks after the end. So
#   current = basic average + (cover today - cover at the middle of the period) + dilution.
# Only the CHANGE in the cover is read, because the two do not count the same shares: LLY's
# cover holds 50M of an employee trust that no average has held, TSLA's the restricted
# shares of its 2025 award, while RKLB's average holds 41M of participating preferred that
# its cover does not. The average is the newest quarter's, also in a 10-K, which files none
# for its fourth quarter: a year's average is half a year old.
# The change is held within COVER_CHANGE_MAX of the average: more is an award that can be
# forfeited, a merger's shares before its revenue, or a misfiled cover (ORCL 2012-2013).
# Past COVER_COMPARABLE it is a split the caller did not name, and no change is read.
# A split moves the averages from the day the filing is made (it restates every period it
# presents) and each cover from its own date.
# dilution = diluted / basic average - 1: options, RSUs and notes that convert. A loss
# files diluted = basic by accounting rule, so the rate is then the newest quarter's within
# a year that shows any (a rate, so a split since does not matter); the card says whose, or
# that there is none. Shares that convertible preferred would become are left out of it when
# the preferred itself is deducted (preferred_stock below): one claim, counted once.
COVER_CHANGE_MAX = 0.05
COVER_COMPARABLE = 0.40
COVER_MAX_LAG_DAYS = 220         # from the end of a third quarter to the cover of a 10-K
COVER_MAX_GAP_DAYS = 200         # between the two covers a middle day is read from
QUARTER_DAYS = 100
SHARES_BASIC = "WeightedAverageNumberOfSharesOutstandingBasic"
SHARES_DILUTED = "WeightedAverageNumberOfDilutedSharesOutstanding"
SHARES_FROM_PREFERRED = "IncrementalCommonSharesAttributableToConversionOfPreferredStock"
SHARES_FROM_DEBT = "IncrementalCommonSharesAttributableToConversionOfDebtSecurities"
# the interest a filer adds back to earnings when its diluted count holds the notes' shares
CONVERT_INTEREST = ("InterestOnConvertibleDebtNetOfTax", "DilutiveSecuritiesEffectOnBasicEarningsPerShareOther")
CONVERT_OUT = ("DATA[info] convertible notes are deducted as debt, so their shares are left out of the count: "
               "dilution %.1f%%, not %.1f%% (%s)")
COVER_FAR = ("DATA[info] cover-page shares moved %+.1f%% from the middle of the quarter to %s "
             "(%sM): held at %+.0f%% (restricted or contingent shares, a large issue or buyback, or a merger)")
COVER_ALONE = ("DATA[info] cover-page shares %sM (%s) are %+.0f%% from the average %sM and no earlier cover "
               "tells why (a new listing, or shares the average leaves out): value per share uses the average")
DILUTION_BEFORE = ("DATA[info] a loss in the period to %s files no dilution: value per share uses the "
                   "%.1f%% of the period to %s; if the share price has fallen since, the true rate is lower")
DILUTION_NONE = ("DATA[info] a loss in the period to %s files no dilution, nor does any period in the year "
                 "before: options and RSUs are not in the share count, so value per share may be too high")


def _current_shares(x, out, splits=None):
    """(shares_current or None, flags). None when there is nothing to correct in the
    filed diluted average: the engine then divides by shares_diluted."""
    if x.foreign or not out.get("shares_diluted") or out.get("shares_scale_restated"):
        return None, []
    filed = _newest_shortest(x, SHARES_DILUTED, SHARES)
    period = _newest_quarter(x, filed)
    basic, dilution, flags = _basic_and_dilution(x, period, out.get("preferred_stock"))
    if not basic:
        return None, []
    basic *= _filing_factor(period.get("filed"), splits or [])
    change, said = _cover_change(_cover_series(x.dei, splits or []), period, basic)
    count = basic * (1 + change + dilution)
    return (count if abs(count - filed["val"]) >= 1 else None), flags + said


def _newest_quarter(x, newest):
    """The newest single quarter with a diluted average, when it ends within a quarter of
    `newest` (a year's or nine months' own average is older than its end says); else `newest`."""
    quarters = [e for e in x.entries(SHARES_DILUTED, SHARES) if e.get("start") and _span(e) <= QUARTER_DAYS
                and _days(e["end"], newest["end"]) <= QUARTER_DAYS]
    return max(quarters, key=lambda e: e["end"], default=newest)


def _cover_series(dei, splits):
    """{date: shares on that cover, every class summed, on today's split basis}."""
    filings = {}
    for e in (dei or {}).get(COVER_SHARES, {}).get("units", {}).get("shares") or []:
        if e.get("end") and isinstance(e.get("val"), (int, float)) and _periodic(e):
            filings.setdefault((e.get("filed") or "", e.get("accn") or "", e["end"]), set()).add(e["val"])
    return {day: sum(vals) * math.prod(r for ex, r in splits if ex > day)
            for (_, _, day), vals in sorted(filings.items())}


def _cover_change(covers, period, basic):
    """(change in the cover count since the middle of `period`, as a share of `basic`; flags)."""
    day = max((d for d in covers if 0 <= _days(period["end"], d) <= COVER_MAX_LAG_DAYS), default=None)
    if not day:
        return 0.0, []
    middle = (dt.date.fromisoformat(period["end"][:10]) - dt.timedelta(days=_span(period) / 2)).isoformat()
    then = _between(covers, middle)
    if not then or abs(covers[day] / then - 1) > COVER_COMPARABLE:
        gap = covers[day] / basic - 1
        return 0.0, ([COVER_ALONE % (f"{covers[day]/1e6:,.1f}", day, gap * 100, f"{basic/1e6:,.1f}")]
                     if abs(gap) > COVER_CHANGE_MAX else [])
    change = (covers[day] - then) / basic
    held = max(-COVER_CHANGE_MAX, min(COVER_CHANGE_MAX, change))
    return held, ([] if held == change else
                  [COVER_FAR % (change * 100, day, f"{covers[day]/1e6:,.1f}", held * 100)])


def _between(line, day):
    """{date: value} read on `day` on the straight line between the readings around it."""
    before, after = max((d for d in line if d <= day), default=None), min((d for d in line if d >= day), default=None)
    if not before or not after or _days(before, after) > COVER_MAX_GAP_DAYS:
        return None
    return line[before] + (line[after] - line[before]) * _days(before, day) / (_days(before, after) or 1)


def _basic_and_dilution(x, period, preferred_deducted):
    """(basic average of `period` or None, dilution rate, flags): diluted / basic - 1 of that
    period or, when it is a loss, of the newest quarter (else year) within a year that has
    any, less what converting preferred adds when the preferred is deducted. Preferred
    deducted at less than $1 a converted share is carried at par: its shares are the claim."""
    def by_period(concept):
        return {(e["start"], e["end"]): e["val"] for e in x.entries(concept, SHARES) if e.get("start")}

    if not period or not period.get("start"):
        return None, 0.0, []
    basic, diluted, preferred, notes = (by_period(c) for c in (SHARES_BASIC, SHARES_DILUTED, SHARES_FROM_PREFERRED,
                                                               SHARES_FROM_DEBT))
    interest = {}
    for tag in CONVERT_INTEREST:
        for e in x.entries(tag, USD):
            if e.get("start"):
                interest.setdefault((e["start"], e["end"]), e["val"])
    own = (period["start"], period["end"])
    age = lambda p: _days(p[1], own[1])                                    # noqa: E731

    def rate(p):
        converted = preferred.get(p) or 0.0
        return max(0.0, diluted[p] - basic[p] - (converted if (preferred_deducted or 0.0) >= converted else 0.0)) / basic[p]

    if not basic.get(own) or own not in diluted:
        return basic.get(own), 0.0, []
    if diluted[own] > basic[own] or not _is_loss(x, own):
        less, why = _without_notes(own, rate, basic, diluted, notes, interest)
        return basic[own], less, ([CONVERT_OUT % (less * 100, rate(own) * 100, why)] if why else [])
    before = min((p for p in diluted if basic.get(p) and diluted[p] > basic[p] and 0 < age(p) <= DILUTION_MAX_DAYS),
                 key=lambda p: (_days(*p) > QUARTER_DAYS, age(p), _days(*p)), default=None)
    if not before:
        return basic[own], 0.0, [DILUTION_NONE % own[1]]
    less, _ = _without_notes(before, rate, basic, diluted, notes, interest)
    return basic[own], less, [DILUTION_BEFORE % (own[1], less * 100, before[1])]


def _without_notes(own, rate, basic, diluted, notes, interest):
    """(dilution of `own` without the shares of convertible notes, how it was read or None).
    The notes are in total debt at their principal, the larger claim while the value per share
    is under the conversion price; counting their shares too charges them twice (TMDX: 455M of
    notes and 4.9M shares). Their shares are the filed count, else the rate of the newest
    quarter within two years whose filed interest add-back is 0: its diluted count left them out."""
    if notes.get(own):
        return max(0.0, rate(own) - notes[own] / basic[own]), f"{notes[own]/1e6:,.1f}M shares filed"
    if not interest.get(own):
        return rate(own), None
    before = max((p for p in diluted if basic.get(p) and interest.get(p) == 0 and diluted[p] > basic[p]
                  and _days(*p) <= QUARTER_DAYS and 0 < _days(p[1], own[1]) <= 2 * DILUTION_MAX_DAYS),
                 key=lambda p: p[1], default=None)
    if not before or rate(before) >= rate(own):
        return rate(own), None
    return rate(before), f"the quarter to {before[1]}, which left them out"


def _is_loss(x, period):
    """Whether `period` (start, end) reports a loss, by diluted EPS, else by net income."""
    for concept, unit in (EPS_DILUTED, ("NetIncomeLoss", USD), ("ProfitLoss", USD)):
        for e in x.entries(concept, unit):
            if (e.get("start"), e["end"]) == period and e.get("val") is not None:
                return e["val"] < 0
    return False


DILUTION_MAX_DAYS = 370

# Preferred stock is a claim ahead of the common shares, like debt and noncontrolling
# interest: the higher of its carrying amount and its liquidation preference is deducted.
# Permanent preferred sits in stockholders' equity (ORCL 4,954M at 2026-11-30), redeemable
# preferred between debt and equity (CELH 1,760M at 2026-09-30).
PREFERRED_BOOK = ("PreferredStockValue", "PreferredStockValueOutstanding",
                  "PreferredStockIncludingAdditionalPaidInCapital",
                  # GOOGL's 6.25% mandatory convertible, 18,023M from 2026-06-30
                  "ConvertiblePreferredStockNonredeemableOrRedeemableIssuerOptionValue")
PREFERRED_LIQUIDATION = ("PreferredStockLiquidationPreferenceValue",)
MEZZANINE_BOOK = ("TemporaryEquityCarryingAmountAttributableToParent",)
MEZZANINE_LIQUIDATION = ("TemporaryEquityLiquidationPreference",)
PREFERRED_TAGS = PREFERRED_BOOK + PREFERRED_LIQUIDATION + MEZZANINE_BOOK + MEZZANINE_LIQUIDATION
# not PreferredStockDividendsAndOtherAdjustments: it also books accretion that is not preferred
PREFERRED_DIVIDENDS = ("PreferredStockDividendsIncomeStatementImpact", "DividendsPreferredStock")
BALANCE_MATCH_DAYS = 10          # a balance on the newest balance sheet, never an older one
PREFERRED_NOTE = ("preferred stock: %s deducted before the common shares (carrying %s, "
                  "liquidation %s, balance sheet %s)")
PREFERRED_UNREAD = ("DATA[warn] preferred stock: a preferred dividend of %s was booked to %s but no "
                    "preferred balance on the %s balance sheet was read; nothing is deducted, so "
                    "value per share may be too high")


def _on(line, day):
    """The reading of {date: value} on `day`, or None."""
    near = min((d for d in line if abs(_days(d, day)) <= BALANCE_MATCH_DAYS),
               key=lambda d: abs(_days(d, day)), default=None)
    return line[near] if near else None


def preferred_dividend(x, day):
    """(period end, amount) of a preferred dividend booked to the date `day`, or None."""
    for tag in PREFERRED_DIVIDENDS:
        e = _newest_shortest(x, tag, USD)
        if e and e.get("val") and e["val"] > 0 and abs(_days(e["end"], day)) <= BALANCE_MATCH_DAYS:
            return e["end"], e["val"]
    return None


def _mezzanine_is_preferred(x, day):
    """Temporary equity can also be redeemable common or a noncontrolling interest. It is
    preferred when, within a year of `day`, it has a liquidation preference, or a preferred
    dividend was booked that no permanent preferred explains."""
    if any(v and abs(_days(d, day)) <= 370 for t in MEZZANINE_LIQUIDATION for d, v in x.instants(t).items()):
        return True
    if any(_on(x.instants(t), day) for t in PREFERRED_BOOK):
        return False
    return any((e.get("val") or 0) > 0 and abs(_days(e["end"], day)) <= 370
               for t in PREFERRED_DIVIDENDS for e in x.entries(t))


def preferred_balance(x, day):
    """[(carrying, liquidation or None)] of the preferred on the balance sheet of `day`,
    permanent and redeemable; [] when none is filed or it is filed as 0."""
    legs = [_preferred_leg(x, day, PREFERRED_BOOK, PREFERRED_LIQUIDATION)]
    if _mezzanine_is_preferred(x, day):
        legs.append(_preferred_leg(x, day, MEZZANINE_BOOK, MEZZANINE_LIQUIDATION))
    return [leg for leg in legs if leg]


def _preferred_leg(x, day, book_tags, liq_tags):
    """(carrying on `day`, liquidation preference) or None. Of several carrying lines (par
    beside par + paid-in capital) the largest is the claim. Some filers give the
    liquidation line in the 10-K only: its ratio to the same carrying line on that date is
    then applied to today's, so preferred redeemed since is not counted."""
    lines = {t: x.instants(t) for t in book_tags}
    now, tag = max(((_on(line, day) or 0.0, t) for t, line in lines.items()), key=lambda p: p[0])
    if not now:
        return None
    liq = {d: v for t in liq_tags for d, v in x.instants(t).items() if v and _days(d, day) >= -BALANCE_MATCH_DAYS}
    today = _on(liq, day)
    if today:
        return now, today
    both = max((d for d in liq if lines[tag].get(d) and _recent(d, day)), default=None)
    return now, (now * liq[both] / lines[tag][both] if both else None)


def preferred_unread(cf):
    """True when a preferred dividend was booked on the newest balance sheet and
    companyfacts gives no preferred on it. A filer can tag the balance per series only, and
    companyfacts serves no per-series fact (CELH since its Series B, 2025-08); sec_gap then
    reads the filing itself, once."""
    x = _Xbrl(cf.get("facts") or {})
    day = (x.latest("Assets") or {}).get("end")
    return bool(day and not cf.get("_preferred_read") and not preferred_balance(x, day)
                and preferred_dividend(x, day))


def _preferred(x, at):
    """(preferred_stock or None, flags)."""
    assets = x.latest("Assets")
    day = assets["end"] if assets and _recent(assets["end"], at.ref_end) else at.ref_end
    if not day:
        return None, []
    legs = preferred_balance(x, day)
    if legs:
        value = sum(max(b, l or 0.0) for b, l in legs)
        return value, [PREFERRED_NOTE % (_fmt_m(value), _fmt_m(sum(b for b, _ in legs)),
                                         _fmt_m(sum(l or 0.0 for _, l in legs)) if any(l for _, l in legs)
                                         else "not filed", day)]
    div = preferred_dividend(x, day)
    redeemed = x.preferred_read and any(_on(x.instants(t), day) == 0 for t in PREFERRED_BOOK + MEZZANINE_BOOK)
    return None, ([PREFERRED_UNREAD % (_fmt_m(div[1]), div[0], day)] if div and not redeemed else [])


# Contingent consideration: what is still owed to the sellers of businesses already bought, at
# fair value. ABBV owes Boehringer a share of Skyrizi's sales (25,374M at 2025-12-31); the
# yearly change is booked below operating income, so no EBIT, and no cash flow built on it,
# has paid for it (PFE's EBIT, derived from pretax income, bears its 0.7B a year: 1% of value).
# A claim like debt, and part of the price of the capital that earns. ABBV files the balance
# in the 10-K only; the card names its date.
CONTINGENT_TOTAL = "BusinessCombinationContingentConsiderationLiability"
CONTINGENT_PARTS = ("BusinessCombinationContingentConsiderationLiabilityCurrent",
                    "BusinessCombinationContingentConsiderationLiabilityNoncurrent")
CONTINGENT_NOTE = "DATA[info] contingent consideration %s at %s (owed for past acquisitions) deducted like debt"


def _contingent_line(x):
    """{date: contingent consideration owed}: the filed total, or current + noncurrent."""
    parts = [x.instants(t) for t in CONTINGENT_PARTS]
    return {**{d: sum(p.get(d) or 0.0 for p in parts) for d in set().union(*parts)},
            **x.instants(CONTINGENT_TOTAL)}


def _contingent(x, at):
    """(newest contingent consideration within the balance-sheet window or None, flags)."""
    line = _contingent_line(x)
    day = max((d for d in line if _recent(d, at.ref_end)), default=None)
    if not day or not line[day] > 0:
        return None, []
    return line[day], [CONTINGENT_NOTE % (_fmt_m(line[day]), day)]


# Capital beside stockholders' equity: a noncontrolling interest and redeemable preferred
# earn part of the consolidated EBIT, so the capital that EBIT is measured on holds them
# (Damodaran: invested capital = all equity and debt at book, less cash). Leaving CELH's
# 1,760M of preferred out read a 32% ROIC on 1.4B where 3.2B earns 14%. Permanent
# preferred is inside stockholders' equity already.
def _capital_beside_equity(x, equity_tag, day, bridge_nci=None, bridge_contingent=None):
    """Noncontrolling interest + redeemable preferred + contingent consideration at book on
    `day`, beside the equity read from `equity_tag`. The other equity tags (EQUITY_TAGS) are total equity and hold
    the noncontrolling interest already, and so does a StockholdersEquity equal to the total.
    `bridge_nci`, `bridge_contingent`: today's as the equity bridge reads them, which can be
    the last 10-K's; both must be the same claim (the bank model subtracts one from the other)."""
    mezzanine = {d: v for d, v in x.instants(MEZZANINE_BOOK[0]).items() if _mezzanine_is_preferred(x, d)}
    beside = _on_or_nearest(mezzanine, day) + (
        _on_or_nearest(_contingent_line(x), day) if bridge_contingent is None else bridge_contingent)
    total = _on(x.instants(TOTAL_EQUITY), day)
    if equity_tag != "StockholdersEquity" or total and total == _on(x.instants(equity_tag), day):
        return beside
    if bridge_nci is not None:
        return beside + bridge_nci
    return beside + next(filter(None, (_on_or_nearest(x.instants(t), day) for t in NCI_TAGS)), 0.0)


def _on_or_nearest(line, day):
    """The reading on `day`; a day with none between two others takes the nearer, the later
    on a tie (a balance tagged per series is only in the reports that were read); else 0."""
    exact = _on(line, day)
    if exact is not None:
        return exact
    if not (any(d < day for d in line) and any(d > day for d in line)):
        return 0.0
    return line[min(line, key=lambda d: (abs(_days(d, day)), _days(d, day)))]


def _apply_capital_beside_equity(x, at, out):
    years = out.get("ic_components_dated") or {}
    series_tag = x.instant_at_dates(list(EQUITY_TAGS), at.fy_ends)[1]
    for d, comp in years.items():
        v = _capital_beside_equity(x, series_tag, d)
        if v:
            comp["beside_equity"] = v
    tag, now = _fresh_pick(x, EQUITY_TAGS, at)
    out["capital_beside_equity"] = (
        _capital_beside_equity(x, tag, now["end"], out.get("minority_interest") or 0.0,
                               out.get("contingent_consideration") or 0.0) if now else None)
    prior = _prior_pick(x, EQUITY_TAGS, at)
    out["capital_beside_equity_prior"] = _capital_beside_equity(x, prior[0], prior[1]) if prior else None


def _opex_line_sums(get):
    """Cumulative sums of the listed opex lines for one period (`get(concept)` -> value or
    None): SG&A (the total, else its two parts) + R&D, then each further line added in
    OPEX_LINES order. [] when no SG&A is filed: one line alone is not the expense block."""
    sga = get(SGA_TOTAL)
    if sga is None:
        parts = [get(c) for c in SGA_PARTS]
        sga = sum(parts) if None not in parts else None
    if sga is None:
        return []
    total, out = sga, []
    for i, c in enumerate(OPEX_LINES):
        v = get(c)
        if v is not None:
            total += v
        if i == 0 or v is not None:
            out.append(total)
    return out


def _ooi(get):
    """(other operating income line, [charges it may net]) for one period, or (None, [])."""
    line = next((v for v in (get(c) for c in OOI_LINES) if v is not None), None)
    return line, [v for v in (get(c) for c in OOI_CHARGES) if v]


def _gain_inside(gain, oi, rev, gp, opex, costs, line_sums=(), ooi=None, charges=()):
    """Whether a filed gain sits inside operating income. With a total-opex or
    total-cost line, the residual must be within GAIN_TOL of the gain. Without one
    (E88), the face is rebuilt from the listed lines: when an other-operating-income
    line reconciles it, the gain is inside only if that line holds it (alone or net of
    a filed restructuring charge); else SG&A + R&D leave the gain within GAIN_TOL, or a
    sum with further lines reconciles it within FACE_TOL."""
    tol, tight = GAIN_TOL * gain, FACE_TOL * gain
    resids = [(oi - (gp - opex)) if None not in (oi, gp, opex) else None,
              (oi - (rev - costs)) if None not in (oi, rev, costs) else None]
    if any(r is not None and abs(r - gain) <= tol for r in resids):
        return True
    if opex is not None or costs is not None or None in (oi, gp) or not line_sums:
        return False
    if ooi is not None and abs(gp - line_sums[0] + ooi - oi) <= tight:
        return any(abs(ooi + c - gain) <= tight for c in (0.0, *charges))
    if abs(oi - (gp - line_sums[0]) - gain) <= tol:
        return True
    return any(abs(oi - (gp - t) - gain) <= tight for t in line_sums[1:])


def _gain_ttm(x, rev, oi, at):
    """(gain inside operating income, concept, note) for the TTM, or (None, None, note)."""
    best = None
    for t, p in _live_tags(x, tuple((t, USD) for t in GAIN_TAGS), at):
        v = x.ttm(t, p)
        if v and v > 0 and (best is None or v > best[1]):
            best = (t, v)
    if not best or oi is None or not rev or best[1] < GAIN_MIN_SHARE * rev:
        return None, None, None
    t, v = best
    if _gain_inside(v, oi, rev, x.ttm("GrossProfit"), x.ttm("OperatingExpenses"), x.ttm("CostsAndExpenses"),
                    _opex_line_sums(lambda c: x.ttm(c)), *_ooi(lambda c: x.ttm(c))):
        return v, t, None
    return None, None, ("DATA[info] %s %.1fM filed for the TTM; the filer's lines do not place it inside "
                        "operating income, so EBIT keeps it" % (t, v / 1e6))


def _gain_annuals(x, at, op_dated, rev_dated):
    """[[fy end, gain inside operating income]] per fiscal year, newest first."""
    oi, rev = dict(op_dated or []), dict(rev_dated or [])
    series = lambda c: dict(x.annual_series_dated(c))      # noqa: E731
    gp, opex, costs = series("GrossProfit"), series("OperatingExpenses"), series("CostsAndExpenses")
    lines = {c: series(c) for c in (SGA_TOTAL,) + SGA_PARTS + OPEX_LINES + OOI_LINES + OOI_CHARGES}
    best = {}
    for t, p in _live_tags(x, tuple((t, USD) for t in GAIN_TAGS), at):
        for d, v in x.annual_series_dated(t, p):
            if v and v > 0 and (d not in best or v > best[d]):
                best[d] = v
    out = [[d, v] for d, v in best.items() if rev.get(d) and v >= GAIN_MIN_SHARE * rev[d]
           and _gain_inside(v, oi.get(d), rev.get(d), gp.get(d), opex.get(d), costs.get(d),
                            _opex_line_sums(lambda c, d=d: lines[c].get(d)),
                            *_ooi(lambda c, d=d: lines[c].get(d)))]
    return sorted(out, reverse=True)


# Client funds (plan step 5, Katcha's pick 2026-12-23: the full rule). Money a payments or
# payroll firm holds FOR its customers comes with an equal debt to them, so it is not
# excess cash (Damodaran nets only cash the firm could pay out). The part of the
# customer liability that restricted cash and segregated customer-fund assets do not
# cover sits in the firm's cash and securities: it is taken out of cash on the same
# balance-sheet date. MELI FY2025: funds payable to customers 13,029M, restricted cash
# 9,867M -> 3,162M out of cash and short-term investments 6,299M.
# The lines sit in us-gaap, srt (MELI: srt:PayablesToCustomers) or the filer's own
# namespace, so every namespace companyfacts serves is read by name.
CLIENT_FUNDS_LIABILITY = re.compile(
    r"^(FundsPayableToCustomers|FundsPayableAndAmountsDueToCustomers|PayablesToCustomers"
    r"|CustomerFundsObligations?|ClientFundsObligations?|FundsPayableToUsers)(Current|Noncurrent)?$")
CLIENT_FUNDS_ASSET = re.compile(
    r"^(FundsHeldForClients|FundsHeldForCustomers|CustomerFundsHeld|FundsHeldOnBehalfOfCustomers"
    r"|FundsReceivableAndCustomerAccounts|CustomerFunds)(Current|Noncurrent)?$")
RESTRICTED_CASH_TAGS = ("RestrictedCashAndCashEquivalentsAtCarryingValue", "RestrictedCashCurrent",
                        "RestrictedCashAndCashEquivalentsNoncurrent", "RestrictedCashNoncurrent")
CLIENT_FUNDS_NOTE = ("client funds: %s owed to customers (%s) at %s, %s of it held in restricted "
                     "cash or segregated customer funds; the other %s sits in cash and securities "
                     "and is taken out of cash (customer money is not excess cash)")
CLIENT_FUNDS_NO_BACKING = ("DATA[warn] client funds: %s owed to customers (%s) at %s but no restricted "
                           "cash or segregated customer-fund line was read, so cash is left as filed")
CLIENT_FUNDS_UNREAD = ("DATA[info] client funds: restricted cash %s is %.0f%% of cash at %s but no "
                       "customer-funds liability line was read; if it is held for customers, cash may "
                       "still include their money")


def _instants_by_name(x, pattern):
    """{date: (sum, [concepts])} of every balance-sheet concept in any namespace whose name
    matches `pattern`, current and noncurrent legs summed on the same date."""
    out = {}
    for ns in x.all_ns.values():
        for name, body in ns.items():
            if not pattern.match(name):
                continue
            u, _ = _units(body, USD)
            best = {}
            for e in u or []:
                d = e.get("end")
                if d and not e.get("start") and e.get("val") is not None:
                    if d not in best or e.get("filed", "") > best[d].get("filed", ""):
                        best[d] = e
            for d, e in best.items():
                tot, names = out.get(d, (0.0, []))
                out[d] = (tot + e["val"], names + [name])
    return out


def _restricted_by_date(x):
    out = {}
    for tag in RESTRICTED_CASH_TAGS:
        for d, v in x.instants(tag).items():
            out[d] = out.get(d, 0.0) + v
    return out


def _fmt_m(v):
    return "%sM" % format(round(v / 1e6), ",")


def client_funds(x, at):
    """(gap_at, flags): gap_at(date) -> the customer money inside cash and securities on
    that balance-sheet date (0 when none, or when no backing line was read)."""
    liab = _instants_by_name(x, CLIENT_FUNDS_LIABILITY)
    seg = _instants_by_name(x, CLIENT_FUNDS_ASSET)
    rest = _restricted_by_date(x)
    flags = []

    def backing(d):
        r, s = rest.get(d), seg.get(d)
        return None if (r is None and s is None) else (r or 0.0) + (s[0] if s else 0.0)

    def gap_at(d):
        if d not in liab:
            return 0.0
        b = backing(d)
        return 0.0 if b is None else max(0.0, liab[d][0] - b)

    recent = sorted((d for d in liab if _recent(d, at.ref_end)), reverse=True)
    if recent:
        d = recent[0]
        owed, names = liab[d]
        b = backing(d)
        if b is None:
            flags.append(CLIENT_FUNDS_NO_BACKING % (_fmt_m(owed), "+".join(sorted(set(names))), d))
        elif owed > b:
            flags.append(CLIENT_FUNDS_NOTE % (_fmt_m(owed), "+".join(sorted(set(names))), d,
                                              _fmt_m(b), _fmt_m(owed - b)))
    else:
        cash = x.instants("CashAndCashEquivalentsAtCarryingValue")
        dates = sorted((d for d in rest if d in cash and _recent(d, at.ref_end)), reverse=True)
        if dates and cash[dates[0]] > 0 and rest[dates[0]] >= 0.5 * cash[dates[0]]:
            d = dates[0]
            flags.append(CLIENT_FUNDS_UNREAD % (_fmt_m(rest[d]), rest[d] / cash[d] * 100, d))
    return gap_at, flags


def _cash_date(x, ladders, at, prior=False):
    """The balance-sheet date _cash_and_securities reads (same rule), or None."""
    combined, cash_tags, _ = ladders
    dates = set()
    for tag in tuple(combined) + tuple(cash_tags):
        for e in x.entries(tag):
            d = e.get("end")
            if d and e.get("val") is not None and not e.get("start") and _recent(d, at.ref_end):
                dates.add(d)
    dates = sorted(dates, reverse=True)
    if prior and dates:
        d0 = _year_before(dates, dates[0])
        return d0
    return dates[0] if dates else None


def _apply_client_funds(x, at, out, ladders):
    """Take customer money out of cash, cash_prior and each invested-capital year."""
    gap_at, flags = client_funds(x, at)
    out["xbrl_flags"] += flags
    for field, prior in (("cash", False), ("cash_prior", True)):
        d = _cash_date(x, ladders, at, prior)
        g = gap_at(d) if d else 0.0
        if g and out.get(field) is not None:
            if g > out[field]:
                out["xbrl_flags"].append(
                    "DATA[warn] client funds: %s of customer money at %s is more than cash and "
                    "securities %s; cash read as 0" % (_fmt_m(g), d, _fmt_m(out[field])))
            out[field] = max(0.0, out[field] - g)
    for d, comp in (out.get("ic_components_dated") or {}).items():
        g = gap_at(d)
        if g:
            comp["cash"] = max(0.0, comp["cash"] - g)



def _extract(x, splits, cash_excludes_securities, fy_years=TREND_YEARS):

    rev, rev_concept, rev_alts = _pick(x, REV)
    rev, rev_concept, rev_alts = _prefer_top_line(x, rev, rev_concept, rev_alts)
    net_income, ni_concept, ni_alts = _pick(x, NI)
    revenue = _series(x, rev_concept, "revenue")
    clock = _Clock(x.latest_end(rev_concept), (revenue["revenue_annuals_dated"] or [[None]])[0][0])
    oi, op_concept, _ = _pick(x, OP, clock)
    ebit = None if op_concept else _derived_ebit(x, clock)
    stale = _stale_note(x, "operating income", OP, op_concept, clock,
                        "used %s" % op_concept if op_concept else "EBIT = pretax + interest")
    operating = ({"operating_income": oi, **_series(x, op_concept, "operating_income"),
                  "operating_income_derived": False} if op_concept else ebit)

    # The trend strip's fiscal-year ends come from the INCOME statement, since every
    # ratio there has it in the numerator; the balance sheet is read at these dates.
    fy_ends = [e for e, _ in (operating["operating_income_annuals_dated"]
                              or revenue["revenue_annuals_dated"])][:fy_years]
    at = _Anchor(x.latest_end(rev_concept), fy_ends)
    # E137: the revenue quarters are the calendar a YTD-only charge is attributed on
    at.quarter_calendar = revenue.get("revenue_quarters") or {}
    out = {
        "currency": x.currency(rev_concept) or "USD",
        "accounting_standard": x.standard,
        "latest_period_end": at.ref_end,
        "revenue": rev,
        "net_income": net_income,
        "concept_conflicts": _conflicts(("revenue", (rev, rev_concept, rev_alts)),
                                        ("net income", (net_income, ni_concept, ni_alts))),
        **revenue,
        **operating,
        **{field: rule(x, ladder, at) for field, (rule, ladder) in FIELD_LADDERS.items()},
        "q4_derived_ends": sorted(x.q4_derived),
        **panel_fy_series(x, rev_concept, op_concept, at, clock),
    }
    out["xbrl_flags"] = _gap_flags(
        x, at, rev_concept is None and REV,
        op_concept is None and out.get("operating_income") is None and OP + PRETAX,
        ni_concept is None and NI, out) + stale + at.notes
    if cash_excludes_securities:
        cash_only = ((), CASH_TAGS, ())
        out["cash"] = _cash_and_securities(x, cash_only, at)
        out["cash_prior"] = _cash_and_securities(x, cash_only, at, prior=True)
    _apply_client_funds(x, at, out, ((), CASH_TAGS, ()) if cash_excludes_securities
                        else ((COMBINED_CASH,), CASH_TAGS, STI_TAGS))
    dated = _split_adjust_dated(x, out, at, splits) if splits and x.standard == "us-gaap" else None
    out["split_boundaries"] = dated if dated is not None else _split_adjust(x, out, ni_concept)
    out["gain_ttm"], out["gain_concept"], note = _gain_ttm(
        x, rev, oi if op_concept else (ebit or {}).get("operating_income"), at)
    out["xbrl_flags"] += [note] if note else []
    # E130: the quarters of the TTM's gain concept, when the TTM gain is inside EBIT
    out["gain_quarters"] = _quarters_max(x, ((out["gain_concept"], USD),), at) if out["gain_concept"] else {}
    out["gain_annuals_dated"] = _gain_annuals(x, at, out.get("operating_income_annuals_dated"),
                                              out.get("revenue_annuals_dated"))
    out["prior_fallbacks"] = sorted(at.prior_fallbacks)
    out["nonop_source"] = at.nonop_source
    out["xbrl_flags"] += _check_share_scale(x, out)
    out["preferred_stock"], pref = _preferred(x, at)
    out["contingent_consideration"], owed = _contingent(x, at)
    out["shares_current"], flags = _current_shares(x, out, splits)
    out["xbrl_flags"] += flags + pref + owed
    _apply_capital_beside_equity(x, at, out)
    _window_charge_ttm(out)
    return out


# E154 (audit F43): a charge tag whose newest figure is a prior fiscal year has no YTD
# after that year, so x.ttm() handed the FY back as the "TTM" even when revenue's TTM is
# three quarters later (PEP: its FY2025 $1.99B impairment sat in a TTM ending Sep 2026;
# AMGN, CI, NEOG, BMY, HUM, TSLA; 36 of 180 filers). Each group's TTM is now the sum of
# its own quarter series over revenue's TTM window (the four newest revenue quarters,
# the window the trend test and window_addbacks read); a group with no quarter inside
# the window adds 0. Filers with no revenue quarters (20-F, 40-F) keep the FY figure,
# which IS their TTM. normalize_operating_income keeps E126's 3x-median and 25% rules.
CHARGE_GROUPS = ("impairment", "restructuring", "acquired_iprd")
CHARGE_MATCH_DAYS = 7


def _window_charge_ttm(out):
    from domain.one_time import _window
    rq = out.get("revenue_quarters") or {}
    ds = sorted(d for d in rq if rq.get(d))
    if not ds:
        return
    win = _window(ds, ds[-1])
    for n in CHARGE_GROUPS:
        q = out.get(n + "_quarters") or {}
        s = sum(v for d, v in q.items()
                if v and any(abs(_days(d, w)) <= CHARGE_MATCH_DAYS for w in win))
        out[n + "_ttm"] = s if s > 0 else None


# --------------------------------------------------------------------------- #
#  Stock splits                                                                #
# --------------------------------------------------------------------------- #
# A 10-K restates the years it presents for a split; years before them keep the old
# per-share basis forever. NVDA's diluted share series reads 24,514M ... 25,070M then
# 2,535M (10-for-1, 2024), its EPS 0.17 then 3.85. The filer's own split-ratio tag says
# WHICH factors exist; the series says WHERE each one falls. Requiring both keeps
# ordinary share growth (TSLA issued +30% in 2020) from being read as a split.
SPLIT_TAGS = ("StockholdersEquityNoteStockSplitConversionRatio1",
              "StockholdersEquityNoteStockSplitConversionRatio")
SPLIT_MATCH = 0.12              # a year-over-year share ratio within 12% of a filed factor


def _split_factors(x):
    """The split ratios the filer has tagged (forward splits only, > 1.5)."""
    out = set()
    for t in SPLIT_TAGS:
        for unit in ("pure", "shares"):
            for e in x.entries(t, (unit,)):
                v = e.get("val")
                if isinstance(v, (int, float)) and v > 1.5:
                    out.add(float(v))
    return out


def split_boundaries(dated_counts, factors):
    """[(date, cumulative factor)] for a newest-first [[date, share count]] series:
    every entry ON OR BEFORE `date` must be multiplied by the factor to be on today's
    basis. A boundary needs the year-over-year ratio to sit within 12% of a filed
    factor (or of the product of two)."""
    if not factors or len(dated_counts) < 2:
        return []
    # products only of two DIFFERENT filed factors (two splits inside one gap): f x f
    # would read a merger that doubles the share count, at a filer with an old 2-for-1,
    # as a second split
    cands = set(factors) | {a * b for a in factors for b in factors if a < b}
    out, cum = [], 1.0
    for (d0, v0), (d1, v1) in zip(dated_counts, dated_counts[1:]):
        if not v0 or not v1 or v1 <= 0:
            continue
        r = v0 / v1
        hit = min(cands, key=lambda f: abs(r / f - 1))
        if abs(r / hit - 1) <= SPLIT_MATCH:
            cum *= hit
            out.append((d1, cum))
    return out


def _factor_at(boundaries, date):
    """Cumulative factor that applies to a value dated `date`."""
    f = 1.0
    for d, cum in boundaries:
        if date <= d:
            f = cum
    return f


def _filing_factor(filed, splits):
    """Factor that puts a value filed on `filed` on today's share basis: a filing
    made after a split already restates every period it presents (ASC 260 is
    retrospective), one made before it does not."""
    f = 1.0
    for day, ratio in splits:
        if filed and filed < day:
            f *= ratio
    return f


def _annual_filed(x, concept, prefer):
    """{FY_end: filing date} for the entries annual_series_dated returns."""
    annuals = _newest_first(e for e in x.entries(concept, prefer) if _is_annual(e))
    return {e["end"]: e.get("filed") for e in _one_per_year(annuals)}


def _quarter_factors(x, concept, prefer, splits):
    """{quarter_end: factor} for quarters(concept). A Q4 derived as FY - 9M takes the
    factor its legs share, or None when a split falls between their filings."""
    es = x.entries(concept, prefer)
    out = {}
    for e in _newest_first(e for e in es if _is_quarter(e)):
        out.setdefault(e["end"], _filing_factor(e.get("filed"), splits))
    for fy in _one_per_year(_newest_first(e for e in es if _is_annual(e))):
        if fy["end"] in out:
            continue
        legs = [e for e in es if e.get("start") and e["end"] <= fy["end"]
                and _days(fy["start"], e["start"]) >= -7]
        fs = {_filing_factor(e.get("filed"), splits) for e in legs}
        out[fy["end"]] = fs.pop() if len(fs) == 1 else None
    return out


def _split_adjust_dated(x, d, at, splits):
    """Per-share history on today's basis from KNOWN split dates. Returns the splits
    that restated something (empty when none did), or None when `splits` is unusable.

    The share-ratio test in _split_adjust cannot see a split in a year the share count
    also grew for other reasons (TSLA 3:1 in 2022). With the dates known, the filing
    date of each value says which basis it is on, so no ratio test is needed."""
    splits = sorted((str(day)[:10], float(r)) for day, r in splits
                    if isinstance(r, (int, float)) and r > 0 and abs(r - 1) > 1e-9)
    if not splits:
        return None
    used = set()

    def fac(filed):
        f = _filing_factor(filed, splits)
        if f != 1.0:
            used.update(day for day, _ in splits if filed and filed < day)
        return f

    shares_c = "WeightedAverageNumberOfDilutedSharesOutstanding"
    shares = x.annual_series_dated(shares_c, SHARES)
    if shares:
        filed = _annual_filed(x, shares_c, SHARES)
        adj = [v * fac(filed.get(e)) for e, v in shares]
        if adj != [v for _, v in shares]:
            d["shares_diluted_annuals"] = adj
    eps = d.get("eps_annuals_dated") or []
    if eps:
        tag, unit = EPS_DILUTED
        filed = _annual_filed(x, tag, unit)
        d["eps_annuals_dated"] = [[e, round(v / fac(filed.get(e)), 4)] for e, v in eps]
    q = d.get("eps_quarters")
    if q:
        src = next(((t, p) for t, p in _live_tags(x, FIELD_LADDERS["eps_quarters"][1], at)
                    if x.quarters(t, p) == q), None)
        if src:
            fs = _quarter_factors(x, src[0], src[1], splits)
            adj = {}
            for e, v in q.items():
                f = fs.get(e, 1.0)
                if f is None:       # a derived Q4 whose legs sit on two bases
                    continue
                if f != 1.0:
                    used.update(day for day, _ in splits if day > e)
                adj[e] = round(v / f, 4)
            d["eps_quarters"] = adj
    return [(day, r) for day, r in splits if day in used]


def _split_adjust(x, d, ni_concept):
    """Put the share and per-share series on today's basis. Returns the factors found."""
    factors = _split_factors(x)
    if not factors:
        return []
    shares = x.annual_series_dated("WeightedAverageNumberOfDilutedSharesOutstanding", SHARES)
    bounds = split_boundaries(shares, factors)
    # where the share series stops early (GOOGL), net income / EPS stands in for it
    eps = d.get("eps_annuals_dated") or []
    if ni_concept and eps:
        ni = dict(x.annual_series_dated(ni_concept))
        implied = [[e, ni[e] / v] for e, v in eps if v and e in ni and ni[e] and ni[e] / v > 0]
        known = {b for b, _ in bounds}
        last = shares[-1][0] if shares else None
        extra = [(b, f) for b, f in split_boundaries(implied, factors)
                 if b not in known and (last is None or b < last)]
        if extra:
            base = bounds[-1][1] if bounds else 1.0
            bounds += [(b, f * base) for b, f in extra]
    if not bounds:
        return []
    if shares:
        d["shares_diluted_annuals"] = [v * _factor_at(bounds, e) for e, v in shares]
    if eps:
        d["eps_annuals_dated"] = [[e, round(v / _factor_at(bounds, e), 4)] for e, v in eps]
    q = d.get("eps_quarters")
    if q:
        # 10-Qs restate only one year back, so the quarterly series has its own
        # boundaries, found on the quarterly share count
        qs = list(x.quarters("WeightedAverageNumberOfDilutedSharesOutstanding", SHARES).items())
        qb = split_boundaries(qs, factors)
        adj = {}
        for e, v in q.items():
            # a Q4 derived as FY - 9M straddles two bases when a boundary sits inside
            # the year; it is dropped rather than shown wrong
            if e in x.q4_derived and any(0 < _days(b, e) < 366 for b, _ in qb):
                continue
            adj[e] = round(v / _factor_at(qb, e), 4)
        d["eps_quarters"] = adj
    return bounds


# Fields copied onto FinancialFacts, in provenance order.
POPULATED = (
    "currency", "accounting_standard", "revenue", "net_income", "operating_income", "eps_gaap",
    "shares_diluted", "total_debt", "cash", "equity", "capex", "dep_amort",
    "income_before_tax", "tax_expense", "revenue_annuals", "revenue_quarters",
    "operating_income_quarters", "eps_quarters",
    "cfo", "total_assets", "receivables", "interest_expense", "rnd_expense",
    "rnd_annuals", "operating_income_annuals",
    "equity_prior", "total_debt_prior", "cash_prior",
    "acquisitions_net", "intangible_amortization", "deferred_revenue", "deferred_revenue_prior",
    "operating_leases", "operating_leases_prior", "minority_interest", "preferred_stock",
    "contingent_consideration", "capital_beside_equity", "capital_beside_equity_prior",
    "shares_current",                # a COUNT, never FX-converted
    "nonop_investments_to_assets",   # a RATIO of two same-currency lines, never FX-converted
    "sbc",
    "shares_diluted_annuals",        # a COUNT, never FX-converted
    "receivables_prior", "inventory", "inventory_prior",
    "accounts_payable", "accounts_payable_prior",
    "eps_annuals_dated",
    "revenue_annuals_dated", "operating_income_annuals_dated",
    "cfo_annuals_dated", "capex_annuals_dated", "sbc_annuals_dated",
    "gross_profit_annuals_dated", "cost_of_revenue_annuals_dated",
    "ic_components_dated",
    "acquisitions_annuals_dated", "impairment_ttm", "impairment_annuals_dated", "restructuring_ttm",
    "restructuring_annuals_dated", "acquired_iprd_ttm", "acquired_iprd_annuals_dated",
    "gain_ttm", "gain_annuals_dated",
    "impairment_quarters", "restructuring_quarters", "acquired_iprd_quarters", "gain_quarters",
    "revenue_fy_dated", "gross_profit_fy_dated", "cost_of_revenue_fy_dated",
    "operating_income_fy_dated")
EBIT_DERIVED = ("operating_income", "operating_income_annuals", "operating_income_quarters")
QUARTER_FIELDS = ("revenue_quarters", "operating_income_quarters", "eps_quarters")


def populate(ff, companyfacts, splits=None, cash_excludes_securities=False):
    """Fill SEC-sourced fields into a FinancialFacts object (source tag 'sec')."""
    d = extract(companyfacts, splits, cash_excludes_securities)
    for k in POPULATED:
        ff.set(k, d.get(k), "sec")
    if d.get("operating_income_derived"):
        for k in EBIT_DERIVED:
            if d.get(k) is not None:
                ff.provenance[k] = "sec-derived (EBIT = pretax + interest)"
    for k in QUARTER_FIELDS:
        derived = sorted(set(d.get(k) or {}) & set(d.get("q4_derived_ends") or ()))
        if derived:
            ff.provenance[k] = (ff.provenance.get(k, "sec") + " + derived Q4 (FY - 9M YTD) for "
                                + ", ".join(derived))
    src = d.get("nonop_source")
    if src in (NONOP_NONE_FILED, NONOP_CURRENT_ONLY):
        ff.provenance["nonop_investments_to_assets"] = src
    elif src and d.get("nonop_investments_to_assets") is not None:
        ff.provenance["nonop_investments_to_assets"] = "sec (%s)" % src
    for c in d.get("concept_conflicts") or []:
        ff.flags.append("SEC tag conflict - " + c)
    for f in d.get("xbrl_flags") or []:
        ff.flags.append(f)
    if d.get("prior_fallbacks"):
        ff.flags.append("prior-year balance for " + ", ".join(d["prior_fallbacks"])
                        + " read at the previous fiscal year end (no balance filed a year "
                        "before the latest one)")
    if d.get("split_boundaries"):
        ff.flags.append("stock split: share and EPS history before "
                        + ", ".join(f"{b} (x{f:g})" for b, f in d["split_boundaries"])
                        + " restated to today's share basis")
    # A TTM EPS that straddles a split mixes the two bases (NVDA read 12.87 against
    # 2.13). Net income / diluted shares cannot: use it when they disagree 1.8x+.
    if ff.eps_gaap and ff.net_income and ff.shares_diluted:
        implied = ff.net_income / ff.shares_diluted
        if implied and (ff.eps_gaap / implied > 1.8 or implied / ff.eps_gaap > 1.8):
            ff.flags.append(f"TTM EPS {ff.eps_gaap:.2f} disagrees with net income / shares "
                            f"{implied:.2f} (split inside the TTM window?) - the latter used")
            ff.set("eps_gaap", round(implied, 4), "sec-derived (NI / diluted shares)")
    if d.get("latest_period_end"):
        ff.set("fiscal_year", d["latest_period_end"], "sec")
    return ff, d


# fetch (runs where SEC is reachable)
def fetch_companyfacts(cik, user_agent, requests_mod=None, timeout=30,
                       cache_dir=None, ttl_hours=12, min_interval=0.15):
    """Fetch SEC companyfacts, with a disk cache (filings change quarterly, so a
    short TTL avoids re-downloading multi-MB JSON every refresh) and a global
    throttle to respect SEC fair-access."""
    import requests as _r
    requests_mod = requests_mod or _r
    cik10 = str(cik).zfill(10)
    path = os.path.join(cache_dir, f"companyfacts_{cik10}.json") if cache_dir else None
    if path and os.path.exists(path):
        try:
            if (time.time() - os.path.getmtime(path)) < ttl_hours * 3600:
                with open(path, encoding="utf-8") as fh:
                    return json.load(fh)
        except Exception as e:
            log.warning("companyfacts cache read failed (%s): %s", cik10, e)
    _throttle(min_interval)
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json"
    try:
        r = requests_mod.get(url, headers={"User-Agent": user_agent}, timeout=timeout)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        # Serve the EXPIRED cache (flagged) instead of failing the ticker: filings
        # change quarterly, so stale-but-real beats nothing during an SEC outage.
        # Callers surface "_stale_cache" as a data flag.
        if path and os.path.exists(path):
            log.warning("SEC fetch failed (%s); serving stale cache: %s", cik10, e)
            try:
                with open(path, encoding="utf-8") as fh:
                    stale = json.load(fh)
                stale["_stale_cache"] = True
                return stale
            except Exception as e2:
                log.warning("stale companyfacts cache read failed (%s): %s", cik10, e2)
        raise
    if path:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            tmp = f"{path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, path)
        except Exception as e:
            log.warning("companyfacts cache write failed (%s): %s", cik10, e)
    return data
