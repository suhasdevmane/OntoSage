# -*- coding: utf-8 -*-
"""How far ahead a question on work to come looks: "before February", "by the end of March".

"Which risk assessments need doing before February?" was answered from a search, with one of two
that were overdue left out (BUG-2406). What is due is a comparison of dates (``due``), and the
day it is compared with is worked out here from the words.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import Optional

_MONTHS = [m.lower() for m in calendar.month_name[1:]]
_A_MONTH = rf"(?P<month>{'|'.join(_MONTHS)}|{'|'.join(m[:3] for m in _MONTHS if m != 'may')})"
#: "before February", "by the end of March 2027", "until 14 January", "in January".
_BY_A_MONTH_RE = re.compile(
    r"\b(?P<way>before|by|until|till|in|during|this\s+side\s+of)\s+(?P<end>(?:the\s+)?end\s+of\s+)?"
    rf"(?:(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?)?{_A_MONTH}\b(?:\s+(?P<year>20\d\d))?",
    re.IGNORECASE,
)
_NUMBERS = {
    w: n
    for n, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve".split()
    )
}
#: "In the week after New Year" is a week of its own, and not the seven days from today.
_IN_SO_MANY_RE = re.compile(
    rf"\b(?:next|coming|within|in|over)\s+(?:the\s+)?(?:next\s+|coming\s+)?(?P<n>\d{{1,3}}|{'|'.join(_NUMBERS)}|"
    r"an?|couple\s+of|few)?\s*(?P<unit>day|week|fortnight|month|quarter|year)s?\b"
    r"(?!\s+(?:after|before|of|beginning|starting|commencing|following)\b)",
    re.IGNORECASE,
)
_THIS_RE = re.compile(
    r"\b(?:this|the\s+end\s+of\s+(?:the|this)|before\s+(?:the\s+)?(?:new|next))\s+(?P<unit>week|month|"
    r"quarter|year)\b",
    re.IGNORECASE,
)
_DAYS = {"day": 1, "week": 7, "fortnight": 14, "month": 31, "quarter": 92, "year": 366}


def _last_of(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _by_a_month(found: "re.Match[str]", today: date) -> Optional[date]:
    """The last day a question means that names a month, the next one of that name."""
    said = found.group("month").lower()
    month = next(n for n, name in enumerate(_MONTHS, 1) if name.startswith(said))
    year = int(found.group("year") or today.year + int(month < today.month))
    whole = found.group("end") or found.group("way").lower() in ("in", "during")
    if found.group("day"):
        try:
            return date(year, month, int(found.group("day")))
        except ValueError:
            return None
    first = date(year, month, 1)
    if whole:
        return _last_of(first)
    # "Before December", asked in December, is the next one; "by December" ends as it begins.
    if first <= today and not found.group("year"):
        first = first.replace(year=year + 1)
    return first - timedelta(days=1)


def asked(question: str, today: date) -> Optional[int]:
    """How many days ahead of today a question looks, or None when it says no time to come."""
    text = question or ""
    by = _BY_A_MONTH_RE.search(text)
    if by:
        last = _by_a_month(by, today)
        return max(0, (last - today).days) if last else None
    many = _IN_SO_MANY_RE.search(text)
    if many:
        unit = many.group("unit").lower()
        if unit == "month" and not many.group("n") and "next" in many.group(0).lower():
            return (_last_of(_last_of(today) + timedelta(days=1)) - today).days
        said = (many.group("n") or "one").lower()
        count = int(said) if said.isdigit() else _NUMBERS.get(said, 0)
        if not count:
            count = 1 if said in ("a", "an") else 2 if said.startswith("couple") else 3
        return count * _DAYS[unit]
    this = _THIS_RE.search(text)
    if not this:
        return None
    unit = this.group("unit").lower()
    if unit == "week":
        return 7  # said on a Sunday it is the days to come
    if unit == "month":
        return (_last_of(today) - today).days
    if unit == "quarter":
        month = 3 * ((today.month - 1) // 3) + 3
        return (_last_of(date(today.year, month, 1)) - today).days
    return (date(today.year, 12, 31) - today).days
