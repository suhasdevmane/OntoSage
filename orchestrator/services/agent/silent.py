# -*- coding: utf-8 -*-
"""Which sensors have stopped sending, asked of the stores themselves (BUG-2277).

"Which sensors have stopped reporting?" was answered from the log of the fault detector. That log
holds gaps between two readings, so every gap in it has ended: a sensor that is silent now is
never there, and on a building where nobody had scanned yet the answer was "none". When a sensor
last sent something is one question to its store, and it is asked here each time.

A sensor has stopped when it is late by its OWN pace: three times the usual step between its
readings, and half an hour at least. A meter that is read every hour is not dead after twenty
minutes, and a building that logs once a day needs no setting for it. The pace is taken from a few
sensors of the same store that measure the same.

A whole store that stopped at one time is said as that. Nine hundred dead instruments and one
stopped import look the same line by line, and only the second is somebody's next phone call.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from shared.utils import get_logger

logger = get_logger(__name__)

_LATE_AFTER_STEPS = 3
_LATE_AT_LEAST = timedelta(minutes=30)
_LATELY = timedelta(hours=24)
#: How far back a sensor with nothing in the last day is looked for.
LONG_DAYS = 30
_SAMPLED = 3
_STILL_FLAT = timedelta(hours=3)
#: A setpoint, a command or a mode is written when somebody changes it. It keeps no pace, and one
#: value for hours is what it is for.
_SET_NOT_SENSED_RE = re.compile(r"(?:Setpoint|Command|Status|Parameter|Limit|Schedule)$")
#: A store is said to have stopped as one when this many of its sensors, or more, all did.
_A_STORE = 3
_TOGETHER = timedelta(hours=2)
_TIME_LIMIT_S = 20.0


@dataclass
class Silence:
    """What the stores say about when every sensor of the building last sent a reading."""

    checked: bool = False
    why_not: str = ""
    asked: int = 0
    sending: int = 0
    #: (the point, its last reading), the longest silent first
    stopped: List[Tuple[Any, datetime]] = field(default_factory=list)
    #: No reading in the last LONG_DAYS days; whether there ever was one is not looked for.
    long_silent: List[Any] = field(default_factory=list)
    #: Sensors whose store could not be asked.
    unread: List[Any] = field(default_factory=list)
    #: The newest reading of the building, of any sensor.
    newest: Optional[datetime] = None
    #: store -> its newest reading, when every one of its sensors stopped at about one time
    stores_that_stopped: Dict[str, datetime] = field(default_factory=dict)


def senses(point: Any) -> bool:
    """Whether readings are expected of a point, and not only a value that somebody sets."""
    return not any(_SET_NOT_SENSED_RE.search(c) for c in getattr(point, "classes", ()))


def _of_a_kind(held: Any, points: Sequence[Any]) -> Dict[Tuple[str, str], List[Any]]:
    """The points by store and by what they measure: such sensors keep one pace."""
    groups: Dict[Tuple[str, str], List[Any]] = defaultdict(list)
    for p in points:
        groups[(p.store, " ".join(sorted(held.quantities_of(p))[:1]))].append(p)
    return groups


async def _pace(reader: Any, points: Sequence[Any], now: datetime) -> Optional[timedelta]:
    """The usual step between two readings of these sensors, or None when they have too few."""
    for back in (_LATELY, timedelta(days=LONG_DAYS)):
        found, _failed = await reader.stats(list(points)[:_SAMPLED], now - back, now)
        steps = [
            (s.last - s.first).total_seconds() / (s.n - 1)
            for s in found.values()
            if s.n > 2 and s.first and s.last and s.last > s.first
        ]
        if steps:
            return timedelta(seconds=median(steps))
    return None


async def _look(reader: Any, held: Any, now: datetime, only: Optional[Set[str]]) -> Silence:
    points = [p for u, p in held.by_uuid.items() if senses(p) and (only is None or u in only)]
    last, failed = await reader.newest(points, now - _LATELY, now)
    rest = [p for p in points if p.uuid not in last and p.uuid not in failed]
    if rest:
        older, bad = await reader.newest(rest, now - timedelta(days=LONG_DAYS), now)
        last, failed = {**older, **last}, {**failed, **bad}
    out = Silence(checked=len(failed) < len(points) or not points, asked=len(points))
    out.unread = [p for p in points if p.uuid in failed]
    out.why_not = "" if out.checked else next(iter(failed.values()), "")
    out.long_silent = [p for p in points if p.uuid not in last and p.uuid not in failed]
    out.newest = max((x.at for x in last.values()), default=None)
    late = [p for p in points if p.uuid in last and now - last[p.uuid].at > _LATE_AT_LEAST]
    for of_a_kind in _of_a_kind(held, late).values():
        step = await _pace(reader, of_a_kind, now)
        for p in of_a_kind:
            # With one or two readings in a month there is no pace to be late by.
            if step is not None and now - last[p.uuid].at > _LATE_AFTER_STEPS * step:
                out.stopped.append((p, last[p.uuid].at))
    out.stopped.sort(key=lambda x: (x[1], x[0].uuid))
    out.sending = len(points) - len(out.unread) - len(out.long_silent) - len(out.stopped)

    ended: Dict[str, List[datetime]] = defaultdict(list)
    for p, at in out.stopped:
        ended[p.store].append(at)
    in_store = Counter(p.store for p in points if p.uuid in last)
    for store, times in ended.items():
        if len(times) == in_store[store] >= _A_STORE and max(times) - min(times) <= _TOGETHER:
            out.stores_that_stopped[store] = max(times)
    return out


async def look(
    tools: Any, limit_s: float = _TIME_LIMIT_S, only: Optional[Set[str]] = None
) -> Silence:
    """When each sensor last sent a reading. ``checked`` is False when the stores did not say.

    ``only``: the uuids asked about, when not all.
    """
    reader = getattr(tools, "_reader", None)
    if reader is None:
        return Silence(why_not="no store of readings is connected")
    try:
        held = await tools._map()
        return await asyncio.wait_for(_look(reader, held, tools._now(), only), limit_s)
    except asyncio.TimeoutError:
        return Silence(why_not=f"the stores did not answer within {limit_s:.0f} seconds")
    except Exception as exc:
        logger.warning(f"[silent] the stores were not read: {exc}")
        return Silence(why_not="the stores could not be read")


async def moving_again(tools: Any, uuids: Sequence[str], limit_s: float = 8.0) -> Set[str]:
    """Those of the sensors logged as stuck whose latest readings differ from one another.

    The log is of the last scan, and a scan needs six hours of one value to call a sensor stuck.
    A sensor whose newest readings vary has got over it, whatever the log says.
    """
    reader = getattr(tools, "_reader", None)
    if reader is None or not uuids:
        return set()
    try:
        held, now = await tools._map(), tools._now()
        points = [held.by_uuid[u] for u in uuids if u in held.by_uuid]
        found, _failed = await asyncio.wait_for(
            reader.stats(points, now - _STILL_FLAT, now), limit_s
        )
    except Exception as exc:  # as the log has it, then
        logger.warning(f"[silent] the stuck sensors were not read again: {exc!r}")
        return set()
    return {u for u, s in found.items() if s.n > 1 and s.high > s.low}
