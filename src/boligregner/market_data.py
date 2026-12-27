"""`MarketData`: downloads the sources when needed, and keeps their readings in memory.

Nothing downloads at import. A source downloads at its first `read()`, and again when
its reading is too old.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from threading import Lock

from .market_sources import SOURCES, Reading, Source

_logger = logging.getLogger(__name__)

# The fastest source has a new number once per banking day.
_REFRESH_AFTER = timedelta(hours=6)
_RETRY_AFTER = timedelta(minutes=15)


class SourceUnavailable(Exception):
    """A source fails, and it has no earlier reading."""


@dataclass(frozen=True)
class Snapshot:
    """The last successful reading of a source, and the problem if it fails now."""

    reading: Reading | None = None
    retrieved_at: datetime | None = None
    problem: str | None = None


class _CachedSource:
    """A source that downloads only when its last reading is too old."""

    def __init__(
        self, fetch: Callable[[], Reading], clock: Callable[[], datetime]
    ) -> None:
        self._fetch = fetch
        self._clock = clock
        self._lock = Lock()  # concurrent callers wait for one download
        self._snapshot = Snapshot()
        self._next_download: datetime | None = None

    def read(self) -> Snapshot:
        with self._lock:
            now = self._clock()
            if self._next_download is None or now >= self._next_download:
                self._snapshot = self._download(now)
                failed = self._snapshot.problem is not None
                self._next_download = now + (_RETRY_AFTER if failed else _REFRESH_AFTER)
            return self._snapshot

    def _download(self, now: datetime) -> Snapshot:
        try:
            return Snapshot(self._fetch(), now)
        except Exception as error:  # a web page can fail in any way
            _logger.warning("a market data source failed", exc_info=True)
            problem = f"{type(error).__name__}: {error}"
            return replace(self._snapshot, problem=problem)


class MarketData:
    """The readings of all sources. ``fetch`` replaces the downloads in tests."""

    def __init__(
        self,
        fetch: Mapping[Source, Callable[[], Reading]] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        fetch = fetch or {source: source.fetch for source in SOURCES}
        self._sources = {s: _CachedSource(f, clock) for s, f in fetch.items()}

    def read(self, source: Source) -> Snapshot:
        """The reading of a source, also when it fails now but worked before.

        Can take some seconds. Raises SourceUnavailable if it never worked.
        """
        snapshot = self._sources[source].read()
        if snapshot.reading is None:
            raise SourceUnavailable(f"{source.name} fails: {snapshot.problem}")
        return snapshot
