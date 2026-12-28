# -*- coding: utf-8 -*-
"""Rooms asked for by how many they hold and what is in them.

"Which rooms can hold 30 people and have a projector?" was answered with the rooms that have a
projector, and that no capacity is recorded, which it is (28 December 2026). One lookup checks both
needs for every room; the model read six others and not that one.

Only what the question says becomes a need. A time in it ("free at two") is left to the model, which
gives the same lookup its hours. Nothing here names a building or a room in it.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from . import one_sentence

_ROOMS = r"(?:rooms?|spaces?|venues?|halls?|labs?|theatres?|somewhere|anywhere|places?)"
_MANY = r"(?:people|persons?|students?|attendees|guests|participants|visitors|seats?|pax|of\s+us)"
_ABOUT = (
    r"(?:(?:about|around|at\s+least|over|up\s+to|more\s+than|a\s+(?:group|class|team|party)\s+of|"
    r"some)\s+)*"
)
#: "Hold 30 people", "seats 12", "for a class of 25", "a 20-seat room".
_HOLDS_RE = one_sentence.compiled(
    rf"\b{_ROOMS}\b[^.?!]{{0,50}}?\b(?:holds?|fits?|seats?|takes?|accommodates?|sits?)\s+{_ABOUT}"
    rf"(?P<a>\d{{1,3}})\b(?!\s*(?:%|:|\.\d|minutes?|hours?|h\b|am\b|pm\b))"
    rf"|\b{_ROOMS}\b[^.?!]{{0,50}}?\b(?:for|with|of)\s+{_ABOUT}(?P<b>\d{{1,3}})\s*(?:or\s+more\s+)?{_MANY}\b"
    rf"|\b(?P<c>\d{{1,3}})[\s-](?:seat(?:er)?|person)\s+(?:\w+\s+){{0,2}}?{_ROOMS}\b",
    re.IGNORECASE,
)
#: What a room may be recorded to have, in the words people use for it.
_THINGS = (
    r"projectors?|white\s?boards?|screens?|displays?|hearing\s+loops?|microphones?|cameras?|"
    r"video\s+conferenc\w+|lecture\s+capture|computers?|amplifiers?|speakers?|lecterns?|"
    r"step-free\s+access|windows?|sinks?|fume\s+cupboards?"
)
_THING_RE = re.compile(rf"\b(?:{_THINGS})\b", re.IGNORECASE)
_WITHOUT_RE = re.compile(rf"\b(?:without|no|not)\b[^.?!]{{0,20}}\b(?:{_THINGS})\b", re.IGNORECASE)
_ASKS_RE = re.compile(
    r"^\W*(?:(?:hi|hello|please|so|and|ok(?:ay)?)\W+)*(?:which|what|any|are\s+there|is\s+there|do\s+(?:we|you)\s+have|"
    r"have\s+(?:we|you)|find|show|list|give|i\s+(?:need|want|am\s+looking)|i['\u2019]m\s+looking|"
    r"we\s+(?:need|want)|where|looking\s+for|(?:can|could)\s+(?:you|i|we))\b",
    re.IGNORECASE,
)
#: A time, or a condition that a reading decides: the model gives the lookup those.
_MORE_THAN_THESE_RE = re.compile(
    r"\b(?:free|available|availability|book\w*|reserve\w*|now|today|tomorrow|tonight|yesterday|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|morning|afternoon|evening|next|\d{1,2}\s*(?:am|pm)|"
    r"\d{1,2}:\d\d|quiet\w*|warm\w*|cool\w*|cold\w*|bright\w*|light|stuffy|fresh|air|noise|co2|"
    r"temperature|near\w*|close\s+to|best|ideal|floor|level)\b",
    re.IGNORECASE,
)


def lookup(question: str) -> Dict[str, Any]:
    """The needs to check with ``find_rooms``, or {} when a question does not ask for such rooms."""
    said = question or ""
    held = _HOLDS_RE.search(said)
    if not held or not _ASKS_RE.search(said) or _MORE_THAN_THESE_RE.search(said):
        return {}
    if _WITHOUT_RE.search(said):
        return {}
    seats = int(next(n for n in held.groups() if n))
    things: List[str] = []
    for thing in (" ".join(m.group(0).lower().split()) for m in _THING_RE.finditer(said)):
        one = thing[:-1] if thing.endswith("s") else thing
        if one not in things:
            things.append(one)
    return {"seats": seats, **({"features": things} if things else {})} if seats > 1 else {}


_WHICH_ROOMS_RE = one_sentence.compiled(
    r"\b(?:which|what|any|all|how\s+many|list|show)\s+(?:of\s+)?(?:the\s+|our\s+)?(?:[\w-]+\s+){0,2}?"
    r"(?:rooms|spaces|labs|theatres|halls)\b",
    re.IGNORECASE,
)


def asks_which_rooms(question: str) -> bool:
    """Whether a question is about the rooms together, and names none of them."""
    said = question or ""
    return bool(_WHICH_ROOMS_RE.search(said)) and not re.search(
        r"\d+\.\d+|\broom\s+\w*\d", said, re.I
    )
