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
SAME_YEAR_DAYS = 10      # FMP dates a 52/53-week year by its period end, a file may round


def future_years(record, latest_fy):
    """Years that end after the last reported fiscal year."""
    return [y for y in record.years if not latest_fy or y.fy_end > str(latest_fy)[:10]]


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
