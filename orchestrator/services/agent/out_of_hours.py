# -*- coding: utf-8 -*-
"""What a meter counted while the building was closed: at night, on closed days, in closures.

"How much electricity do we waste at night and on Sundays?" was answered with all that was used in
seven days as the use of its nights, a Friday as a Sunday, and the difference from a wrong usual
figure as "the waste" (BUG-2339). The meter, the opening hours and the closures say it: every
hour of the period is one the building was open in or not.

What is used while a building is closed is not all waste, and nothing here says that it is.
Building-agnostic: the hours and the closures are the building's own records.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List

from . import closures, metered, opening

#: "At night", "on Sundays", "out of hours", "when nobody is here".
_WHEN_CLOSED = (
    r"at\s+night|over\s?night|(?:the|our)\s+nights?|(?:out\s+of|after|outside(?:\s+of)?)\s+"
    r"(?:(?:the|our|normal|working|opening|office|business)\s+)*hours|"
    r"(?:when|while)\s+(?:(?:we|it|the\s+building)(?:'re|'s|\s+are|\s+is)\s+)?(?:closed|shut|empty)|"
    r"(?:when|while)\s+(?:nobody|no\s?-?\s?one)|(?:at|on|over)\s+(?:the\s+)?weekends?|"
    r"on\s+(?:a\s+)?(?:sun|satur)days?"
)
ASKED_RE = re.compile(
    rf"^(?=.*\b(?:how\s+much|what|wast\w+|sav\w+)\b)(?=.*\b(?:{_WHEN_CLOSED})\b)"
    r"(?=.*\b(?:electricity|energy|power|gas|water)\b)",
    re.IGNORECASE | re.DOTALL,
)
_NOTE = (
    "used_while_closed is what the meter counted in the hours the building was closed. Give it with "
    "its share and its parts. It is not all waste: servers, cold stores and safety equipment have "
    "to run. No record here says how much of it could be saved, so do not call it wasted"
)


def _begins(tools: Any, start: datetime, index: int) -> datetime:
    """The local time at which an hour of a period begins."""
    return datetime.strptime(
        tools._local_stamp(start + timedelta(hours=index), "%Y-%m-%d %H:%M"), "%Y-%m-%d %H:%M"
    )


def _part(week: opening.Week, shut: List[Dict[str, Any]], hour: datetime) -> str:
    """ "" for an hour the building is open in, or the kind of hour it is closed in."""
    at = f"{hour + timedelta(minutes=30):%Y-%m-%d %H:%M}"
    if any(c["from"] <= at < c["to"] for c in shut):
        return "closures"
    spans = week[hour.weekday()]
    if not spans:
        return f"{opening.DAYS[hour.weekday()]}s"
    minute = hour.hour * 60 + hour.minute + 30
    return "" if any(a <= minute < b for a, b in spans) else "before and after opening hours"


async def split(tools: Any, place: str, quantity: str, start: str, end: str) -> Dict[str, Any]:
    """The amounts of a period while open and while closed, or {} when they cannot be told apart."""
    week = (await opening.of_the_building(tools)).week
    window = tools._window(start, end)
    if not week or isinstance(window, dict):
        return {}
    read = await tools.read_over_time(place, quantity, start, end, "hour")
    kind = metered.kind_of(read.get("unit"))
    held = read.get("_every_slice") or {}
    if not kind or not held:
        return {}
    one = (
        (1.0, read["unit"]) if kind in metered.AMOUNTS else metered.one_reading(read["unit"], 3600)
    )
    if not one or (kind in metered.AMOUNTS and "total" not in (read.get("highest") or {})):
        return {}  # a running total's average is no amount
    shut = [c for c in await closures.between(tools, start, end) if c["_whole"]]
    amounts: Dict[str, float] = defaultdict(float)
    hours: Dict[str, int] = defaultdict(int)
    for index, value in held.items():
        part = _part(week, shut, _begins(tools, window[0], index))
        amounts[part] += value * one[0]
        hours[part] += 1
    total, open_for = sum(amounts.values()), amounts.pop("", 0.0)
    closed = total - open_for
    if not total or not amounts:
        return {}

    def said(amount: float, of_hours: int) -> Dict[str, Any]:
        return {
            "amount": round(amount),
            "unit": one[1],
            "share": f"{100 * amount / total:.0f}% of all that was used",
            "hours": of_hours,
        }

    open_hours = hours.pop("", 0)
    return {
        "used_while_closed": {
            **said(closed, sum(hours.values())),
            "of_which": {k: f"{round(v)} {one[1]} in {hours[k]} hours" for k, v in amounts.items()},
        },
        "used_while_open": said(open_for, open_hours),
        "opening_hours_used": opening.in_words(week),
        "about_used_while_closed": _NOTE,
    }
