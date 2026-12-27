"""The default preset with today's market terms: `MarketData.preset()`.

A term comes from a web source (`market_sources.py`) or, if that source fails, from
`DEFAULT_TERMS`. The result says which one for every term. `PRESETS` and `calculate()`
do not use this module, so they work without a network.

Nothing downloads at import. The first call of `preset()` downloads, and later calls
use the readings in memory until they are too old.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from threading import Lock

from pydantic import BaseModel, Field

from .market_sources import SOURCES, MarketQuery, Reading, Source
from .models import CalculatorInput, LoanType
from .presets import DEFAULT_TERMS, build_default_preset

_logger = logging.getLogger(__name__)

# The fastest source has a new number once per banking day.
_REFRESH_AFTER = timedelta(hours=6)
_RETRY_AFTER = timedelta(minutes=15)


class TermStatus(str, Enum):
    """Where the value of a term comes from."""

    LIVE = "live"  # the source, read successfully within the last hours
    STALE = "stale"  # the source, but it fails now: the last value it gave
    DEFAULT = "default"  # DEFAULT_TERMS, not the market


class MarketTerm(BaseModel):
    """One term of one loan in the preset, and where its value comes from."""

    loan_type: LoanType
    name: str = Field(description="The name of the field in `LoanSpec`.")
    value: Decimal
    status: TermStatus
    source: str | None = Field(
        description="The source that gives this term, also if it fails. None if no "
        "source gives it: the value is then always the default."
    )
    url: str | None
    as_of: date | None = Field(
        description="The date that the source gives for the value. None for a default, "
        "and for a source without a date."
    )
    retrieved_at: datetime | None = Field(
        description="When we read the value from the source. None for a default."
    )
    problem: str | None = Field(description="Why the value is not live.")


class MarketPreset(BaseModel):
    """The default preset on market terms. `terms` has every term of its loans."""

    query: MarketQuery
    calculation: CalculatorInput
    terms: list[MarketTerm]


@dataclass(frozen=True)
class _Snapshot:
    """The last successful reading of a source, and the problem if it fails now."""

    reading: Reading | None = None
    retrieved_at: datetime | None = None
    problem: str | None = None


class _CachedSource:
    """A source that downloads only when its last reading is too old."""

    def __init__(self, source: Source, clock: Callable[[], datetime]) -> None:
        self.source = source
        self._clock = clock
        self._lock = Lock()  # concurrent callers wait for one download
        self._snapshot = _Snapshot()
        self._next_download: datetime | None = None

    def read(self) -> _Snapshot:
        with self._lock:
            now = self._clock()
            if self._next_download is None or now >= self._next_download:
                self._snapshot = self._download(now)
                failed = self._snapshot.problem is not None
                self._next_download = now + (_RETRY_AFTER if failed else _REFRESH_AFTER)
            return self._snapshot

    def _download(self, now: datetime) -> _Snapshot:
        try:
            return _Snapshot(self.source.fetch(), now)
        except Exception as error:  # a web page can fail in any way
            _logger.warning("%s failed", self.source.name, exc_info=True)
            problem = f"{type(error).__name__}: {error}"
            return replace(self._snapshot, problem=problem)


class MarketData:
    """Reads the sources, keeps their readings in memory, and builds the preset."""

    def __init__(
        self,
        sources: Iterable[Source] = SOURCES,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._clock = clock
        self._sources = [_CachedSource(source, clock) for source in sources]

    def preset(self, query: MarketQuery) -> MarketPreset:
        """The default preset with market terms, starting today.

        Can take some seconds when it downloads. A source that fails does not raise an
        error: its terms are then stale or default.
        """
        with ThreadPoolExecutor(max_workers=len(self._sources)) as pool:
            snapshots = list(pool.map(_CachedSource.read, self._sources))

        terms = {
            (loan_type, name): _default_term(loan_type, name, value)
            for loan_type, loan_terms in DEFAULT_TERMS.items()
            for name, value in asdict(loan_terms).items()
            if value is not None
        }
        for cached, snapshot in zip(self._sources, snapshots, strict=True):
            for term in _source_terms(cached.source, snapshot, query, terms):
                terms[term.loan_type, term.name] = term

        loan_terms = dict(DEFAULT_TERMS)
        for (loan_type, name), term in terms.items():
            loan_terms[loan_type] = replace(loan_terms[loan_type], **{name: term.value})
        return MarketPreset(
            query=query,
            calculation=build_default_preset(
                loan_terms, start_date=self._clock().date()
            ),
            terms=list(terms.values()),
        )


def _default_term(loan_type: LoanType, name: str, value: Decimal) -> MarketTerm:
    return MarketTerm(
        loan_type=loan_type,
        name=name,
        value=value,
        status=TermStatus.DEFAULT,
        source=None,
        url=None,
        as_of=None,
        retrieved_at=None,
        problem="No source gives this term.",
    )


def _source_terms(
    source: Source,
    snapshot: _Snapshot,
    query: MarketQuery,
    defaults: dict[tuple[LoanType, str], MarketTerm],
) -> list[MarketTerm]:
    """The terms that the source provides. They are defaults if it was never read."""
    origin = {"source": source.name, "url": source.url, "problem": snapshot.problem}
    if snapshot.reading is None:
        return [defaults[key].model_copy(update=origin) for key in source.provides]
    values = source.terms(snapshot.reading.data, query)
    return [
        MarketTerm(
            loan_type=loan_type,
            name=name,
            value=values[loan_type, name],
            status=TermStatus.STALE if snapshot.problem else TermStatus.LIVE,
            as_of=snapshot.reading.as_of,
            retrieved_at=snapshot.retrieved_at,
            **origin,
        )
        for loan_type, name in source.provides
    ]
