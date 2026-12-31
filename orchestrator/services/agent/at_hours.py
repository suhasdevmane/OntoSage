# -*- coding: utf-8 -*-
"""Which floor or room is the warmest, quietest or busiest at an hour of the day.

"Which floor is warmest before nine?" was read hour by hour for two floors of three, of a Sunday,
in five lookups and 90 seconds, and the floor with 22.48 °C was called the warmest with "floor 0
slightly cooler, 22.67" beside it (BUG-2386). An hour with no day named is of an ordinary day, and
what is usual then, for every floor, is one lookup.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: (quantity, words that a high figure makes true, words that a low one does)
_MOST = (
    ("temperature", r"warm(?:est|er)|hot(?:test|ter)", r"cold(?:est|er)|cool(?:est|er)|chilli(?:est|er)"),
    ("CO2", r"stuffi(?:est|er)", r"fresh(?:est|er)"),
    ("noise", r"nois(?:iest|ier)|loud(?:est|er)", r"quiet(?:est|er)"),
    ("illuminance", r"bright(?:est|er)", r"dark(?:est|er)|dimm(?:est|er)"),
    ("humidity", r"most\s+humid|damp(?:est|er)", r"dri(?:est|er)"),
    ("people", r"bus(?:iest|ier)|full(?:est|er)|most\s+(?:crowded|used)", r"empti(?:est|er)|least\s+busy"),
)  # fmt: skip
_WORDS = {
    w: n
    for n, w in enumerate(
        "one two three four five six seven eight nine ten eleven twelve".split(), start=1
    )
}
_AT = (
    rf"(?P<h>\d{{1,2}}|{'|'.join(_WORDS)}|noon|midday)(?::(?P<m>[0-5]\d))?\s*(?P<ap>[ap]\.?m\b\.?)?"
)
_HOUR_RE = re.compile(
    rf"\b(?P<how>before|by|after|from|at|around|about)\s+(?:around\s+|about\s+)?{_AT}(?!\s*(?:%|°|degrees|"
    r"people|rooms|floors|days|weeks|sensors|percent|ppm|db|lux)\b)(?:\s*o['\u2019]?clock)?",
    re.IGNORECASE,
)
_PART_RE = re.compile(
    r"\b(?:in|during|of|at|over)\s+(?:the\s+|an?\s+)?(?P<part>mornings?|afternoons?|evenings?|"
    r"lunch(?:\s?time)?s?)\b|\bfirst\s+thing\b",
    re.IGNORECASE,
)
_PARTS = {
    "morning": ("06:00", "12:00"),
    "afternoon": ("12:00", "18:00"),
    "evening": ("18:00", "23:00"),
    "lunch": ("12:00", "14:00"),
}
#: The lookups that read some other time than this minute.
_OF_A_TIME = (
    "what_is_usual", "read_period", "read_over_time", "compare", "compare_with_usual", "rank_places",
    "query_events", "query_tables",
)  # fmt: skip
_WHICH_RE = re.compile(
    r"^\W*(?:(?:and|so|ok(?:ay)?|but)\W+)?which\s+(?:of\s+(?:the|our)\s+)?(?P<of>floor|level|storey|"
    r"room)s?\s+(?:is|are|gets?|tends?\s+to\s+be|feels?|has|have)\b",
    re.IGNORECASE,
)
#: A day or a period of its own: how it usually is, is not what is asked.
_A_DAY_RE = re.compile(
    r"\b(?:today|yesterday|tonight|tomorrow|now|currently|last|this|since|past|(?:mon|tues|wednes|thurs|"
    r"fri|satur|sun)days?|weekends?|january|february|march|april|june|july|august|september|october|"
    r"november|december|20\d\d|will)\b",
    re.IGNORECASE,
)


#: "At two in the afternoon": the hour is said, and the part of the day says which two it is.
_OF_THE_PART_RE = re.compile(
    r"\s*(?:o['\u2019]?clock\s*)?(?:in\s+the\s+(?P<part>morning|afternoon|evening)|at\s+night)\b",
    re.IGNORECASE,
)


def hours_said(text: str) -> Optional[Tuple[str, str]]:
    """The hours of the day a question names ("before nine", "in the afternoon"), or None."""
    text = text or ""
    named = _HOUR_RE.search(text)
    if named and not named.group("ap"):
        of = _OF_THE_PART_RE.match(text, named.end())
        if of and named.group("h").lower() not in ("noon", "midday"):
            half = "am" if (of.group("part") or "").lower() == "morning" else "pm"
            said = f"{text[: named.end()].rstrip()} {half}"
            return hours_said(said[named.start() :])
    part = _PART_RE.search(text or "")
    if part:
        said = (part.group("part") or "morning").lower()
        return next((v for k, v in _PARTS.items() if said.startswith(k)), None)
    said_at = _HOUR_RE.search(text or "")
    if not said_at:
        return None
    word = said_at.group("h").lower()
    hour = 12 if word in ("noon", "midday") else _WORDS.get(word) or int(word)
    minute, ap = int(said_at.group("m") or 0), (said_at.group("ap") or "").lower()
    how = said_at.group("how").lower()
    if ap.startswith("p") and hour < 12:
        hour += 12
    elif not ap and hour < 7:
        hour += 12  # "after five" and "about 3" are of the afternoon in a building
    if hour > 23:
        return None
    at = 60 * hour + minute
    if how in ("before", "by"):
        first, last = (360, at) if at > 360 else (0, at)
    elif how in ("after", "from"):
        first, last = at, min(at + 180, 1439)
    else:
        first, last = max(0, at - 30), min(at + 30, 1439)
    if first >= last:
        return None
    return f"{first // 60:02d}:{first % 60:02d}", f"{last // 60:02d}:{last % 60:02d}"


_JUST_NOW_RE = re.compile(r"\b(?:now|currently|at\s+the\s+moment|today|tonight)\b", re.IGNORECASE)


def read_now_instead(question: str, steps: Sequence[Dict[str, Any]], now: str) -> str:
    """What to say when a question of an hour of the day was answered with this minute, or "".

    "What's the CO2 like on that floor at two in the afternoon?" was told 423 ppm, which was the
    reading of a Sunday evening (BUG-2424).
    """
    hours = hours_said(question)
    if not hours or _JUST_NOW_RE.search(question or "") or hours[0] <= now[-5:] <= hours[1]:
        return ""
    good = [s for s in steps if s.get("status") == "ok"]
    read = [s for s in good if s.get("tool") == "read_now"]
    others = [s for s in good if s.get("tool") in _OF_A_TIME]
    if not read or others:
        return ""
    return (
        f"it asks how it is from {hours[0]} to {hours[1]}, and the reading given is of {now[-5:]}. "
        f"Call what_is_usual with the same place and quantity, from_time='{hours[0]}' and "
        f"to_time='{hours[1]}', and answer from that, saying that it is what is usual then"
    )


#: "Which desks get the most sunlight?"
_BY_DAYLIGHT_RE = re.compile(
    r"\b(?:which|what|where|whereabouts)\b(?=[^.?!]*\b(?:rooms?|desks?|seats?|spaces?|places?|spots?|offices?|"
    r"areas?|corners?|put|sit|grow|plants?)\b)[^.?!]*\b(?:day\s?light|sun\s?light|natural\s+light|sunn(?:y|"
    r"iest)|sun)\b(?!\s*(?:harvest\w*|dimm\w*|sav\w*|sensors?))",
    re.IGNORECASE,
)
DAYLIGHT_CONTEXT = (
    "Daylight is told by the light measured around midday on days the building was open, which is "
    "looked up below; lamps count in it too, so say that it is the light level and no proof of sun. "
    "Leave out rooms nobody has a desk in (toilets, stores, server and plant rooms)."
)


def by_daylight(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The brightest rooms around midday, for a question on daylight with no hour named.

    "Which desks would suit plants and sunlight?" was answered from the lamps at one in the morning.
    """
    if not _BY_DAYLIGHT_RE.search(question or "") or hours_said(question):
        return []
    at_noon = {"from_time": "11:00", "to_time": "14:00", "days": "weekdays"}
    return [("what_is_usual", {"quantity": "illuminance", "of": "rooms", "top": 10, **at_noon})]


def which_then(question: str, own: str = "") -> List[Tuple[str, Dict[str, Any]]]:
    """What is usual at those hours on every floor or in the rooms, when no one day is named.

    ``own`` is a follow-up in the words it was typed in: its day, if it has one, is said there.
    """
    asked = _WHICH_RE.match(question or "")
    hours = hours_said(question)
    if not asked or not hours or _A_DAY_RE.search(own or question):
        return []
    of = "rooms" if asked.group("of").lower() == "room" else "floors"
    for quantity, high, low in _MOST:
        up = re.search(rf"\b(?:{high})\b", question, re.IGNORECASE)
        if up or re.search(rf"\b(?:{low})\b", question, re.IGNORECASE):
            spec: Dict[str, Any] = {"quantity": quantity, "of": of, "days": "weekdays"}
            spec.update(from_time=hours[0], to_time=hours[1])
            return [("what_is_usual", spec if up else {**spec, "lowest": True})]
    return []
