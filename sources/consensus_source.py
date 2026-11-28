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
    disagreements: list = field(default_factory=list)   # human-readable notes


DISAGREE_PCT = 0.05     # next-year revenue or EPS apart by more than this is reported


def future_years(record, latest_fy):
    """Years that end after the last reported fiscal year."""
    return [y for y in record.years if not latest_fy or y.fy_end > str(latest_fy)[:10]]


def _apart(a, b):
    return a and b and abs(a - b) / abs(b) > DISAGREE_PCT


def _compare(chosen, other, latest_fy):
    c, o = future_years(chosen, latest_fy), future_years(other, latest_fy)
    if not c or not o or c[0].fy_end != o[0].fy_end:
        return None
    for name in ("revenue", "eps"):
        a, b = getattr(o[0], name), getattr(c[0], name)
        if a and b and _apart(a.mean, b.mean):
            return (f"{other.source} {name} {c[0].fy_end} {a.mean:,.4g} vs "
                    f"{chosen.source} {b.mean:,.4g} ({(a.mean / b.mean - 1) * 100:+.1f}%)")
    return None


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
        out.provenance[f] = f"{out.record.source} ({out.record.as_of})"
    for other in answered[1:]:
        note = _compare(out.record, other, latest_fy)
        if note:
            out.disagreements.append(note)
    return out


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
