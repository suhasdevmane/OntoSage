# -*- coding: utf-8 -*-
""" "And upstairs?": a place that is several floors, each of them read.

No building model holds a place called upstairs. Asked for the electric power there, the lookup
found nothing, the model read floors 1 and 2 of five, and said that floors 3 and 4 have no meter,
which nothing had looked for. Where the person stands is not known, so what is meant is every
floor above the ground floor, and an answer can say that it was read so (30 December 2026).
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

ABOVE_RE = re.compile(
    r"^\W*(?:the\s+|all\s+|all\s+the\s+)?(?:upstairs|upper\s+(?:floors?|levels?|store?ys?)|"
    r"(?:floors?|levels?)\s+above(?:\s+(?:the\s+)?ground(?:\s+(?:floor|level))?)?)"
    r"(?:\s+(?:rooms?|spaces?|areas?|floors?|zones?))?\W*$",
    re.IGNORECASE,
)
#: "Is it warmer upstairs than downstairs?" was told that nothing is measured downstairs.
BELOW_RE = re.compile(
    r"^\W*(?:the\s+)?down\s?stairs(?:\s+(?:floor|area|level)s?)?\W*$", re.IGNORECASE
)
#: "Meeting rooms upstairs", "the upstairs offices": the rooms of a kind on those floors.
_KIND_ABOVE_RE = re.compile(
    r"^\W*(?:(?:the|all|all\s+the)\s+)?(?:(?P<before>[a-z][a-z -]{2,40}?)\s+(?:that\s+are\s+)?(?:upstairs|"
    r"(?:on|of)\s+(?:the|all)\s+upper\s+floors?)|upstairs\s+(?P<after>[a-z][a-z -]{2,40}?))\W*$",
    re.IGNORECASE,
)
#: Lookups that give one figure or one short verdict for a place.
_EACH_FLOOR = ("read_now", "read_period", "what_is_usual", "compare_with_usual")
_SAID_RE = re.compile(
    r"\bupstairs\b|\bupper\s+(?:floors?|levels?|store?ys?)\b|"
    r"\b(?:floors?|levels?)\s+above\s+(?:the\s+)?ground\b",
    re.IGNORECASE,
)
_ONE_FLOOR_RE = re.compile(r"^\W*(?:the\s+)?(?:floor|level)\s*\d+\W*$", re.IGNORECASE)
#: More floors than this are not read one by one: the ranking of the floors gives them in one list.
_MOST = 8
#: As many sides as one comparison takes.
_SIDES = 6


def said(text: str) -> bool:
    """Whether a text speaks of the floors upstairs and of no floor by its number."""
    return bool(_SAID_RE.search(text or "")) and not re.search(
        r"\b(?:floor|level)\s*\d", text or "", re.IGNORECASE
    )


def widened(tools: Any, name: str, given: Dict[str, Any]) -> Dict[str, Any]:
    """The arguments of a lookup with "upstairs" for the one floor that the model took for it.

    "Is the water supply okay upstairs?" was read on floor 1 of five. The first reading of a
    quantity is widened; after it every floor was given, and one of them is read as it is asked for.
    """
    if name not in _EACH_FLOOR or not _ONE_FLOOR_RE.match(str(given.get("place") or "")):
        return given
    if not said(getattr(tools, "in_full", "") or getattr(tools, "question", "") or ""):
        return given
    seen = tools.__dict__.setdefault("_read_upstairs", set())
    one = (name, str(given.get("quantity") or "").lower())
    if one in seen:
        return given
    seen.add(one)
    return {**given, "place": "upstairs"}


async def floors(tools: Any) -> List[int]:
    """The numbers of the floors above the ground floor, lowest first."""
    numbers = sorted({p.floor for p in (await tools._map()).floors() if p.floor is not None})
    if not numbers:
        return []
    return [n for n in numbers if n > _ground_of(numbers)]


def _ground_of(numbers: Sequence[int]) -> int:
    return 0 if 0 in numbers else 1 if 1 in numbers else min(numbers)


async def as_floors(tools: Any, place: str) -> Optional[Tuple[str, List[str]]]:
    """(how the floors are called together, each by its number) for "upstairs", or None."""
    numbers = [p.floor for p in (await tools._map()).floors() if p.floor is not None]
    if BELOW_RE.match(place or "") and numbers:
        ground = f"floor {_ground_of(numbers)}"
        return f"the ground floor, {ground}", [ground]
    above = await floors(tools) if ABOVE_RE.match(place or "") else []
    if len(above) < 2:
        return (f"floor {above[0]}", [f"floor {above[0]}"]) if above else None
    in_a_row = above[-1] - above[0] == len(above) - 1
    named = (
        f"{above[0]} to {above[-1]}"
        if in_a_row and len(above) > 2
        else (", ".join(map(str, above[:-1])) + f" and {above[-1]}")
    )
    return f"floors {named}", [f"floor {n}" for n in above]


async def _downstairs(
    tools: Any, name: str, given: Dict[str, Any], where: str
) -> Optional[Dict[str, Any]]:
    """What a lookup of "downstairs" gives: that of the ground floor, and that it was read so."""
    numbers = [p.floor for p in (await tools._map()).floors() if p.floor is not None]
    if not numbers:
        return None
    ground = f"floor {_ground_of(numbers)}"
    got = await _of_one(tools, name, {**given, where: ground})
    return {**got, "read_as": f"'{given[where]}' was read as the ground floor, {ground}"}


def _against_the_ground(
    got: Dict[str, Any], sides: Sequence[Dict[str, Any]], above: Sequence[str], ground: str
) -> Dict[str, Any]:
    """Which floors are higher than the ground floor and which lower, worked out here.

    With the six figures before it an answer called 22.02 warmer than 22.05 (31 December 2026).
    """
    rows, key = got.get("sides") or [], str(got.get("statistic") or "")
    if got.get("status") != "ok" or len(rows) != len(sides) or not all(key in r for r in rows):
        return {}
    figures = {str(s["place"]): float(r[key]) for s, r in zip(sides, rows)}
    if ground not in figures or len(figures) != len(sides):
        return {}
    apart = {f: round(figures[f] - figures[ground], 2) for f in above if f in figures}
    return {
        "higher_than_downstairs": {f: d for f, d in apart.items() if d > 0},
        "lower_than_downstairs": {f: d for f, d in apart.items() if d < 0},
    }


async def _side_by_side(tools: Any, given: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A comparison with "upstairs" or "downstairs" for a side, made of the floors they are.

    "Is it warmer upstairs than downstairs?" was answered with the question which floors were
    meant (30 December 2026).
    """
    asked = given.get("sides")
    if not isinstance(asked, list) or not all(isinstance(s, dict) for s in asked):
        return None
    named = [str(s.get("place") or "") for s in asked]
    if not any(ABOVE_RE.match(n) or BELOW_RE.match(n) for n in named):
        return None
    numbers = [p.floor for p in (await tools._map()).floors() if p.floor is not None]
    if not numbers:
        return None
    ground, above = f"floor {_ground_of(numbers)}", [f"floor {n}" for n in await floors(tools)]
    sides: List[Dict[str, Any]] = []
    for name, side in zip(named, asked):
        meant = above if ABOVE_RE.match(name) else [ground] if BELOW_RE.match(name) else [name]
        sides += [{**side, "place": place} for place in meant]
    if len(sides) > _SIDES:
        return {
            "status": "bad_arguments",
            "error": f"upstairs is {len(above)} floors here, too many for one comparison. Call "
            "read_now or read_period for the place 'upstairs' and again for 'downstairs'",
        }
    got = await tools.compare(**{**given, "sides": sides})
    return {
        **got,
        **_against_the_ground(got, sides, above, ground),
        "read_as": f"downstairs is the ground floor, {ground}; upstairs is every floor above it: "
        f"{', '.join(above)}. Say so, and say whether all of them or only some are higher",
    }


async def read(tools: Any, name: str, given: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What a lookup of "upstairs" gives for each floor there is, or None for any other place."""
    if name == "compare":
        return await _side_by_side(tools, given)
    where = next((k for k in ("place", "floor") if given.get(k)), "")
    place = str(given[where]) if where else ""
    if BELOW_RE.match(place):
        return await _downstairs(tools, name, given, where)
    of_a_kind = None if ABOVE_RE.match(place) else _KIND_ABOVE_RE.match(place)
    if not of_a_kind and not ABOVE_RE.match(place):
        return None
    kind = (of_a_kind.group("before") or of_a_kind.group("after")).strip() if of_a_kind else ""
    of = f"{kind if kind.endswith('s') else kind + 's'} on " if kind else ""
    above = await floors(tools)
    if not above:
        return None
    named = ", ".join(f"{of}floor {n}" for n in above)
    if name == "what_else_changed" and not kind:
        # People, weather and bookings differ by the day and not by the floor.
        got = await getattr(tools, name)(**{**given, "place": "the building"})
        return {**got, "read_as": "the whole building, of which these floors are the most"}
    if name not in _EACH_FLOOR or len(above) > _MOST:
        # "The building" gives them all, and the ranking of the floors sets them side by side.
        return {
            "status": "bad_arguments",
            "error": f"'{place}' is several floors here: {named}. Call this for one of them after "
            "another, or for the building and take these floors from it. Say which you read",
        }
    got = await asyncio.gather(
        *(_of_one(tools, name, {**given, "place": f"{of}floor {n}"}) for n in above)
    )
    found = [r for r in got if r.get("status") == "ok"]
    if not found:
        return None if kind and got[0].get("status") == "not_found" else got[0]
    return {
        "status": "ok",
        "place": named if kind else f"the floors above the ground floor: {named}",
        "quantity": given.get("quantity"),
        "each_floor": [
            (
                {k: v for k, v in r.items() if not k.startswith("_") and k != "quantity"}
                if r.get("status") == "ok"
                else {
                    "place": f"{of}floor {n}",
                    "status": r.get("status"),
                    "note": r.get("note", ""),
                }
            )
            for n, r in zip(above, got)
        ],
        "read_first": f"'{place}' was read as every floor above the ground floor. Say so, and give "
        "each of them, or the lowest and the highest with their floors",
        "_series": sorted({s for r in found for s in r.get("_series") or []}),
    }


async def _of_one(tools: Any, name: str, given: Dict[str, Any]) -> Dict[str, Any]:
    return await tools._several(name, given) or await getattr(tools, name)(**given)
