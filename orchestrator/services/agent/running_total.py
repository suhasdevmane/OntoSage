"""Whether a meter's readings are a running total, and what it counted in a period.

The arithmetic is ``metered``'s; this module asks the store what it needs. It is used by the tool
loop and by the aggregate lane, so both give one total for one meter: the lane added a counter's
own readings together, which is thousands of times what was used.

Building-agnostic: nothing here names a building, a meter or a store.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from . import metered

#: uuid -> whether a meter's series is a running total, learned from its readings once.
_KNOWN: Dict[str, bool] = {}
#: How far back a meter is looked at that is read once a day, a week or a month.
_LONG_BACK = timedelta(days=800)


def forget() -> None:
    """Learn the kind of every meter again."""
    _KNOWN.clear()


async def is_one(reader: Any, point: Any, until: datetime) -> Optional[bool]:
    """Whether a series is a running total; None when its readings cannot say."""
    if point.uuid in _KNOWN:
        return _KNOWN[point.uuid]
    seen = []
    # A meter that somebody reads once a month has three hourly slices at most, and its readings
    # were added up: the counter's own figure, many times over. So it is looked at by the day too.
    for back, each_s, enough in (
        (timedelta(days=3), 3600, metered.SLICES_TO_JUDGE),
        (_LONG_BACK, 86400, metered.DAYS_TO_JUDGE),
    ):
        found, failed = await reader.buckets([point], until - back, until, each_s)
        if failed:
            return None
        means = [b.mean for b in found.get(point.uuid, [])]
        if len(means) >= enough:
            _KNOWN[point.uuid] = metered.climbs(means, enough)
            return _KNOWN[point.uuid]
        seen.append(means)
    if not any(seen):
        return False
    # Too few to say, and not remembered. What only went up may be a counter, and so may a
    # single reading; what stood still is the same amount each time.
    may_be = len(seen[0]) == 1 == len(seen[1]) or any(metered.climbs(m, 2) for m in seen)
    return None if may_be and not any(metered.goes_down(m) for m in seen) else False


async def edges(
    reader: Any, point: Any, stat: Any, start: datetime, last: datetime, end: datetime
) -> Optional[metered.Beyond]:
    """What a counter rose between a period's edges and its first and last reading.

    ``last`` is the last second that was read, and ``end`` the moment the period is over.
    """
    if stat.first is None or stat.last is None:
        return None

    async def _read(at: Optional[datetime]) -> metered.Beside:
        if at is None:
            return None
        there, _failed = await reader.stats([point], at, at + timedelta(seconds=1))
        return (at, there[point.uuid].mean) if point.uuid in there else None

    times = await reader.beside(point, start, last)
    earlier, later = await asyncio.gather(*(_read(t) for t in times))
    return metered.beyond(stat, earlier, later, start, end)
