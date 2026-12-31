# -*- coding: utf-8 -*-
"""At which hours something is highest or lowest, and what runs when nobody is there.

"What is our base load?", "are there peak hours for electricity?", "at what time of day are you
busiest?" The usual figure of each hour answers all three, and no question of the shape was taken
to it: the newest reading was given, or that nothing is recorded (28 December 2026). The base load
is what is used in the quietest hour. Nothing here names a building or a place in it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Tuple

from . import one_sentence, spikes, why_so

Lookup = Tuple[str, Dict[str, Any]]

_BASE_LOAD_RE = re.compile(
    r"\b(?:base|stand-?by|idle|back-?ground|minimum)[\s-]*(?:load|power|consumption|demand|use|usage)s?\b",
    re.IGNORECASE,
)
#: How much it is, and not of one machine or what to do about it.
_OF_ONE_THING_RE = re.compile(
    r"\b(?:lifts?|elevators?|devices?|appliances?|plugs?|sockets?|outlets?|server|servers|rack|"
    r"printers?|computers?|screens?|item|machines?|vending|saved|spike|alerts?|notif\w+|disabled?|cutting|cut|"
    r"reduc\w+|optimi[sz]\w+|why|should|would|trigger\w*|issues?|identify|across\s+all)\b",
    re.IGNORECASE,
)
_WHICH_HOUR_RE = one_sentence.compiled(
    r"\b(?:peak|busiest|quietest|off-?peak)\s+(?:usage\s+|demand\s+|energy\s+)?(?:hours?|times?|periods?)\b|"
    r"\b(?:what|which)\s+(?:times?|hours?|parts?)\s+(?:of\s+(?:the\s+)?day|(?:is|are|does|do)\b)|"
    r"\b(?:higher|lower|highest|lowest|busier|busiest|most|more|peaks?)\b[^.?!]{0,40}"
    r"\b(?:certain|particular|specific|some)\s+(?:times?|hours?|parts\s+of\s+the\s+day)\b|"
    r"\bwhen\s+(?:is|are|does|do)\s+(?:it|you|the\s+building|the\s+place|(?:energy|electricity|power|"
    r"water)(?:\s+(?:use|usage|demand|consumption))?)\s+(?:usually\s+|normally\s+|typically\s+)?(?:the\s+|"
    r"at\s+(?:its|your)\s+)?(?:(?:least|most)\s+(?:busy|crowded|active|used)|busiest|quietest|busy|"
    r"quiet|crowded|highest|lowest|peak)\b",
    re.IGNORECASE,
)
_ASKS_ELSE_RE = re.compile(
    r"\b(?:if|why|how|incentiv\w*|cheaper|tariffs?|price\w*|shift\w*|reduc\w+|avoid\w*|prevent\w*|should|"
    r"would|could|sav\w+|lifts?|elevators?|gym|caf[eé]|canteen|parking|delay\w*|open|opening|clos\w+|"
    r"efficien\w+|tenants?|residents?|clean\w*|meeting\w*|bookings?|part\s+of\s+(?:the\s+)?building|"
    r"part\s+of\s+you)\b",
    re.IGNORECASE,
)
_OF = (
    ("water", r"water"),
    ("gas", r"gas"),
    ("noise", r"nois\w+|loud\w*"),
    ("CO2", r"co2|co\u2082|stuff\w+"),
    ("temperature", r"temperature|warm\w*|hot\w*|cold\w*"),
    ("electricity", r"energy|electric\w*|power|consumption|demand|usage|kwh"),
    (
        "people",
        r"bus(?:y|ier|iest)|quiet\w*|crowd\w*|people|occup\w+|active|activity|footfall|rush",
    ),
)

#: "How do you manage standby load?" asks what is done about it as well.
_DONE_ABOUT_IT_RE = re.compile(
    r"\bhow\b[^.?!]{0,40}\b(?:manag\w*|handl\w*|control\w*|deal|limit\w*|minimi[sz]\w*|keep|kept)\b",
    re.IGNORECASE,
)

#: One day, or the night of one: read hour by hour. A longer time is not one course of hours.
_ONE_DAY = timedelta(hours=30)

_CONTEXT = (
    "This asks at which hours of the day it is highest or lowest. 'usual_by_hour' gives the usual "
    "figure of each hour, and 'slices' those of one day: name the highest and the lowest hour with "
    "their figures, and say over which days that is."
)
_BASE_CONTEXT = (
    "The base load is what is used when next to nothing is going on: the figure of 'lowest_hour' in "
    "'usual_by_hour'. A kWh in one hour is the same number of kW. Give it, the hour, and the highest "
    "hour beside it. What makes it up is not recorded."
)


_WHAT_IS_SWITCHED = "What is switched off or turned down when nobody is there?"
_DONE_CONTEXT = (
    " It asks what is done about it too: say which functions the building has that switch or turn "
    "something down when nobody is there, and which it has not."
)


def asks_the_base_load(question: str) -> bool:
    """Whether the load that never goes away is asked for, of the building or a floor."""
    asked = question or ""
    return bool(_BASE_LOAD_RE.search(asked)) and not _OF_ONE_THING_RE.search(asked)


def lookups(question: str, place: str, now: datetime) -> List[Lookup]:
    """What is usual at each hour, or what each hour of the day named was; or nothing."""
    asked = question or ""
    of = ""
    if asks_the_base_load(asked):
        of = "electricity"
    elif _WHICH_HOUR_RE.search(asked) and not _ASKS_ELSE_RE.search(asked):
        named = [q for q, words in _OF if re.search(rf"\b(?:{words})\b", asked, re.IGNORECASE)]
        of = named[0] if named else ""
    if not of or (place == "the building" and spikes.THIS_ONE_RE.search(asked)):
        return []
    when = {} if asks_the_base_load(asked) else why_so.period_of(asked, now)
    if when:
        begins, ends = (datetime.fromisoformat(when[k]) for k in ("start", "end"))
        if ends - begins > _ONE_DAY:
            return []
        return [("read_over_time", {"place": place, "quantity": of, **when, "every": "hour"})]
    usual = ("what_is_usual", {"place": place, "quantity": of, "days": "every day"})
    if asks_the_base_load(asked) and _DONE_ABOUT_IT_RE.search(asked):
        return [usual, ("search_everything", {"text": f"{asked} {_WHAT_IS_SWITCHED}"})]
    return [usual]


def context(question: str, now: datetime) -> str:
    """How such a question is answered, or ""."""
    if not lookups(question, "the building", now):
        return ""
    if not asks_the_base_load(question):
        return _CONTEXT
    return _BASE_CONTEXT + (_DONE_CONTEXT if _DONE_ABOUT_IT_RE.search(question or "") else "")
