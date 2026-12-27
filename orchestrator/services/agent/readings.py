"""Readings for the agent's tools, reduced in the store and never loaded here (CAVEAT-1766).

The comparison assistant computed a mean by loading every row of the window into Python; a
month of ten-second readings is about 270,000 of them. The aggregate lane already has the
store-side statements for every layout this project reads (MySQL wide and narrow, PostgreSQL,
TimescaleDB, Cassandra), so this module only calls them for the points a tool selected and
says, for each point, whether it was read, held nothing, or could not be read.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from shared.utils import get_logger

from .catalogue import Point

logger = get_logger(__name__)

STAMP = "%Y-%m-%d %H:%M:%S"


@dataclass(frozen=True)
class Stat:
    """One point's readings over a window."""

    n: int
    low: float
    high: float
    mean: float
    total: float
    first: Optional[datetime]
    last: Optional[datetime]
    above: int = 0
    #: Readings outside the physical range of the quantity: counted, and in no figure here.
    left_out: int = 0


@dataclass(frozen=True)
class Newest:
    """One point's newest reading."""

    value: float
    at: datetime
    #: False when the value is outside the physical range of the quantity.
    possible: bool = True


@dataclass(frozen=True)
class Bucket:
    """One point's readings over one slice of a window."""

    index: int
    n: int
    mean: float
    low: Optional[float] = None
    high: Optional[float] = None


class StoreReader:
    """Reads points from their own stores. Times in and out are naive UTC, as the stores are."""

    def __init__(self, adapter_getter: Callable[[str], Any]) -> None:
        self._get = adapter_getter

    def _by_store(self, points: Sequence[Point]) -> Dict[str, List[Point]]:
        groups: Dict[str, List[Point]] = {}
        for p in points:
            groups.setdefault(p.store, []).append(p)
        return groups

    async def _run(self, points: Sequence[Point], call: Callable[..., Any]) -> Tuple[list, Dict]:
        """``call(adapter, uuids)`` once a store; (everything returned, uuid -> why not read)."""
        from orchestrator.services.aggregate_lane import layout_of

        out: list = []
        failed: Dict[str, str] = {}
        for store, members in self._by_store(points).items():
            uuids = [p.uuid for p in members]
            adapter = self._get(store) if store else None
            if adapter is None:
                failed.update({u: f"no reader for store '{store}'" for u in uuids})
                continue
            if layout_of(adapter) == "pg_wide" and hasattr(adapter, "_detect_narrow"):
                await adapter._detect_narrow()  # its table may have been made since the start
            if layout_of(adapter) == "unsupported":
                failed.update({u: f"store '{store}' cannot summarise readings" for u in uuids})
                continue
            if layout_of(adapter) == "mysql_wide" and hasattr(adapter, "get_columns"):
                await adapter.get_columns()  # the wide statements name columns; know them first
            rows, bad = await call(adapter, uuids)
            out.extend(rows)
            failed.update({u: f"store '{store}' could not be read" for u in bad})
        return out, failed

    @staticmethod
    def _bands(points: Sequence[Point]) -> Dict[str, Tuple[float, float]]:
        """The physical range of each point that has one, for the store's own statement."""
        return {p.uuid: p.band for p in points if p.band}

    @staticmethod
    def _window(start: datetime, end: datetime) -> Any:
        from orchestrator.services.aggregate_lane import Window

        return Window(start.strftime(STAMP), end.strftime(STAMP), "")

    async def stats(
        self,
        points: Sequence[Point],
        start: datetime,
        end: datetime,
        above: Optional[float] = None,
    ) -> Tuple[Dict[str, Stat], Dict[str, str]]:
        """Count, range, mean and sum of each point; ``above`` also counts readings over it."""
        from orchestrator.services.aggregate_lane import run_aggregates

        window, bands = self._window(start, end), self._bands(points)
        rows, failed = await self._run(
            points, lambda adapter, uuids: run_aggregates(adapter, uuids, window, above, bands)
        )
        return {
            a.uuid: Stat(
                a.n,
                a.minimum,
                a.maximum,
                a.total / a.n,
                a.total,
                a.first,
                a.last,
                a.exceed,
                a.excluded,
            )  # fmt: skip
            for a in rows
            if a.n and a.minimum is not None and a.maximum is not None
        }, failed

    async def newest(
        self, points: Sequence[Point], start: datetime, end: datetime
    ) -> Tuple[Dict[str, Newest], Dict[str, str]]:
        """Each point's newest reading inside the window."""
        from orchestrator.services.aggregate_lane import run_latest

        window = self._window(start, end)
        rows, failed = await self._run(
            points, lambda adapter, uuids: run_latest(adapter, uuids, window)
        )
        bands = self._bands(points)

        def _possible(uuid: str, value: float) -> bool:
            low, high = bands.get(uuid, (value, value))
            return low <= value <= high

        return {
            r.uuid: Newest(r.value, r.at, _possible(r.uuid, r.value))
            for r in rows
            if r.at is not None
        }, failed

    async def left_out(self, points: Sequence[Point], start: datetime, end: datetime) -> int:
        """How many readings of a window are physically impossible for what they measure."""
        from orchestrator.services.aggregate_lane import run_aggregates

        bands = self._bands(points)
        if not bands:
            return 0
        window = self._window(start, end)
        rows, _failed = await self._run(
            points, lambda adapter, uuids: run_aggregates(adapter, uuids, window, None, bands)
        )
        return sum(a.excluded for a in rows)

    async def buckets(
        self,
        points: Sequence[Point],
        start: datetime,
        end: datetime,
        seconds: int,
        extremes: bool = False,
    ) -> Tuple[Dict[str, List[Bucket]], Dict[str, str]]:
        """Each point's mean over consecutive slices of the window, and its ends when wanted."""
        from orchestrator.services.aggregate_lane import run_buckets

        window, bands = self._window(start, end), self._bands(points)
        rows, failed = await self._run(
            points,
            lambda adapter, uuids: run_buckets(
                adapter, uuids, window, seconds, bands, **({"extremes": True} if extremes else {})
            ),
        )
        out: Dict[str, List[Bucket]] = {}
        for b in rows:
            if b.n:
                out.setdefault(b.uuid, []).append(
                    Bucket(b.index, b.n, b.total / b.n, b.low, b.high)
                )
        for series in out.values():
            series.sort(key=lambda b: b.index)
        return out, failed

    async def reached_at(
        self, point: Point, value: float, start: datetime, end: datetime
    ) -> Optional[datetime]:
        """When a point first read ``value`` in the window, or None when the store cannot say."""
        from orchestrator.services.aggregate_lane import peak_time

        adapter = self._get(point.store) if point.store else None
        if adapter is None:
            return None
        try:
            return await peak_time(adapter, point.uuid, value, self._window(start, end))
        except Exception as exc:  # the time of a peak is an extra; the peak itself stands
            logger.debug(f"[agent.readings] peak time unavailable: {exc}")
            return None

    async def beside(
        self, point: Point, start: datetime, end: datetime
    ) -> Tuple[Optional[datetime], Optional[datetime]]:
        """When a point last read before an empty window, and when it first read after it.

        The first and last moment of the whole series were given instead, which says nothing
        of the gap, and were read by summarising all of it: 11 s for an outdoor sensor, once
        for every empty period of a comparison (BUG-1921).
        """
        from orchestrator.services.aggregate_lane import readings_beside

        adapter = self._get(point.store) if point.store else None
        if adapter is None:
            return None, None
        try:
            return await readings_beside(adapter, point.uuid, self._window(start, end))
        except Exception as exc:  # an extra: that the period is empty stands without it
            logger.debug(f"[agent.readings] readings beside a gap unavailable: {exc}")
            return None, None
