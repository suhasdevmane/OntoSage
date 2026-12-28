# -*- coding: utf-8 -*-
"""The other ordinary names of a place, for a building that calls it something else.

"What is the temperature in the lobby?" was told that nothing is named "lobby", in a building whose
lobby is its "Main Reception"; "washroom", "foyer", "boardroom", "stairs" and "elevators" named
nothing either, and "car park" was read as the fire assembly point beside it (28 December 2026). One
question in ninety of those collected for development says "lobby", "foyer" or "atrium".

Ordinary English only. Which of these names a building uses is read from its own model, its own
word comes before any other, and what was read for what is said in the lookup's note.
"""

from __future__ import annotations

import re
from typing import List, Sequence, Tuple

#: Names of one thing, in the order in which they are tried. The last of the first group is a thing
#: of its own as well, and is never asked for by another name.
_ALIKE: Tuple[Tuple[str, ...], ...] = (
    ("lobby", "foyer", "entrance hall", "front hall", "entrance lobby", "reception", "entrance"),
    ("reception", "reception desk", "front desk", "welcome desk", "lobby", "foyer"),
    ("parking area", "parking", "car park", "parking lot", "parking garage", "garage"),
    ("lift", "elevator"),
    ("toilet", "restroom", "washroom", "bathroom", "lavatory", "wc", "loo"),
    ("kitchen", "kitchenette", "break room", "breakroom", "tea point", "pantry", "staff room"),
    ("meeting room", "conference room", "boardroom", "board room"),
    ("corridor", "hallway", "passage"),
    ("stairwell", "staircase", "stairway", "stairs", "stair"),
    ("lecture theatre", "lecture hall", "lecture room", "auditorium"),
    ("post room", "mail room", "mailroom", "postroom"),
    ("server room", "data centre", "data center", "comms room"),
    ("plant room", "mechanical room", "boiler room", "utility room"),
    ("cafe", "canteen", "cafeteria", "coffee shop", "restaurant"),
    ("bike storage", "bicycle storage", "cycle storage", "bike store", "bike shed", "cycle store"),
    ("prayer room", "multi-faith room", "multifaith room", "quiet room"),
    ("first aid room", "medical room", "sick bay"),
)
#: What may stand beside the name without making it another place.
_BESIDE_IT_RE = re.compile(
    r"\b(?:the|a|an|our|your|this|that|any|main|building(?:['\u2019]s)?|area|on|in|at|of|"
    r"(?:floor|level|storey)\s*-?\d+|\d+(?:st|nd|rd|th)\s+(?:floor|level|storey)|"
    r"(?:ground|first|second|third|fourth|fifth|sixth|seventh|eighth|top|lower|upper)\s+"
    r"(?:floor|level|storey))\b|\W+",
    re.IGNORECASE,
)


_ITS_OWN = frozenset({"entrance", "entrances"})


def _named(word: str) -> "re.Pattern[str]":
    said = r"[\s-]+".join(re.escape(part) for part in word.split())
    return re.compile(rf"\b{said}(?:s|es)?\b", re.IGNORECASE)


_NAMED: Tuple[Tuple[Tuple[str, ...], Tuple["re.Pattern[str]", ...]], ...] = tuple(
    (names, tuple(_named(n) for n in names)) for names in _ALIKE
)


def _said_in(asked: str) -> Tuple[Sequence[str], str]:
    """The names alike to the one that was asked for, and the words that name it."""
    for own in (True, False):  # the group that a name leads before one that it only stands in
        for names, patterns in _NAMED:
            found = [m for m in (p.search(asked) for p in patterns) if m]
            found = [m for m in found if m.group(0).lower() not in _ITS_OWN]
            if not found:
                continue
            longest = max(found, key=lambda m: len(m.group(0)))
            leads = patterns[0].fullmatch(longest.group(0)) is not None
            rest = _BESIDE_IT_RE.sub("", asked[: longest.start()] + " " + asked[longest.end() :])
            if not rest and leads is own:
                return names, longest.group(0)
    return (), ""


#: Other ordinary names of a quantity, where the readings go by one of them.
_PEOPLE_PASSING_RE = re.compile(
    r"^(?:the\s+)?(?:foot|people|pedestrian|visitor|human)[\s-]+traffic(?:\s+(?:count|level|data))?s?$",
    re.IGNORECASE,
)


def of_a_quantity(asked: str) -> str:
    """The name readings are looked up by: "foot traffic" is counted as people."""
    return "footfall" if _PEOPLE_PASSING_RE.match(asked or "") else asked


def others(asked: str) -> List[str]:
    """The same place by its other ordinary names, or nothing when the words name more than it."""
    text = " ".join(str(asked or "").split())
    names, said = _said_in(text)
    # Not its own singular: "the lifts" are all of them, and were read as the goods lift.
    return [
        re.sub(re.escape(said), name, text, count=1)
        for name in names
        if not _named(name).fullmatch(said)
    ]
