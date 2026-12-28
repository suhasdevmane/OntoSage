# -*- coding: utf-8 -*-
"""How full a place is: the people counted in it beside the number it is recorded to hold.

"Which floor has the most free desks right now?" and "how full is the library?" need two figures
that no lookup gave together. The count alone was given, or nothing was looked up at all and the
question went to a lane that ran until the request timed out (BUG-2009); 92 of the 4,060 bank
questions ask how full or how busy something is, or for its capacity.

ONLY WHERE A NUMBER IS RECORDED. A building records how many a teaching room holds and seldom how
many an office does, so a floor's places left are those of its rooms with a recorded number, and
the result says how many rooms have none.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Sequence, Tuple

#: The unit a count of people has in this package's results.
PEOPLE = "people"

NOTE = (
    "places left are the seats or the capacity recorded for a room, less the people counted in "
    "it; desks are not recorded one by one, and a room without a recorded number is left out"
)


#: Asked for the rooms with more people than they hold, and not for the busiest.
OVER_FULL_RE = re.compile(
    r"\bover[\s-]?(?:crowd\w*|full|filled|capacity|occupied|occupancy)|\btoo\s+(?:full|crowded|"
    r"many\s+people)|\b(?:above|beyond|exceed\w*|more\s+(?:people\s+)?than)\b[^.?!]{0,40}"
    r"\b(?:capacity|holds?|seats?)\b",
    re.IGNORECASE,
)
OVER_FULL = (
    "overcrowded means more people than the room is recorded to hold: name only the rooms of "
    "'rooms_with_more_people_than_they_hold'. A room that is exactly full is not one of them"
)


def holds(held: Dict[str, int]) -> Optional[int]:
    """How many a room takes: the lower of what is recorded, its seats or its capacity."""
    numbers = [int(v) for v in (held or {}).values() if v]
    return min(numbers) if numbers else None


def of_a_room(people: float, size: int) -> Dict[str, Any]:
    """One room's people beside the number it holds."""
    out: Dict[str, Any] = {
        "recorded_to_hold": size,
        "places_left": max(0, round(size - people)),
        "percent_full": round(100.0 * people / size),
    }
    if people > size:
        out["more_than_it_holds_by"] = round(people - size)
    return out


def of_several(pairs: Sequence[Tuple[float, int]], without: int) -> Dict[str, Any]:
    """The rooms of a floor or a building with a recorded number, taken together."""
    size, people = sum(s for _, s in pairs), sum(p for p, _ in pairs)
    return {
        "rooms": len(pairs),
        "they_hold": size,
        "people_in_them": round(people),
        "places_left": max(0, round(size - people)),
        "rooms_without_a_recorded_number": without,
    }
