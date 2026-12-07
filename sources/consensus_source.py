"""
consensus_source — one shape for analyst consensus, whatever the provider.

A provider is anything with a `name` and a `get(ticker)` that answers a
ConsensusRecord or a Refusal. `resolve` walks the providers in a fixed order, takes
the first usable record, and keeps every other answer beside it: a refusal keeps its
reason, and a record that disagrees with the chosen one is reported, never dropped.
Every field of the result names the provider it came from.

The record is the same one the file import (sources/consensus_import) parses, so
FMP, Yahoo, a connector export or a paid REST feed are swappable by ordering a list.
"""
from dataclasses import dataclass, field
from typing import Optional, Protocol, Union


@dataclass(frozen=True)
class Estimate:
    mean: float
    low: Optional[float] = None
    high: Optional[float] = None
    n: Optional[int] = None


@dataclass(frozen=True)
class ConsensusYear:
    fy_end: str                       # fiscal-year end, YYYY-MM-DD
    revenue: Optional[Estimate] = None
    ebit: Optional[Estimate] = None
    eps: Optional[Estimate] = None


@dataclass(frozen=True)
class PriceTarget:
    mean: Optional[float] = None
    median: Optional[float] = None
    low: Optional[float] = None
    high: Optional[float] = None
    n: Optional[int] = None


@dataclass(frozen=True)
class ConsensusRecord:
    ticker: str
    as_of: str                        # the day the provider's numbers were read
    source: str                       # e.g. "import:bigdata(fmp)", "fmp", "yahoo"
    currency: str
    years: tuple                      # ConsensusYear, oldest first
    price_target: Optional[PriceTarget] = None
    # the currency EPS and the price target are in when it is not `currency` (E158:
    # to_price_currency puts them on USD); None = the same as `currency`
    per_share_currency: Optional[str] = None


@dataclass(frozen=True)
class Refusal:
    source: str
    reason: str


class ConsensusSource(Protocol):
    name: str

    def get(self, ticker: str) -> Union[ConsensusRecord, Refusal]: ...


@dataclass
class Resolution:
    record: Optional[ConsensusRecord]
    provenance: dict = field(default_factory=dict)      # field -> source
    refusals: list = field(default_factory=list)        # [Refusal]
    disagreements: list = field(default_factory=list)   # compare() dicts
    others: list = field(default_factory=list)          # later records that passed


# FMP and the import file apart by more than this on a fiscal year's revenue, EBIT or
# EPS is shown as a warning; neither number replaces the other.
DISAGREE_PCT = 0.05
FIELDS = ("revenue", "ebit", "eps")
# E157 (K7b-verify F2): a provider can date the year the last 10-K reported at a month
# end after a 52/53-week SEC end (NVDA 2026-01-31 vs 2026-01-25); counted as unreported,
# the path gained a ~0% year and every year moved by one. A year ending within this many
# days after the last 10-K end IS that year; the next one ends ~365 days later.
REPORTED_YEAR_SLACK_DAYS = 45


def reported_cutoff(latest_fy):
    """The date an estimate year must end AFTER to be unreported: the last 10-K end plus
    REPORTED_YEAR_SLACK_DAYS (ISO). Falsy or undated input comes back unchanged."""
    import datetime as dt
    if not latest_fy:
        return latest_fy
    try:
        d = dt.date.fromisoformat(str(latest_fy)[:10])
    except ValueError:
        return latest_fy
    return (d + dt.timedelta(days=REPORTED_YEAR_SLACK_DAYS)).isoformat()
SAME_YEAR_DAYS = 10      # FMP dates a 52/53-week year by its period end, a file may round


def future_years(record, latest_fy):
    """Years that end after the last reported fiscal year (E157: by more than
    REPORTED_YEAR_SLACK_DAYS)."""
    cut = reported_cutoff(latest_fy)
    return [y for y in record.years if not cut or y.fy_end > str(cut)[:10]]


def tag(record):
    return f"{record.source} ({record.as_of})"


def _same_year(a, b):
    import datetime as dt
    da, db = dt.date.fromisoformat(a.fy_end), dt.date.fromisoformat(b.fy_end)
    return abs((da - db).days) <= SAME_YEAR_DAYS


def compare(chosen, other, latest_fy):
    """Every (fiscal year, field) where `other` is more than DISAGREE_PCT away from
    `chosen`, over the unreported years both carry."""
    out = []
    for c in future_years(chosen, latest_fy):
        o = next((y for y in future_years(other, latest_fy) if _same_year(c, y)), None)
        if o is None:
            continue
        for name in FIELDS:
            a, b = getattr(c, name), getattr(o, name)
            if not (a and b and a.mean):
                continue
            pct = (b.mean / a.mean - 1) * 100
            if abs(b.mean - a.mean) / abs(a.mean) > DISAGREE_PCT:
                out.append({"fy_end": c.fy_end, "field": name, "pct": round(pct, 1),
                            "chosen": chosen.source, "chosen_value": a.mean,
                            "other": other.source, "other_value": b.mean,
                            "text": (f"{other.source} {name} {c.fy_end} {b.mean:,.4g} vs "
                                     f"{chosen.source} {a.mean:,.4g} ({pct:+.1f}%)")})
    return out


def resolve(sources, ticker, latest_fy=None, check=None):
    """First record with 2+ future years wins; `check(record)` (filing alignment,
    units) may refuse it with a reason. Every source is asked, so a later one can
    still be compared against the winner."""
    out = Resolution(None)
    answered = []
    for src in sources:
        try:
            got = src.get(ticker)
        except Exception as e:                       # a provider bug is a refusal
            got = Refusal(src.name, f"error: {str(e)[:120]}")
        if isinstance(got, Refusal):
            out.refusals.append(got)
            continue
        why = check(got) if check else None
        if why is None and len(future_years(got, latest_fy)) < 2:
            why = "fewer than 2 unreported fiscal years"
        if why:
            out.refusals.append(Refusal(got.source, why))
            continue
        answered.append(got)
    if not answered:
        return out
    out.record = answered[0]
    for f in ("rev_growth_path", "forward_eps", "n_analysts", "price_target"):
        out.provenance[f] = tag(out.record)
    for other in answered[1:]:
        out.disagreements.extend(compare(out.record, other, latest_fy))
    out.others = answered[1:]
    return out


def _fmp_estimate(row, mean, low, high, n):
    from sources.fmp import _num
    m = _num(row, mean)
    if m is None:
        return None
    return Estimate(float(m), _num(row, low), _num(row, high),
                    int(_num(row, *n) or 0) if _num(row, *n) is not None else None)


def fmp_record(ticker, estimates, as_of, currency="USD"):
    """FMP analyst-estimates (annual) rows as a ConsensusRecord, or None without rows."""
    years = []
    for e in sorted((e for e in estimates or [] if isinstance(e, dict) and e.get("date")),
                    key=lambda e: e["date"]):
        rev = _fmp_estimate(e, "revenueAvg", "revenueLow", "revenueHigh",
                            ("numAnalystsRevenue", "numberAnalystsEstimatedRevenue",
                             "numberAnalystEstimatedRevenue"))
        years.append(ConsensusYear(
            str(e["date"])[:10], rev if rev and rev.mean > 0 else None,
            _fmp_estimate(e, "ebitAvg", "ebitLow", "ebitHigh", ("numAnalystsRevenue",)),
            _fmp_estimate(e, "epsAvg", "epsLow", "epsHigh", ("numAnalystsEps",))))
    return ConsensusRecord(ticker, as_of, "fmp", currency, tuple(years)) if years else None


class Fixed:
    """A ConsensusSource over an answer already in hand (FMP's cached estimates)."""

    def __init__(self, name, answer):
        self.name, self.answer = name, answer

    def get(self, ticker):
        return self.answer


def to_price_currency(record, fx):
    """E158: a record in the filer's reporting currency with its per-share figures (EPS,
    price target) put on the price's currency (USD) at `fx` (local -> USD, the rate the
    filer's facts were converted at). Revenue and EBIT stay in the reporting currency:
    the path reads them as ratios against the filed revenue in that currency. With no
    rate the per-share figures are dropped, never used as USD."""
    import dataclasses
    if record.currency == "USD":
        return record
    if fx:
        years = tuple(dataclasses.replace(y, eps=_scale(y.eps, fx)) for y in record.years)
        pt = record.price_target
        if pt is not None:
            pt = dataclasses.replace(pt, **{k: getattr(pt, k) * fx for k in ("mean", "median", "low", "high")
                                            if getattr(pt, k) is not None})
        return dataclasses.replace(record, years=years, price_target=pt, per_share_currency="USD")
    years = tuple(dataclasses.replace(y, eps=None) for y in record.years)
    return dataclasses.replace(record, years=years, price_target=None)


def _scale(e, k):
    import dataclasses
    if e is None:
        return None
    return dataclasses.replace(e, mean=e.mean * k, low=e.low * k if e.low is not None else None,
                               high=e.high * k if e.high is not None else None)


def revenue_path(record, latest_fy, latest_revenue):
    """[[growth, analysts], ...] from the last filed revenue, the shape
    ff.rev_growth_path already uses."""
    seq, path = latest_revenue, []
    for y in future_years(record, latest_fy):
        if not y.revenue or not seq:
            break
        path.append([round(y.revenue.mean / seq - 1, 4), int(y.revenue.n or 0)])
        seq = y.revenue.mean
    return path


def eps_rows(record):
    """[(fy_end, eps_mean)] for pipeline.consensus.ntm_eps."""
    return [(y.fy_end, y.eps.mean) for y in record.years if y.eps]
