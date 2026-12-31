# -*- coding: utf-8 -*-
"""Rooms that are booked now and have nobody in them.

"Are there any spaces reserved but not currently in use?" was answered from the bookings of the day
alone: "all are either finished or still running", so none. A booking does not say that anybody
came. The log of bookings and the timetable say which rooms are taken at this moment, the people
counts say which of those have somebody in them, and the two are put side by side here for every
room (30 December 2026). A booked room without a people count is said to be not known.

Only for now: whether a room was used through a booking last week is another question, and it is
left to the counts of that period. Nothing here names a building or a room of one.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import one_sentence, suitable

Lookup = Tuple[str, Dict[str, Any]]

_TAKEN = r"(?:reserved|booked|bookings?|reservations?|timetabled|scheduled)"
_NOBODY = (
    r"(?:(?:not|isn['\u2019]?t|aren['\u2019]?t)\s+(?:\w+\s+){0,2}?(?:in\s+use|used|occupied|there)|"
    r"unused|unoccupied|empty|vacant|nobody|no[\s-]?one|no[\s-]?shows?|did(?:n['\u2019]t|\s+not)\s+"
    r"(?:come|turn\s+up|show\s+up)|no\s+people)"
)
_BOOKED_AND_EMPTY_RE = one_sentence.compiled(
    rf"\b{_TAKEN}\b[^.?!]{{0,60}}?\b{_NOBODY}\b|\b{_NOBODY}\b[^.?!]{{0,40}}?\b{_TAKEN}\b|"
    r"\bghost\s+(?:meetings?|bookings?)\b",
    re.IGNORECASE,
)
#: "Is there a room that is not booked and empty?" asks for a free one; a day that is gone, a rule
#: and a remedy are other questions.
_ASKS_ELSE_RE = one_sentence.compiled(
    r"\b(?:not|never|isn['\u2019]?t|aren['\u2019]?t|un)[\s-]*(?:\w+\s+)?(?:booked|reserved)\b|"
    r"\bunbooked\b|\bfree\b|\b(?:yesterday|last|past|week|month|year|usually|often|tomorrow|how\s+many\s+"
    r"times|what\s+happens|if|when|policy|rules?|should|would|could\s+(?:you|we)|why)\b",
    re.IGNORECASE,
)
#: So many rooms are named; of more, the floors are counted.
_NAMED = 12

CONTEXT = (
    "It asks which rooms are booked now and stand empty. 'booked_now' holds that, from the bookings, "
    "the timetable and the people counts: say how many are booked and how many of those have nobody "
    "in them, and name some with their booking. A booked room without a people count is not known. "
    "If the building is closed now, say so after these numbers: it explains the empty rooms, and the "
    "bookings stand all the same. For upstairs or for one floor take its count from "
    "'booked_and_empty_per_floor'."
)
#: The note on a closure had come first, and the answer was the closure and no booking.
FIRST = "say the numbers of booked_now first, and then any closure"


def asked(question: str) -> bool:
    """Whether a question asks for rooms that are booked now and empty."""
    text = question or ""
    return bool(_BOOKED_AND_EMPTY_RE.search(text)) and not _ASKS_ELSE_RE.search(text)


_WHY_RE = re.compile(
    r"^\W*(?:(?:and|but|so)\W+)?(?:why|how\s+come|what\s+is\s+the\s+reason)\b", re.I
)
WHY = (
    "It asks why booked rooms stand empty. A booking says who reserved a room and not that anybody is "
    "in it: 'booked_now' has the people counted, and nobody may be called present from a booking. If "
    "the building is closed now, that is the reason that can be read. If not, the records do not say "
    "why nobody came: say so."
)


def asks_why(question: str) -> bool:
    """Whether a question asks for the reason that booked rooms are empty.

    "Room 1.40 is booked, so the room is in use" was the answer, of a room with nobody in it.
    """
    text = question or ""
    return bool(_WHY_RE.match(text) and _BOOKED_AND_EMPTY_RE.search(text))


def lookups(question: str, place: str, now: datetime) -> List[Lookup]:
    """What is read for such a question, or nothing."""
    if not (asked(question) or asks_why(question)):
        return []
    at = now.strftime("%Y-%m-%d %H:%M")
    return [("query_events", {"kind": "booking", "place": place, "start": at, "end": at})]


def context(question: str) -> str:
    """How such a question is answered, or ""."""
    return CONTEXT if asked(question) else WHY if asks_why(question) else ""


def left_out(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """That an answer says nothing of the booked rooms a lookup found empty, or "".

    82 rooms were booked and 81 of them empty, and the answer was that the building is closed.
    """
    for step in steps:
        found = (step.get("result") or {}).get("booked_now") or {}
        taken, nobody = (
            found.get(k) for k in ("rooms_booked_or_timetabled", "of_these_nobody_is_in")
        )
        if not nobody or re.search(rf"(?<![\d.]){nobody}(?![\d.]*\d)", answer or ""):
            continue
        return (
            f"it leaves out what was asked: {taken} rooms are booked or timetabled now, and nobody "
            f"is counted in {nobody} of them. Say that first, with a few of the rooms, then why"
        )
    return ""


def side_by_side(
    rooms: Sequence[Any], free: suitable.Need, empty: Optional[suitable.Need]
) -> Dict[str, Any]:
    """The rooms taken now, and how many of them have nobody, somebody, or no count."""
    taken = [r for r in rooms if free.met.get(r.iri) is False]
    counted = empty.met if empty is not None else {}
    nobody = [r for r in taken if counted.get(r.iri) is True]
    somebody = [r for r in taken if counted.get(r.iri) is False]
    out: Dict[str, Any] = {
        "rooms_booked_or_timetabled": len(taken),
        "of_these_nobody_is_in": len(nobody),
        "of_these_somebody_is_in": len(somebody),
        "of_these_no_people_count_is_known": len(taken) - len(nobody) - len(somebody),
    }
    if nobody:
        out["booked_and_empty"] = [
            {"room": r.said, "taken": free.shown.get(r.iri, "")} for r in nobody[:_NAMED]
        ]
        if len(nobody) > _NAMED:
            floors: Dict[str, int] = {}
            for r in nobody:
                on = "no floor recorded" if r.floor is None else f"floor {r.floor}"
                floors[on] = floors.get(on, 0) + 1
            out["booked_and_empty_per_floor"] = floors
            out["not_named_here"] = len(nobody) - _NAMED
    out["how_it_is_known"] = "each room's newest people count beside its booking at this moment"
    return out


async def look(tools: Any, book: Any, rooms: Sequence[Any], now: str) -> Dict[str, Any]:
    """The rooms booked at this moment beside the people counted in them, or nothing."""
    # "Ten rooms are booked at the moment" counted the five booked for later in that hour.
    free = await tools._need_of_being_free(rooms, now, now, moment="at")
    if not isinstance(free, suitable.Need) or not free.met:
        return {}
    taken = [r for r in rooms if free.met.get(r.iri) is False]
    if not taken:
        return {"booked_now": side_by_side(rooms, free, None)}
    read = await tools._need_of_reading(book, taken, {"quantity": "people", "below": 1})
    empty = read[0] if isinstance(read, tuple) else None
    return {"booked_now": side_by_side(rooms, free, empty)}
