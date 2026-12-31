# -*- coding: utf-8 -*-
"""Three questions whose lookup is known from their shape: when people come, how clean the air
is, and what the safety systems report.

Each was answered from the wrong lookup, or from one of several (30 December 2026). "What is the
average time people arrive?" was told that no time is logged, from a log with a time in every
line. "Are pollutant levels within safe limits?" was judged by CO2 alone while the fine dust was
over its limit in every room. "Are there any alerts related to the safety system?" was told that
none is open, of one month of a register whose open alarms were older. Nothing here names a
building or a place in it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Tuple

from . import catalogue, in_full, one_sentence

Lookup = Tuple[str, Dict[str, Any]]

_WHO = (
    r"(?:people|persons|visitors?|students?|staff|employees|occupants|workers|colleagues|"
    r"everyone|everybody)"
)
_COME = r"(?:arriv(?:e|es|ing|als?)|com(?:e|es|ing)\s+in(?:to)?|turn(?:s|ing)?\s+up|get(?:s|ting)?\s+(?:in|here))"
_ARRIVE_WHEN_RE = one_sentence.compiled(
    rf"\b(?:times?|hours?|when)\b[^.?!]{{0,35}}\b{_WHO}\b[^.?!]{{0,25}}\b{_COME}\b"
    # "By what time have half of the people arrived?"
    rf"|\btime\b[^.?!]{{0,35}}\b(?:{_WHO}|them)\b[^.?!]{{0,15}}\b(?:have|had|has)\s+(?:\w+\s+)?"
    r"(?:arrived|come|got\s+(?:in|here))\b"
    rf"|\btime\b[^.?!]{{0,15}}\b(?:have|had|has)\b[^.?!]{{0,15}}\b{_WHO}\b[^.?!]{{0,15}}\b"
    r"(?:arrived|come|got\s+(?:in|here))\b"
    rf"|\b{_WHO}\b[^.?!]{{0,15}}\barrival\s+times?\b"
    # "Is the arrival pattern different on Mondays?"
    r"|\barrivals?\s+(?:patterns?|times?|hours?|profiles?)\b[^.?!]{0,30}\b(?:differ\w*|same|on\s+\w+days?|"
    r"weekdays?|weekends?|typical\w*|usual\w*)\b"
    r"|\b(?:average|typical|usual|mean|normal|peak|busiest)\s+(?:time\s+of\s+)?arrivals?\s*(?:times?|hours?)?\b",
    re.IGNORECASE,
)
#: "How many people came?", after the busiest day, was answered with how many were in at its
#: busiest hour. Who came is in the log of arrivals.
_CAME_RE = one_sentence.compiled(
    rf"\bhow\s+many\s+{_WHO}\b[^.?!]{{0,20}}\b(?:came|arrived|turned\s+up|visited|walked\s+in|"
    r"entered|come\s+(?:in|here)|visit)\b",
    re.IGNORECASE,
)
_A_DATE_RE = re.compile(r"\b\d{4}-\d\d-\d\d\b")
#: One person, one day or a rule is another question.
_NOT_THE_USUAL_RE = re.compile(
    r"\b(?:i|my|me|should|must|if|after|before|how\s+many|how\s+long|take\w*|yesterday|today|"
    r"tomorrow|last|alert\w*|notif\w+|deliver\w+)\b",
    re.IGNORECASE,
)

_POLLUTED_RE = one_sentence.compiled(
    r"\b(?:pollut(?:ants?|ion|ed)|contaminants?|(?:harmful|toxic|dangerous|poisonous|noxious)\s+"
    r"(?:gas(?:es)?|fumes?|particles?|substances?))\b",
    re.IGNORECASE,
)
_HOW_IT_IS_RE = re.compile(
    r"\b(?:levels?|limits?|safe|problem|high|low|detect\w*|present|any|now|current\w*|how\s+much|"
    r"bad|acceptable|is\s+the)\b",
    re.IGNORECASE,
)
_NOT_THE_AIR_NOW_RE = re.compile(
    r"\b(?:noise|sound|light|water|outside|outdoors?|street|traffic|trend\w*|track\w*|histor\w+|"
    r"weeks?|months?|years?|yesterday|last|why|if|caus\w+|sources?|reduc\w+|remov\w+|filter\w*|"
    r"prevent\w*|control\w*|sensors?|measur\w+|monitor\w*|alert\w*|notif\w+|alarms?|compar\w+|"
    r"forecast\w*|predict\w*|contribut\w*|energy|carbon\s+footprint|legionella|waste|land|soil|"
    r"what\s+happens|how\s+do|how\s+does|how\s+can|can\s+(?:you|we|i))\b",
    re.IGNORECASE,
)

_TOLD = r"(?:alerts?|alarms?|warnings?|notifications?)"
_KEEPS_SAFE = r"(?:safety|fire|security|emergency|evacuation)"
_SAFETY_ALERTS_RE = one_sentence.compiled(
    r"\b(?:any|active|current\w*|open|outstanding|unresolved|recent)\b[^.?!]{0,40}"
    rf"(?:\b{_TOLD}\b[^.?!]{{0,45}}\b{_KEEPS_SAFE}\b|\b{_KEEPS_SAFE}\b[^.?!]{{0,25}}\b{_TOLD}\b)",
    re.IGNORECASE,
)
_NOT_WHAT_IS_OPEN_RE = re.compile(
    r"\b(?:tests?|testing|drills?|if|when|how|why|sounds?|hear|heard|ring\w*|panels?|yesterday|"
    r"last|week|month|year|get|receive|send|sent|set|create|would|should|could|who|where|signs?)\b",
    re.IGNORECASE,
)
_ABOUT_SAFETY = "fire, smoke, safety, security, emergency"
#: "How long has the oldest one been open?", after the open alarms, was told that there are none.
_HOW_LONG_OPEN_RE = one_sentence.compiled(
    rf"\bhow\s+(?:long|old)\b[^.?!]{{0,60}}\b{_TOLD}\b[^.?!]{{0,30}}\b(?:open|active|outstanding|"
    r"unresolved|uncleared|standing|there|going\s+on)\b"
    rf"|\b(?:oldest|longest[\s-](?:open|standing|running))\b[^.?!]{{0,40}}\b{_TOLD}\b",
    re.IGNORECASE,
)
_NOT_NOW_RE = re.compile(
    r"\b(?:yesterday|last|week|month|year|average|usually|normally|typically|should|would|if|"
    r"tests?|before)\b",
    re.IGNORECASE,
)
_WEEKS_LOOKED_BACK = 4


def _floor(question: str) -> str:
    number = catalogue.floor_number(question)
    return f"floor {number}" if number is not None else ""


def _on_one_day(text: str, now: datetime) -> str:
    """The one day a question names, or "" when it names none or several."""
    dates = {f"{d:%Y-%m-%d}" for d in in_full._days_in(text, now.date())}
    dates |= (
        {f"{now - timedelta(days=1):%Y-%m-%d}"}
        if re.search(r"\byesterday\b", text, re.I)
        else set()
    )
    dates |= {f"{now:%Y-%m-%d}"} if re.search(r"\btoday\b", text, re.I) else set()
    return dates.pop() if len(dates) == 1 else ""


def beside_presence(question: str, given: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    """What to say of how many were in, when the question is how many came."""
    of = f"{given.get('quantity') or ''} {result.get('quantity') or ''}".lower()
    if not re.search(r"occupan|people|present", of) or not _CAME_RE.search(question or ""):
        return {}
    return {
        "not_who_came": "this is how many were inside at one time. The question is how many came: "
        "read query_events with kind 'arrivals' for the same day or period, and give that number"
    }


def lookups(question: str, now: datetime) -> List[Lookup]:
    """What is read first for the three, or nothing for any other question."""
    text = question or ""
    if _CAME_RE.search(text) and not re.search(r"\d\.\d", _A_DATE_RE.sub(" ", text)):
        day = _on_one_day(text, now)
        if day:
            span = {"start": f"{day} 00:00", "end": f"{day} 23:59"}
            return [("query_events", {"kind": "arrivals", **span})]
    if _ARRIVE_WHEN_RE.search(text) and not _NOT_THE_USUAL_RE.search(text):
        begun = now - timedelta(weeks=_WEEKS_LOOKED_BACK)
        span = {"start": f"{begun:%Y-%m-%d}", "end": f"{now:%Y-%m-%d}"}
        return [("query_events", {"kind": "arrivals", **span})]
    if re.search(r"\d\.\d", text):
        return []  # one room is read as itself
    if _POLLUTED_RE.search(text) and _HOW_IT_IS_RE.search(text):
        if not _NOT_THE_AIR_NOW_RE.search(text):
            return [
                ("read_now", {"place": _floor(text) or "the building", "quantity": "air quality"})
            ]
    if _HOW_LONG_OPEN_RE.search(text) and not _NOT_NOW_RE.search(text):
        of_safety = re.search(rf"\b{_KEEPS_SAFE}\b", text, re.IGNORECASE)
        return [("what_is_wrong_now", {"about": _ABOUT_SAFETY} if of_safety else {})]
    if _SAFETY_ALERTS_RE.search(text) and not _NOT_WHAT_IS_OPEN_RE.search(text):
        about = f"{_ABOUT_SAFETY}, {_floor(text)}" if _floor(text) else _ABOUT_SAFETY
        return [("what_is_wrong_now", {"about": about})]
    return []
