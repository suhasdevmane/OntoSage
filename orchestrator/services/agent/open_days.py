# -*- coding: utf-8 -*-
"""The busiest and the quietest of the days a building was open.

"And the quietest working day?" was answered with the first day of the Christmas closure, on which
nobody was in: a closed building is always at its quietest (30 December 2026). Told beside the
result which days were open, the model still took the lowest of all, so the closed days are left
out before the highest and the lowest are found. They are known by the opening hours and the
closures that the building itself records.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Sequence, Tuple

from . import closures, opening

#: Only a question on kinds of days needs them told apart.
_OF_DAYS_RE = re.compile(
    r"\b(?:working|week|business|open|normal|ordinary|term|teaching)[\s-]*days?\b|"
    r"\bdays?\b[^.?!]{0,30}\b(?:quiet\w*|bus(?:y|ier|iest)|empt\w+|few\w*|least|open|worked)\b|"
    r"\b(?:quiet\w*|bus(?:y|ier|iest)|empt\w+|fewest|least(?:\s+\w+)?)\b[^.?!]{0,20}\bdays?\b",
    re.IGNORECASE,
)
_WORKING_DAY_RE = re.compile(r"\b(?:working|week|business|teaching)[\s-]*days?\b", re.IGNORECASE)
#: A closure that takes in these hours of a day leaves no work to be done on it.
_WORK_BEGINS, _WORK_ENDS = " 10:00", " 15:00"
_NAMED = 12

#: The one day of a period with the most or the fewest people in, unless something else is counted.
_WHICH_DAY_RE = re.compile(
    r"\b(?:busiest|quietest|emptiest)\s+(?:(?:working|week|business|open|teaching)[\s-]*)?day\b"
    r"(?!\s+of\s+the\s+week)",
    re.IGNORECASE,
)
_COUNTS_SOMETHING_ELSE_RE = re.compile(
    r"\b(?:nois\w*|sound|loud\w*|book\w*|arriv\w*|visit\w*|entr\w+|doors?|lifts?|tickets?|orders?|"
    r"jobs?|calls?|electric\w*|energy|power|water|usual\w*|normal\w*|typical\w*)\b",
    re.IGNORECASE,
)

Rows = List[Dict[str, Any]]


def lookups(question: str, place: str, now: datetime) -> List[Tuple[str, Dict[str, Any]]]:
    """How many were in day by day, for "the quietest working day in December".

    The busiest day was read from the people and the quietest from the noise, so the two answers
    of one conversation were of two things.
    """
    from . import why_so

    said = question or ""
    if not _WHICH_DAY_RE.search(said) or _COUNTS_SOMETHING_ELSE_RE.search(said):
        return []
    when = why_so.period_of(said, now)
    if not when or when["start"][:10] == when["end"][:10]:
        return []
    asked = {"quantity": "people", "place": place or "the building", "every": "day"}
    return [("read_over_time", {**asked, **when})]


def _shut_on(day: str, week: Any, whole: Sequence[Dict[str, Any]]) -> bool:
    if week is not None and not week[datetime.fromisoformat(day).weekday()]:
        return True
    return any(c["from"] <= day + _WORK_BEGINS and c["to"] >= day + _WORK_ENDS for c in whole)


async def only(tools: Any, question: str, rows: Rows) -> Tuple[Rows, Dict[str, Any]]:
    """The days to be ranked, and what was left out; all of them for any other question."""
    days = [r for r in rows if re.fullmatch(r"\w{3} \d{4}-\d\d-\d\d", str(r.get("when") or ""))]
    if len(days) < 3 or len(days) != len(rows) or not _OF_DAYS_RE.search(question or ""):
        return rows, {}
    dates = [str(r["when"])[-10:] for r in days]
    hours = await opening.of_the_building(tools)
    found = await closures.between(tools, f"{min(dates)} 00:00", f"{max(dates)} 23:59")
    whole = [c for c in found if c["_whole"]]
    shut = {d for d in dates if _shut_on(d, hours.week, whole)}
    at_work = bool(_WORKING_DAY_RE.search(question))
    weekend = {d for d in dates if at_work and datetime.fromisoformat(d).weekday() > 4} - shut
    kept = [r for r, d in zip(days, dates) if d not in shut | weekend]
    if not kept or len(kept) == len(rows):
        return rows, {}
    left: Dict[str, Any] = {}
    for name, some in (("closed_on", shut), ("weekends", weekend)):
        if some:
            named = sorted(some)
            more = [f"and {len(named) - _NAMED} more"] if len(named) > _NAMED else []
            left[name] = named[:_NAMED] + more
    left["highest_and_lowest_are_of"] = (
        f"the {len(kept)} days that it was open"
        + (" from Monday to Friday" if at_work else "")
        + ". Say so, and when others were as high or as low, name no single day as the one"
    )
    return kept, left
