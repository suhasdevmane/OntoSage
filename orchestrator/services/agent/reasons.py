# -*- coding: utf-8 -*-
"""What else differed when a reading changed, read for both periods in one lookup.

"What is the likely reason for the change?" was answered with six electrical work orders, put
forward as the reason that a building used less electricity. The model had looked up what it
thought of, and nothing that moves electricity use. What usually explains a reading is few and
known: the people there, the weather, and whether the room was in use. Those are read here for
the period and for the one it is set beside, and sorted into what differs and what does not.

Nothing here says WHY. A difference that coincides is a possible reason, and the result says so.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: A share by which a count of people or bookings has to differ before it is a difference.
_SHARE = 0.10
#: And by how much, in its own unit, whatever the share: two people in place of one is noise.
_AT_LEAST = {"people": 1.0, "people who arrived": 5.0, "bookings": 1.0}
#: A difference of the outside temperature that a building feels.
_DEGREES = 1.5
_USUAL = "usual for these hours"


#: How each of these moves a reading, where it is known: 1 with it, -1 against it, 0 not at all.
#: What is not here may go either way: a cold day raises the electricity of a heated building
#: and lowers that of a cooled one. "The floor is warmer because it is colder outside" was told.
_MOVES: Dict[str, Dict[str, int]] = {
    "temperature": {"outside temperature": 1, "people": 1, "bookings": 1},
    "co2": {"outside temperature": 0, "people": 1, "bookings": 1},
    # Cold air holds little water: brought in and warmed, it is dry.
    "humidity": {"outside temperature": 1, "people": 1, "bookings": 1},
    "noise": {"outside temperature": 0, "people": 1, "bookings": 1},
    "illuminance": {"outside temperature": 0},
    "electricity": {"people": 1, "people who arrived": 1, "bookings": 1},
    "water": {"people": 1, "people who arrived": 1, "bookings": 1},
    "gas": {"outside temperature": -1},
}
#: A difference of the reading itself that is worth a reason, in its own unit or as a share.
_WORTH_A_REASON = {"temperature": 0.5, "humidity": 3.0, "noise": 2.0}
_WORTH_A_SHARE = 0.05


def _kind_of(quantity: str) -> str:
    low = str(quantity or "").lower().replace("\u2082", "2")
    if "carbon dioxide" in low:
        return "co2"
    return next((k for k in _MOVES if k in low), "")


def _moved(quantity: str, now: float, before: float) -> int:
    """1 when the reading itself is higher than the one it is set beside, -1 lower, 0 the same."""
    gap = now - before
    least = _WORTH_A_REASON.get(_kind_of(quantity), _WORTH_A_SHARE * max(abs(now), abs(before)))
    return 0 if abs(gap) < least else 1 if gap > 0 else -1


def _bears_on(quantity: str, what: str, moved: int, gap: float) -> bool:
    """Whether a difference could have moved the reading the way it went, as far as is known."""
    way = _MOVES.get(_kind_of(quantity), {}).get(what)
    if way is None or not moved:
        return True
    return way != 0 and way * (1 if gap > 0 else -1) == moved


def _differs(what: str, now: float, before: float) -> bool:
    gap = abs(now - before)
    if "temperature" in what:
        return gap >= _DEGREES
    return gap >= _AT_LEAST.get(what, 1.0) and gap > _SHARE * max(abs(now), abs(before))


def _row(what: str, now: float, before: float, unit: str, beside: str) -> Dict[str, Any]:
    from orchestrator.services.agent.toolbox import _figure

    return {
        "what": what,
        "in_the_period": _figure(now),
        beside: _figure(before),
        "difference": _figure(now - before),
        "unit": unit,
    }


async def look(
    tools: Any,
    place: str,
    quantity: str,
    start: str = "",
    end: str = "",
    compare_start: str = "",
    compare_end: str = "",
) -> Dict[str, Any]:
    """People, weather and bookings for a period beside another, or beside what is usual."""
    from orchestrator.services.agent import toolbox as tb

    _book, match, stop = await tools._place(place)
    if stop:
        return stop
    given = bool(compare_start and compare_end and start and end)
    beside = "in_the_other_period" if given else _USUAL
    whole = bool(match.main and match.main.kind == "building")
    asked = str(quantity or "").lower()

    async def _reading(what: str, where: str, of: str) -> Tuple[str, Any]:
        """``(what, (now, before, unit))``, or ``(what, why there is none)``."""
        if given:
            sides = [
                {"place": where, "start": start, "end": end},
                {"place": where, "start": compare_start, "end": compare_end},
            ]
            got = await tools.compare(of, sides)
            both = [s.get("average", s.get("total")) for s in got.get("sides") or []]
        else:
            got = await tools.compare_with_usual(where, of, start, end)
            both = [got.get("average", got.get("total")), got.get("usual_average")]
        if got.get("status") != tb.OK or len(both) != 2 or None in both:
            return what, str(got.get("note") or got.get("error") or "no readings then")[:120]
        return what, (float(both[0]), float(both[1]), str(got.get("unit") or ""))

    async def _logged(what: str, kind: str, field: str) -> Tuple[str, Any]:
        """The same of the live log, which counts and does not measure."""
        spans = [(start, end), (compare_start, compare_end)]
        got = [await tools.query_events(kind, a, b, place=place) for a, b in spans]
        if any(g.get("status") not in (tb.OK, tb.NO_ROWS) for g in got):
            return what, "the log could not be read"
        both = [float(g.get(field) or 0) for g in got]
        if not any(both):
            return what, "the log holds none for either period"
        if kind == "arrivals" and not all(both):
            # Nobody at all through the entrance is a log that had stopped, not an empty building.
            return what, "the entrance log holds none for one of the two, and it can have gaps"
        return what, (both[0], both[1], what.split()[0])

    async def _the_reading() -> Tuple[str, Any]:
        """The reading itself; the power of a building or a floor is what its meter counted.

        18 kW by the meter was given for a floor, and the reason was looked for in 3.74 kW, what
        the few power sensors there read.
        """
        if "power" in asked and match.main and match.main.kind in ("building", "floor"):
            got = await _reading("by the meter", place, "electricity")
            if not isinstance(got[1], str):
                return got
        return await _reading("the reading", place, quantity)

    wanted = []
    if "people" not in asked and "occupan" not in asked:
        if whole and given and tools._events is not None:
            # Every room's head count for two weeks is millions of readings; the entrance
            # counts the same people once.
            wanted.append(_logged("people who arrived", "arrivals", "arrivals"))
        else:
            wanted.append(_reading("people", place, "people"))
    if not (match.main and match.main.outdoor):
        wanted.append(_reading("outside temperature", "outside", "temperature"))
    if given and not whole and tools._events is not None:
        wanted.append(_logged("bookings", "booking", "started_in_the_period"))

    differs: List[Dict[str, Any]] = []
    same: List[Dict[str, Any]] = []
    against: List[Dict[str, Any]] = []
    unknown: List[str] = []
    itself, *others = await asyncio.gather(_the_reading(), *wanted)
    if itself[0] != "the reading":
        quantity = "electricity"
    moved = _moved(quantity, *itself[1][:2]) if not isinstance(itself[1], str) else 0
    for what, got in others:
        if isinstance(got, str):
            unknown.append(f"{what}: {got}")
            continue
        now, before, unit = got
        fits = _bears_on(quantity, what, moved, now - before)
        (same if not _differs(what, now, before) else differs if fits else against).append(
            _row(what, now, before, unit, beside)
        )
    as_usual = not isinstance(itself[1], str) and not moved
    if as_usual:
        # "It is the same as usual ... a possible reason is that it is colder outside."
        differs = against = []
    result: Dict[str, Any] = {
        "status": tb.OK if as_usual or differs or same or against else tb.NOTHING_MATCHED,
        "place": match.said,
        "asked_of": quantity,
        **(
            {} if isinstance(itself[1], str) else {"the_reading": _itself(itself[1], beside, moved)}
        ),
        # Left out when it is empty: "the 'differs' list is empty" was said to an occupant.
        **({"differs": differs} if differs else {}),
        **({"cannot_be_the_reason": against} if against else {}),
        "much_the_same": same,
        "_series": (
            ["events"] if any("arrived" in r["what"] for r in differs + same + against) else []
        ),
    }
    if unknown:
        result["not_known"] = unknown
    result["note"] = (
        "what differs is a possible reason and not a proven one; give its figures"
        if differs
        else "nothing that could be read differs, so the records do not give the reason: say that"
        + (", and what could not be read" if unknown else "")
    )
    if as_usual:
        result["note"] = (
            "the reading itself is much the same in both, so there is nothing to give a reason "
            "for. Say that, and name no reason"
        )
    if against:
        result["note"] += (
            ". What stands under cannot_be_the_reason differs too, but would have moved the "
            "reading the other way or not at all: do not give it as a reason"
        )
    return result


def _itself(got: Tuple[float, float, str], beside: str, moved: int) -> Dict[str, Any]:
    """The reading that a reason is wanted for, and whether there is a change to explain."""
    now, before, unit = got
    row = _row("the reading itself", now, before, unit, beside)
    row["it_is"] = {
        1: "higher",
        -1: "lower",
        0: "much the same, so there is no change here to give a reason for: say that",
    }[moved]
    return row


def of_the_last_two(earlier: Sequence[Dict[str, Any]]) -> Optional[Tuple[str, Dict[str, Any]]]:
    """The lookup of reasons for two periods that were read one after the other, or None.

    "What could explain the difference?", of two weekends read by two lookups, was searched for
    among public events and catering.
    """
    read = [dict(f.get("arguments") or {}) for f in earlier if f.get("tool") == "read_period"]
    read = [a for a in read if a.get("start") and a.get("end")]
    if not read:
        return None
    one = read[-1]
    same = [
        a
        for a in read[:-1]
        if (a.get("place"), a.get("quantity")) == (one.get("place"), one.get("quantity"))
        # Two periods beside each other, and not one within the other.
        and (str(a["end"]) <= str(one["start"]) or str(a["start"]) >= str(one["end"]))
    ]
    if not same or not one.get("place") or not one.get("quantity"):
        return None
    other = same[-1]
    return "what_else_changed", {
        "place": one["place"],
        "quantity": one["quantity"],
        "start": one["start"],
        "end": one["end"],
        "compare_start": other["start"],
        "compare_end": other["end"],
    }


def of_the_last_lookup(focus: Dict[str, Any]) -> Optional[Tuple[str, Dict[str, Any]]]:
    """The lookup of reasons that goes with a reading just given, or None when it was none."""
    args = dict(focus.get("arguments") or {})
    tool = focus.get("tool")
    if tool in ("read_now", "read_period", "read_over_time", "compare_with_usual"):
        kept = {k: args[k] for k in ("place", "quantity", "start", "end") if args.get(k)}
        return ("what_else_changed", kept) if {"place", "quantity"} <= set(kept) else None
    sides = [s for s in args.get("sides") or [] if isinstance(s, dict)]
    if tool == "compare" and len(sides) == 2 and args.get("quantity"):
        one, other = sides
        if one.get("place") == other.get("place") and all(
            s.get("start") and s.get("end") for s in sides
        ):
            return "what_else_changed", {
                "place": one["place"],
                "quantity": args["quantity"],
                "start": one["start"],
                "end": one["end"],
                "compare_start": other["start"],
                "compare_end": other["end"],
            }
    return None
