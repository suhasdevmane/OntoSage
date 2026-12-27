# -*- coding: utf-8 -*-
"""When a room is free within a period of days.

"Could we fit a class of 40 anywhere in the week after New Year?" was looked up as a room that is
free from the Saturday to the next one without a break, and answered no: each of the two rooms
that are big enough was booked on one of those days. Within an hour or a day a room is free or it
is not; within a week the question is when.

The times are read within the hours people work, and that is said with them. What a building is
closed for is taken as booked.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from typing import Any, Dict, Iterable, List, Sequence, Tuple

Span = Tuple[datetime, datetime]

#: The hours within which a free time is of use to somebody.
DAY_FROM, DAY_TO = time(8, 0), time(18, 0)
#: The shortest time worth naming.
LEAST = timedelta(minutes=60)
#: From here on "free in this period" asks when, and not whether it is free throughout.
LONGER_THAN = timedelta(hours=24)
#: Days shown of a room.
SHOWN = 5

_THROUGHOUT_RE = re.compile(
    r"\b(?:all|whole|entire|full)\s+(?:of\s+)?(?:the\s+|that\s+|this\s+|next\s+)?(?:week|weekend|"
    r"month|time|period|days?)\b|\bthroughout\b|\b(?:every|each)\s+day\b|\bnon-?stop\b|"
    r"\bwithout\s+a\s+break\b|\bcontinuous\w*\b",
    re.IGNORECASE,
)


def asks_when(question: str, start: datetime, end: datetime) -> bool:
    """Whether a free room is wanted at some time in a period, and not for all of it."""
    return end - start > LONGER_THAN and not _THROUGHOUT_RE.search(question or "")


def gaps(busy: Iterable[Span], start: datetime, end: datetime) -> List[Span]:
    """The free times of LEAST or longer in the working hours of each day of a period."""
    taken = sorted(busy)
    out: List[Span] = []
    day = start.date()
    while day <= end.date():
        at = max(start, datetime.combine(day, DAY_FROM))
        until = min(end, datetime.combine(day, DAY_TO))
        for a, b in taken:
            if b <= at or a >= until:
                continue
            if a - at >= LEAST:
                out.append((at, a))
            at = max(at, b)
        if until - at >= LEAST:
            out.append((at, until))
        day += timedelta(days=1)
    return out


def in_words(free: Sequence[Span]) -> Dict[str, Any]:
    """A room's free times by day, as the lookup returns them."""
    by_day: Dict[str, List[str]] = {}
    for a, b in free:
        by_day.setdefault(f"{a:%A %Y-%m-%d}", []).append(f"{a:%H:%M} to {b:%H:%M}")
    days = list(by_day.items())
    shown: Dict[str, Any] = {day: ", ".join(times) for day, times in days[:SHOWN]}
    if len(days) > SHOWN:
        shown["and_more_days"] = len(days) - SHOWN
    return shown or {"none": "no hour free in the working day of any of these days"}
