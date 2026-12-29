"""
dataquality — is the DATA fit to score, before anything scores it. Pure; no network.

WHY THIS LAYER EXISTS
---------------------
Every other guard in this repo checks OUR CODE: the clock contract, the cross-path
invariants, the replay snapshot. But several defects were never code bugs at all — the
code was right and the DATA was wrong, and the code processed it with full confidence:

    TSM     SEC companyfacts stop at FY2024. On 2026-08-09 that is 20 months old, and
            the row still scored composite 3.95 / HOLD-Accumulate as though current.
            NVO and ASML — foreign filers too — both have FY2025, so this is not a
            structural limit, it is TSM specifically.
    AVGO    no long-term debt tag for FY2022-24, which made invested capital collapse
            and ROIC read 130%.
    ORCL    CostOfRevenue tagged only to 2018, so a "5-year" gross margin was built
            from 2017-2018 data.
    Yahoo   surprise lists arrive newest-first while every other source is oldest-first.

The exposure here is unbounded in a way the code checks are not: every ticker the user
adds brings a filing style nobody has looked at. So the rule is that the data states its
own condition BEFORE the engine trusts it, and anything degraded is visible on the card
and costs confidence — never silently averaged into a score.

SEVERITIES
    block  the figure should not be scored at all
    warn   scoreable, but the reader must be told and confidence drops
    note   worth surfacing, no penalty
"""
import datetime as dt
import re

from domain import contracts        # the unit contract — see FALLBACK_MONEY below

# An annual filer that has not produced a fiscal year end within this window is behind.
# 15 months allows a normal late filing (FY ends December, 20-F lands the following
# April, plus slack); beyond that the figures are describing a different company.
STALE_WARN_MONTHS = 15
STALE_BLOCK_MONTHS = 24
# A base period this old means interim quarters have been reported that the figures
# do not hold. A 10-Q filer is never past ~5 months; a 20-F filer reports quarters by
# 6-K, which carries no XBRL, so its base stays on the fiscal year (ASML and TSM ran
# on FY2025 in October 2026 with three 2026 quarters out: TSM TTM revenue +34%).
STALE_INTERIM_MONTHS = 6
# Confidence points removed per finding. Deliberately smaller than the -18 a missing
# critical field costs: stale data is still data, it is just older than it looks.
PENALTY = {"block": 25, "warn": 12, "note": 0}


def _months_between(a, b):
    return (b.year - a.year) * 12 + (b.month - a.month)


def staleness_months(fiscal_year, today=None):
    """How many months since the fiscal year end the figures describe. None if unknown."""
    if not fiscal_year:
        return None
    try:
        d = dt.date.fromisoformat(str(fiscal_year)[:10])
    except (TypeError, ValueError):
        return None
    return _months_between(d, today or dt.date.today())


def _gaps(dated, years=5):
    """Missing fiscal years inside the most recent `years` of a dated series.

    A gap is not a cosmetic issue: it is what made AVGO's invested capital collapse.
    Reported here so the row can say so, even where the consumer already handles it by
    shortening its window."""
    ends = sorted({d[:4] for d, _ in (dated or []) if isinstance(d, str)}, reverse=True)[:years]
    if len(ends) < 2:
        return []
    try:
        ys = sorted(int(y) for y in ends)
    except ValueError:
        return []
    return [str(y) for y in range(ys[0], ys[-1] + 1) if str(y) not in set(ends)]


def assess(ff, today=None):
    """[{code, severity, message, penalty}] — everything wrong with this row's data.

    Reads only what is on the facts object; safe to call before or after the engine."""
    found = [*_sec_gap(ff), *_staleness(ff, today), *_series_gaps(ff), *_short_history(ff),
             *_forward_eps(ff), *_currency(ff), *_fx_chain(ff)]
    return [{"code": code, "severity": severity, "message": message,
             "penalty": PENALTY[severity]} for code, severity, message in found]


def _sec_gap(ff):
    """A filing SEC companyfacts has not ingested (sources/sec_gap.py)."""
    g = getattr(ff, "sec_gap", None)
    if not g:
        return
    if g.get("checked") is False:
        yield ("sec_filing_list_unchecked", "note",
               f"ตรวจรายการงบที่ยื่นกับ SEC ไม่สำเร็จ ({g.get('error', '')}) "
               f"จึงไม่รู้ว่ามี 10-Q ใหม่ที่ companyfacts ยังไม่มีหรือไม่")
        return
    if g.get("read"):
        yield ("sec_filing_read_direct", "note",
               f"SEC companyfacts ยังไม่มี {g['form']} งวด {g['period']} (ยื่น {g['filed']}) "
               f"จึงอ่านตัวเลขจาก XBRL ของฉบับนั้นโดยตรง")
    elif str(getattr(ff, "fiscal_year", "") or "")[:10] > str(g.get("period") or "")[:10]:
        # live 2026-10-26: TSM's unread 20-F (2025-12-31) still warned "the figures lag
        # that period" and cost confidence while its base was the quarterly TTM to
        # 2026-09-30, which already covers it
        yield ("sec_filing_superseded", "note",
               f"SEC companyfacts ยังไม่มี {g['form']} งวด {g['period']} และอ่านเองไม่สำเร็จ "
               f"แต่ฐานตัวเลขเป็นงวด {str(ff.fiscal_year)[:10]} ที่ครอบคลุมงวดนั้นแล้ว")
    else:
        yield ("sec_filing_missing", "warn",
               f"มี {g['form']} งวด {g['period']} (ยื่น {g['filed']}) แต่ SEC companyfacts ยังไม่มี "
               f"และอ่านเองไม่สำเร็จ ({g.get('error', '')}) ตัวเลขจึงล้าหลังงวดนั้น")


def _staleness(ff, today):
    """How old the financials are."""
    age = staleness_months(getattr(ff, "fiscal_year", None), today)
    if age is None:
        yield ("no_fiscal_year", "warn",
               "ไม่รู้ว่างบล่าสุดเป็นงวดไหน — ตรวจความสดของข้อมูลไม่ได้")
    elif age >= STALE_BLOCK_MONTHS:
        yield ("stale_financials", "block",
               f"งบล่าสุดคืองวด {ff.fiscal_year} — เก่า {age} เดือน "
               f"(เกิน {STALE_BLOCK_MONTHS}) ตัวเลขอธิบายบริษัทคนละช่วงเวลากับราคาปัจจุบัน")
    elif age >= STALE_WARN_MONTHS:
        yield ("stale_financials", "warn",
               f"งบล่าสุดคืองวด {ff.fiscal_year} — เก่า {age} เดือน "
               f"(เกิน {STALE_WARN_MONTHS}) น่าจะมีงบใหม่กว่านี้แล้ว")
    elif age >= STALE_INTERIM_MONTHS:
        yield ("interim_not_used", "warn",
               f"ฐานตัวเลขคืองวด {ff.fiscal_year} (เก่า {age} เดือน) — บริษัทน่าจะรายงาน"
               f"ไตรมาสหลังจากนั้นแล้ว (6-K ไม่มี XBRL) มูลค่าจึงอิงงบที่ล้าหลังราคา")


def _series_gaps(ff):
    """Gaps inside the series the trend strip and the ROIC series ride on."""
    for name, label in (("revenue_annuals_dated", "รายได้"),
                        ("operating_income_annuals_dated", "operating income"),
                        ("cfo_annuals_dated", "กระแสเงินสดจากการดำเนินงาน"),
                        ("capex_annuals_dated", "capex")):
        g = _gaps(getattr(ff, name, None))
        if g:
            yield (f"gap_{name}", "note",
                   f"{label}: ปีงบขาด {', '.join(g)} — เทรนด์จะสั้นลงเท่าที่ต่อเนื่องจริง")
    ic = getattr(ff, "ic_components_dated", None) or {}
    if ic:
        g = _gaps([[d, 0] for d in ic])
        if g:
            yield ("gap_invested_capital", "warn",
                   f"ทุนที่ลงไป: ปีงบขาด {', '.join(g)} — ROIC รายปีจะข้ามช่วงนั้น "
                   f"(นี่คือกรณี AVGO ที่เคยทำให้ ROIC อ่านได้ 130%)")


def _short_history(ff):
    n_rev = len(getattr(ff, "revenue_annuals", None) or [])
    if 0 < n_rev < 3:
        yield ("short_history", "note",
               f"มีรายได้ย้อนหลังแค่ {n_rev} ปี — CAGR และเทรนด์จะไม่แสดง")


def _forward_eps(ff):
    """Forward EPS is the input BOTH point-value methods stand on (Fundamental PEG is
    justified_pe x forward_eps; FVP compounds it), so without consensus the fair value
    rests on a fallback the reader is never shown. A warn, not a block: the row is
    still worth showing, just not at face value."""
    if getattr(ff, "profitable", True) and not getattr(ff, "forward_eps", None):
        yield ("no_forward_eps", "warn",
               "ไม่มี forward EPS (consensus) — Fundamental PEG และ FVP ต่างก็ตั้งอยู่บนค่านี้ "
               "ตัวเลข fair value จึงมาจาก fallback ไม่ใช่ consensus จริง อย่าอ่านเป็นค่าแม่น")
    elif (getattr(ff, "forward_eps_n", 0) or 0) == 1:
        yield ("thin_forward_eps", "note",
               "forward EPS มาจากแหล่งเดียว — ไม่มีแหล่งที่สองยืนยัน")


def _currency(ff):
    """A non-USD row with no trace of a conversion."""
    ccy = getattr(ff, "currency", None)
    flags = getattr(ff, "flags", None) or []
    if ccy and ccy != "USD" and not any(str(f).startswith("converted") for f in flags):
        yield ("currency_unconverted", "block",
               f"งบเป็นสกุล {ccy} แต่ไม่พบร่องรอยการแปลงเป็น USD — "
               f"ตัวเลขเงินจะถูกเทียบกับราคาคนละสกุล")


# --- FX chain criteria C1-C6 (2026-12-14, the TSM case) ------------------------------
# A non-USD reporter's figures pass through up to three currencies (SEC's, a fallback's,
# the consensus record's). Each rule names one way TSM's row went silently wrong.
FX_RE = re.compile(r"([A-Z]{3})->USD ([0-9.]+)")
REFUSED_CCY_RE = re.compile(r"currency ([A-Z]{3}) is not the filer's")
FX_RATE_GAP = 0.05          # C6: SEC's rate vs the fallback's for the same currency
ANNUAL_LAG_DAYS = 456       # C3: last fiscal year more than ~15 months behind the base
PATH_TOL = 0.005            # C4: year-1 growth recomputed in one currency, 0.5 point
PATH_TOL_MIXED = 0.10      # C7 when year 1 is Yahoo's: a unit error is far larger
PATH_TOL_OWN = 0.03         # C7: vs the record's own last-year row (an estimate, not the filing)


def _rates(ff):
    """{currency: local -> USD rate} this refresh converted figures at."""
    out = {}
    for key in ("fx", "fx_fallback"):
        m = FX_RE.match(str((ff.provenance or {}).get(key) or ""))
        if m:
            out.setdefault(m.group(1), float(m.group(2)))
    return out


def _fx_chain(ff):
    prov = ff.provenance or {}
    rates = _rates(ff)
    cs = getattr(ff, "consensus_sources", None) or {}
    rec_ccy = (cs.get("currency") or "USD").upper()
    if not rates and rec_ccy == "USD" and str(ff.currency or "USD").upper() == "USD":
        return                                   # a USD filer with USD figures throughout
    # C1: every converted currency has a usable rate
    for key in ("fx", "fx_fallback"):
        v = prov.get(key)
        m = FX_RE.match(str(v or ""))
        if v and not (m and float(m.group(2)) > 0):
            yield ("fx_rate_unusable", "block", f"อัตราแลกเปลี่ยน ({key}) อ่านไม่ได้: {v}")
    # C2: a record refused for its currency while that currency has a rate
    for r in cs.get("refusals") or []:
        m = REFUSED_CCY_RE.search(str(r.get("reason") or ""))
        if m and m.group(1) in rates:
            yield ("fx_consensus_refused", "block",
                   f"consensus {r.get('source')} เป็น {m.group(1)} ถูกปฏิเสธว่าสกุลไม่ตรง ทั้งที่รอบนี้มีอัตรา "
                   f"{m.group(1)}->USD {rates[m.group(1)]:g} — ข้อมูลที่ใช้ได้ถูกทิ้ง")
    # C3: the last fiscal year keeps up with the figures' base period
    last, base = str(ff.last_annual_end or "")[:10], str(ff.fiscal_year or "")[:10]
    try:
        lag = (dt.date.fromisoformat(base) - dt.date.fromisoformat(last)).days
    except ValueError:
        lag = None
    if lag is not None and lag > ANNUAL_LAG_DAYS:
        yield ("fx_annual_year_lags", "warn",
               f"ปีงบล่าสุด {last} ห่างจากงวดของตัวเลข {base} {lag} วัน — consensus จะนับปีจากปีที่เก่าเกินไป")
    # C4: the consensus revenue path is one-currency arithmetic
    src = str(prov.get("rev_growth_path") or "")
    years = cs.get("years") or []
    if src.startswith("import:") and rec_ccy != "USD" and ff.rev_growth_path and years:
        k = rates.get(rec_ccy)
        rev = (ff.revenue_annuals or [None])[0]
        fut = [y for y in years if str(y.get("fy_end") or "")[:10] > last and y.get("revenue")]
        if not k:
            yield ("fx_path_no_rate", "block",
                   f"เส้นทาง consensus เป็น {rec_ccy} แต่ไม่มีอัตรา {rec_ccy}->USD ของรอบนี้")
        elif rev and fut:
            g = fut[0]["revenue"] / (rev / k) - 1
            if abs(g - ff.rev_growth_path[0][0]) > PATH_TOL:
                yield ("fx_path_mixed", "block",
                       f"การเติบโตปีแรก {ff.rev_growth_path[0][0]:+.1%} ไม่ตรงกับที่คิดใน {rec_ccy} "
                       f"ล้วน ({g:+.1%}) — ตัวตั้งกับตัวหารคนละสกุล")
    # C7: whatever the source, year-1 growth agrees with the record's own last-year row
    # (both in its currency). TSM 2026-12-14: FMP's TWD estimates over a USD anchor gave
    # +100% where FMP itself said +44%.
    if ff.rev_growth_path and years and last:
        try:
            ld = dt.date.fromisoformat(last)
        except ValueError:
            ld = None
        own = [y for y in years if y.get("revenue") and ld and
               abs((dt.date.fromisoformat(str(y["fy_end"])[:10]) - ld).days) <= 20]
        nxt = [y for y in years if y.get("revenue") and str(y.get("fy_end") or "")[:10] > last]
        if own and nxt:
            g_rec = nxt[0]["revenue"] / own[-1]["revenue"] - 1
            g = ff.rev_growth_path[0][0]
            # Yahoo's year 1 is a second opinion (its own ratio), not this record's
            if abs(g - g_rec) > (PATH_TOL_MIXED if "+" in src else PATH_TOL_OWN):
                yield ("fx_path_vs_record", "block",
                       f"การเติบโตปีแรกในโมเดล {g:+.1%} ต่างจากที่ consensus เอง ({cs.get('chosen')}) "
                       f"บอก {g_rec:+.1%} — ตัวตั้งกับตัวหารน่าจะคนละสกุลหรือคนละหน่วย")
    # C5: per-share consensus figures, once in USD, give a sane forward P/E on the price
    eps_ccy = (cs.get("per_share_currency") or rec_ccy).upper()
    eps = next((y.get("eps") for y in years
                if str(y.get("fy_end") or "")[:10] > last and y.get("eps")), None)
    if rec_ccy != "USD" and eps and eps > 0 and ff.price:
        if eps_ccy != "USD":
            yield ("fx_eps_unconverted", "block",
                   f"EPS consensus ยังเป็น {eps_ccy} ไม่ได้แปลงเป็น USD เทียบกับราคา")
        else:
            from sources.consensus_import import PE_BAND
            pe = ff.price / eps
            if not PE_BAND[0] <= pe <= PE_BAND[1]:
                yield ("fx_eps_scale", "block",
                       f"EPS consensus หลังแปลงเป็น USD ให้ forward P/E {pe:,.1f}x (นอกช่วง "
                       f"{PE_BAND[0]:g}-{PE_BAND[1]:g}) — หน่วยหรืออัตราส่วนหุ้นต่อ ADR อาจผิด")
    # C6: SEC's rate and the fallback's rate for the same company's years agree
    m = FX_RE.match(str(prov.get("fx_sec_implied") or ""))
    k = rates.get(m.group(1)) if m else None
    if m and k:
        gap = abs(float(m.group(2)) / k - 1)
        if gap > FX_RATE_GAP:
            yield ("fx_rate_gap", "warn",
                   f"อัตรา {m.group(1)}->USD ที่ SEC ใช้ ({float(m.group(2)):g}) ต่างจากแหล่งสำรอง ({k:g}) "
                   f"{gap:.0%} — การเติบโตข้ามปีระหว่างสองแหล่งคลาดได้เท่านี้")


def worst(findings):
    """block > warn > note > None."""
    for s in ("block", "warn", "note"):
        if any(f["severity"] == s for f in findings or []):
            return s
    return None


def total_penalty(findings):
    """Confidence points to remove. One penalty per SEVERITY, not per finding — five
    notes about missing years are one data-quality problem, not five."""
    seen, total = set(), 0
    for f in findings or []:
        if f["severity"] not in seen:
            seen.add(f["severity"])
            total += f["penalty"]
    return total


# Fields FMP's annual statements can refresh. Everything NOT on this list stays as SEC
# gave it — see refresh_from_fallback for why that is the dangerous part.
FALLBACK_SCALARS = ("revenue", "operating_income", "net_income", "eps_gaap",
                    "shares_diluted", "income_before_tax", "tax_expense",
                    "total_debt", "cash", "equity", "capex", "dep_amort", "sbc",
                    "cfo", "total_assets", "interest_expense", "rnd_expense")
# SEC scalars the fallback has no figure for. Left in place they pair an old fiscal
# year with the new one (TSM: FY2025 revenue beside FY2024 CFO and FY2023 balances),
# so they are cleared and the engine reads them as missing, which it handles.
FALLBACK_CLEARS = ("cfo", "total_assets", "interest_expense", "rnd_expense",
                   "receivables", "receivables_prior", "inventory", "inventory_prior",
                   "accounts_payable", "accounts_payable_prior", "deferred_revenue",
                   "deferred_revenue_prior", "equity_prior", "cash_prior", "total_debt_prior",
                   "operating_leases", "operating_leases_prior", "minority_interest", "preferred_stock",
                   "contingent_consideration", "acquisitions_net",
                   "shares_current", "capital_beside_equity", "capital_beside_equity_prior",
                   "intangible_amortization",
                   "impairment_ttm", "restructuring_ttm", "acquired_iprd_ttm", "gain_ttm")
# The fields above that carry a CURRENCY, derived from the unit contract so the two
# lists cannot drift (a hand-typed list once omitted eps_gaap and left TSM's EPS in
# TWD beside a USD ADR price). `shares_diluted` is excluded by construction: a COUNT.
FALLBACK_MONEY = tuple(f for f in FALLBACK_SCALARS
                       if contracts.UNIT.get(f) in (contracts.MONEY, contracts.PER_SHARE))

# SEC-derived series that describe a DIFFERENT set of years once the scalars come from a
# newer source. Cleared, not kept: a fresh FY2025 revenue divided by a stale FY2023
# series entry is the TTM-vs-FY mismatch again.
FALLBACK_INVALIDATES = ("revenue_annuals", "revenue_annuals_dated",
                        "operating_income_annuals", "operating_income_annuals_dated",
                        "cfo_annuals_dated", "capex_annuals_dated", "sbc_annuals_dated",
                        "gross_profit_annuals_dated", "cost_of_revenue_annuals_dated",
                        "rnd_annuals", "shares_diluted_annuals", "acquisitions_annuals_dated",
                        "restructuring_annuals_dated", "acquired_iprd_annuals_dated",
                        "impairment_annuals_dated", "gain_annuals_dated")


def fallback_rate(alt_currency, sec_currency, sec_fx, fetch_rate):
    """The FX rate to convert a FALLBACK source's figures with, or None when it cannot
    be established — in which case the fallback MUST NOT be used.

    `sec_fx` describes the currency SEC reported; never reuse it for another source's
    numbers. TSM's 20-F carries a USD convenience translation (SEC reads USD, no rate)
    while FMP reports the same company in TWD.

    None means REFUSE THE FALLBACK. Stale-but-coherent beats fresh-but-mixed: a row
    silently denominated in two currencies is not recoverable."""
    alt = (alt_currency or "USD").upper()
    if alt == "USD":
        return 1.0
    if alt == (sec_currency or "USD").upper() and sec_fx:
        return sec_fx                       # same currency, rate already fetched
    try:
        return fetch_rate(alt) or None
    except Exception:
        return None


def apply_stale_fallback(ff, alt, sec_currency, sec_fx, fetch_rate, keep_series=False):
    """The whole stale-financials decision in one testable place: get the right rate,
    apply the fallback only if it is genuinely newer, convert what it moved, and say
    what happened. Returns (applied, [notes]) — the caller attaches the notes."""
    notes = []
    # named fx_rate, not rate: contracts.fx_conversion_sites finds every place money is
    # multiplied by an exchange rate by looking for `* ...fx...`.
    fx_rate = fallback_rate(getattr(alt, "currency", None), sec_currency, sec_fx, fetch_rate)
    ccy = (getattr(alt, "currency", None) or "USD").upper()
    if not fx_rate:
        notes.append(f"งบสำรองรายงานเป็น {ccy} แต่หาอัตราแลกเปลี่ยนไม่ได้ — ไม่ใช้แหล่งสำรอง "
                     "คงงบเดิมไว้และหัก confidence (ตัวเลขคนละสกุลปนกันอันตรายกว่างบเก่า)")
        return False, notes
    if not fallback_is_fresher(getattr(ff, "fiscal_year", None), getattr(alt, "fiscal_year", None)):
        notes.append("แหล่งสำรองไม่ได้ใหม่กว่า SEC — คงตัวเลขเดิมไว้และหัก confidence")
        return False, notes
    # Convert the FALLBACK's own figures before they move. Converting ff afterwards
    # also multiplied the SEC values the fallback did not replace (already USD), and
    # TSM's capex came out 32x too small.
    _record_sec_implied_rate(ff, alt, ccy)
    if fx_rate != 1.0:
        for k in FALLBACK_MONEY:
            v = getattr(alt, k, None)
            if isinstance(v, (int, float)):
                setattr(alt, k, v * fx_rate)
        if alt.revenue_annuals:                 # carried over below (refresh_from_fallback)
            alt.revenue_annuals = [v * fx_rate for v in alt.revenue_annuals]
    applied, note = refresh_from_fallback(ff, alt, keep_series)
    notes.append(note)
    if fx_rate != 1.0:
        # the rate this source's currency was converted at: a consensus record in that
        # currency (FMP, the Bigdata import: TSM in TWD) is checked and anchored at it
        ff.provenance["fx_fallback"] = f"{ccy}->USD {round(fx_rate, 6)}"
        notes.append(f"converted {ccy}->USD @ {round(fx_rate, 4)} "
                     "(แหล่งสำรอง — คนละสกุลกับที่ SEC รายงาน)")
    return True, notes


def _record_sec_implied_rate(ff, alt, ccy):
    """C6: the rate SEC's USD figures imply for a year both sources report (the
    fallback's second fiscal year, in its own currency), as provenance fx_sec_implied."""
    revs, fy = getattr(alt, "revenue_annuals", None) or [], str(getattr(alt, "fiscal_year", "") or "")[:10]
    if ccy == "USD" or len(revs) < 2 or not revs[1] or not fy:
        return
    try:
        prev = dt.date.fromisoformat(fy).replace(year=int(fy[:4]) - 1)
    except ValueError:
        return
    for d, v in ff.revenue_annuals_dated or []:
        try:
            near = abs((dt.date.fromisoformat(str(d)[:10]) - prev).days) <= 20
        except ValueError:
            continue
        if near and v:
            ff.provenance["fx_sec_implied"] = f"{ccy}->USD {round(v / revs[1], 4)}"
            return


def fallback_is_fresher(sec_fiscal_year, alt_fiscal_year):
    """True when the alternative source is reporting a strictly later fiscal year end."""
    try:
        a = dt.date.fromisoformat(str(sec_fiscal_year)[:10]) if sec_fiscal_year else None
        b = dt.date.fromisoformat(str(alt_fiscal_year)[:10]) if alt_fiscal_year else None
    except (TypeError, ValueError):
        return False
    return bool(b and (a is None or b > a))


def refresh_from_fallback(ff, alt_facts, keep_series=False):
    """Replace stale SEC scalars with a fresher source's, and DROP the SEC series that
    those scalars no longer belong with. Returns (applied, note).

    Keeping the SEC series would put a value from one clock beside a series from
    another. A blank strip that says why is correct; a strip drawn from two different
    years of the same company is not.

    `alt_facts` is a FinancialFacts already populated by the fallback source.
    `keep_series` (pipeline/quarterly.py): the scalars are a TTM ending AFTER the filed
    fiscal year whose series stay correct as fiscal-year history, the shape every US
    10-Q filer has (TTM scalars, FY series), so the series are kept."""
    if not fallback_is_fresher(getattr(ff, "fiscal_year", None),
                               getattr(alt_facts, "fiscal_year", None)):
        return False, None
    old_fy = getattr(ff, "fiscal_year", None)
    moved = []
    for name in FALLBACK_SCALARS:
        v = getattr(alt_facts, name, None)
        if v is not None:
            ff.set(name, v, (alt_facts.provenance or {}).get(name, "fallback"))
            moved.append(name)
    ff.set("fiscal_year", alt_facts.fiscal_year, "fallback")
    cleared = []
    # every old-period figure the fallback did not replace (a share COUNT excepted: it
    # barely moves in a year and every per-share figure divides by it)
    stale = [n for n in (*FALLBACK_SCALARS, *FALLBACK_CLEARS) if n != "shares_diluted"]
    for name in dict.fromkeys(stale):
        if name not in moved and getattr(ff, name, None) is not None:
            setattr(ff, name, None)
            (ff.provenance or {}).pop(name, None)
            cleared.append(name)
    dropped = []
    # D29 (audit 2026-12-13): only the POSITIONAL series ([0] = "the latest year") go:
    # beside scalars from a newer period their [0] would read as the wrong year. A DATED
    # series names its own fiscal year, so it stays as history; the moat (5 filed years
    # of ROIC) and the margin history read it (TSM: FMP's FY2025 scalars over SEC's
    # FY2020-24 20-F series left no ROIC history and an unmeasurable moat).
    for name in (() if keep_series else FALLBACK_INVALIDATES):
        if name.endswith("_dated"):
            continue
        if getattr(ff, name, None):
            setattr(ff, name, [] if not isinstance(getattr(ff, name), dict) else {})
            dropped.append(name)
    # TSM 2026-12-14: an annual fallback is the new last fiscal year. Its own revenue
    # series (one source, one clock, [0] = its fiscal year) replaces the dropped one and
    # its year joins the dated history, so the last 10-K year is the fallback's, not the
    # older SEC year the consensus years would otherwise be counted from.
    fy = str(alt_facts.fiscal_year or "")[:10]
    if not keep_series and fy and getattr(alt_facts, "revenue_annuals", None):
        ff.set("revenue_annuals", list(alt_facts.revenue_annuals), "fallback/annual")
        dated = [list(x) for x in (ff.revenue_annuals_dated or []) if str(x[0])[:10] != fy]
        ff.revenue_annuals_dated = sorted([[fy, alt_facts.revenue_annuals[0]]] + dated,
                                          key=lambda x: str(x[0]), reverse=True)
    if keep_series:
        return True, (f"ฐานตัวเลขเลื่อนจากงวด {old_fy} เป็น TTM ถึง {alt_facts.fiscal_year} "
                      f"({len(moved)} รายการ) · ค่างวดเก่าที่ไม่มีตัวแทน {len(cleared)} รายการถูกล้าง "
                      f"· ซีรีส์รายปีคงไว้ (เป็นข้อมูลปีงบ)")
    note = (f"งบจาก SEC เก่า ({old_fy}) — ใช้ตัวเลขจากแหล่งสำรองงวด {alt_facts.fiscal_year} แทน "
            f"{len(moved)} รายการ · ซีรีส์ย้อนหลังของ SEC ถูกล้าง {len(dropped)} ชุด "
            f"และค่างวดเก่าที่ไม่มีตัวแทน {len(cleared)} รายการ "
            f"เพราะคนละงวดกับตัวเลขใหม่ · ซีรีส์ที่มีวันที่กำกับ (ROIC/margin รายปี) คงไว้เป็นประวัติถึงปี {old_fy}")
    return True, note


def apply(ff, today=None):
    """Assess, attach the messages to ff.flags, and return the findings.

    Flags are prefixed so the card can style them and so a later reader can tell a
    data-condition warning from a valuation caveat."""
    findings = assess(ff, today)
    for f in findings:
        note = f"DATA[{f['severity']}] {f['message']}"
        if note not in ff.flags:
            ff.flags.append(note)
    return findings
