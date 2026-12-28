# -*- coding: utf-8 -*-
"""Whether something is used for nothing: no meter counts waste, and three readings show it.

"How much energy is being wasted right now?" was answered "there is no separate measurement of
wasted energy", and "is heating being used unnecessarily in many areas?" with the average
temperature and the words that no occupancy is recorded, which it is (28 December 2026). One
question in a hundred of those collected for development asks this.

What a building holds of it: rooms that are lit or heated with nobody in them, what is used in the
hours when few people are in, and whether that is more than usual. All three are read before the
model is asked anything. Nothing here names a building or a place in it.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from . import one_sentence, question_notes

Lookup = Tuple[str, Dict[str, Any]]

_SUPPLY = (
    r"energy|electric\w*|power|kwh|heat(?:ing|ed)?|radiators?|boilers?|cool(?:ing|ed)?|chillers?|"
    r"air[\s-]*con\w*|lights?|lighting|lit|water|resources?"
)
_FOR_NOTHING = (
    r"wast(?:e|ed|es|ing|age|eful(?:ly)?)|unnecessar(?:y|ily)|needless(?:ly)?|for\s+nothing|"
    r"left\s+(?:switched\s+)?(?:on|running)|still\s+on|"
    r"(?:empty|unoccupied|unused|vacant)\s+(?:\w+\s+)?(?:rooms?|spaces?|zones?|areas?|offices?|floors?)|"
    r"(?:rooms?|spaces?|areas?|offices?)\s+(?:that\s+are\s+)?(?:empty|unoccupied|not\s+(?:being\s+)?used)"
)
_IS_IT_WASTED_RE = one_sentence.compiled(
    rf"\b(?:{_SUPPLY})\b[^.?!]{{0,60}}\b(?:{_FOR_NOTHING})\b|"
    rf"\b(?:{_FOR_NOTHING})\b[^.?!]{{0,40}}\b(?:{_SUPPLY})\b",
    re.IGNORECASE,
)
#: What could be done, how a thing works, what a tap costs, what is recovered, and orders: not
#: whether it happens here now. A day or a week that is named is read by its own lookups.
_ASKS_ELSE_RE = one_sentence.compiled(
    r"^\W*(?:how|what|why)\s+(?:can|could|do|does|did|should|would|will|might|to)\b|\bif\b|"
    r"^\W*(?:can|could|will|would|do|does)\s+(?:you|i|we|it|the\s+(?:building|system|sensors?|ai|data))\b"
    r"(?![^.?!]*\b(?:find|identify|see|tell|show|spot|detect)\b)|"
    r"\bwaste\s+(?:heat|water|bins?|paper|food|collection|management)\b|\b(?:waste|foul|grey)water\b|"
    r"\b(?:recover\w*|re-?us(?:e|ed|ing)|recycl\w+|reduc\w+|minimi[sz]\w+|prevent\w*|avoid\w*|alerts?|"
    r"notif\w+|automat\w+|sav(?:e|es|ing)|chiller[^.?!]*\band\b[^.?!]*boiler|yesterday|last\s+\w+|"
    r"this\s+(?:week|month|year))\b",
    re.IGNORECASE,
)
_OF = (
    ("light", r"lights?|lighting|lit"),
    ("water", r"water"),
    ("heat", r"heat(?:ing|ed)?|radiators?|boilers?"),
    ("cool", r"cool(?:ing|ed)?|chillers?|air[\s-]*con\w*"),
)
_A_FLOOR_RE = re.compile(r"\b(?:floor|level|storey)\b", re.IGNORECASE)
#: Warmer than this a room is being kept for people; cooler, it is being chilled for them.
_KEPT_WARM, _KEPT_COOL, _LIT = 20, 21, 100

CONTEXT = (
    "This asks whether something is used for nothing. No meter counts waste, so say what shows it, "
    "from the lookups: how many rooms have nobody in them and are lit or heated all the same (name "
    "a few; 'miss_one_need' rooms are not such rooms), what is used in the quietest hours beside "
    "the busiest ('usual_by_hour': what runs then runs with few people in), and whether the use is "
    "above the usual. Begin with what those say, yes or no and how much, and say last, in one "
    "sentence, that the wasted amount itself is not measured. Never add a kWh figure for the waste."
)


def of_what(question: str) -> str:
    """What may be used for nothing: "light", "water", "heat", "cool" or "energy"; "" if not asked."""
    asked = question or ""
    if not _IS_IT_WASTED_RE.search(asked) or _ASKS_ELSE_RE.search(asked):
        return ""
    if question_notes.asks_for_lit_and_empty(asked) or question_notes.asks_if_lights_stay_on(asked):
        return ""  # a lookup of its own, over the rooms or over the nights
    return next(
        (kind for kind, words in _OF if re.search(rf"\b(?:{words})\b", asked, re.I)), "energy"
    )


def lookups(question: str, place: str = "the building") -> List[Lookup]:
    """What is read for such a question, or nothing."""
    kind = of_what(question)
    if not kind:
        return []
    if place != "the building" and not _A_FLOOR_RE.search(place):  # one room
        by = {"light": ("light level",), "heat": ("temperature",), "cool": ("temperature",)}
        read = ("people", *by.get(kind, ("light level", "temperature")))
        return [("read_now", {"place": place, "quantity": q}) for q in read]
    empty = {"quantity": "people", "below": 1}
    lit = {"quantity": "light level", "above": _LIT, "best": "highest"}
    warm = {"quantity": "temperature", "above": _KEPT_WARM, "best": "highest"}
    cool = {"quantity": "temperature", "below": _KEPT_COOL, "best": "lowest"}
    of_a_room = {"light": [lit], "heat": [warm], "cool": [cool], "energy": [lit, warm]}
    within = {} if place == "the building" else {"floor": place}
    rooms: List[Lookup] = [
        ("find_rooms", {"readings": [empty, need], **within}) for need in of_a_room.get(kind, [])
    ]
    used = "water" if kind == "water" else "electricity"
    return [
        *rooms,
        ("what_is_usual", {"place": place, "quantity": used}),
        ("compare_with_usual", {"place": place, "quantity": used}),
    ]


def context(question: str) -> str:
    """How such a question is answered, or ""."""
    return CONTEXT if of_what(question) else ""
