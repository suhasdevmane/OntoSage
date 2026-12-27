# -*- coding: utf-8 -*-
"""What a quantity normally is on a kind of day, worked out from the last few of them.

"Which labs are busiest on a normal Wednesday?" was answered from one Wednesday, the last before
Christmas, and "which floor uses the most electricity at night?" from the night before. One day is
not what is usual. Here the last few days of the kind are read, days on which the whole building
was closed are passed over, and the days that were read are named.
"""

from __future__ import annotations

import asyncio
import calendar
import re
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Sequence, Tuple

from . import catalogue as cat
from . import closures, metered, suitable

_NAMES = [d.lower() for d in calendar.day_name]
#: How many days of each kind are read, and how far back they are looked for.
_HOW_MANY = {"one weekday": 4, "weekdays": 5, "weekends": 4, "every day": 7}
_BACK_DAYS = 70
_CLOCK_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?")


def _which(days: str) -> Tuple[str, List[int]]:
    """(the kind of day, its weekdays) that a phrase like "a normal Wednesday" names."""
    said = str(days or "").lower()
    named = [i for i, name in enumerate(_NAMES) if name in said]
    if named:
        return "one weekday", named
    if re.search(r"week-?ends?", said):
        return "weekends", [5, 6]
    if re.search(r"week-?days?|working|work\s*days?|term", said):
        return "weekdays", [0, 1, 2, 3, 4]
    return "every day", list(range(7))


def _clock(text: str, otherwise: str) -> str:
    found = _CLOCK_RE.search(str(text or ""))
    if not found or int(found.group(1)) > 24:
        return otherwise
    hour, minute = int(found.group(1)), int(found.group(2) or 0)
    return "23:59" if hour == 24 else f"{hour:02d}:{minute:02d}"


async def _spans(
    tools: Any, days: str, from_time: str, to_time: str
) -> Tuple[str, List[Tuple[str, str]], List[str]]:
    """(the kind of day, [(start, end) in local time, newest first], days passed over)."""
    kind, weekdays = _which(days)
    begins, ends = _clock(from_time, "00:00"), _clock(to_time, "23:59")
    overnight = ends <= begins
    now = datetime.strptime(tools._to_local(tools._now())[:16], "%Y-%m-%d %H:%M")
    first = now - timedelta(days=_BACK_DAYS)
    shut = [
        c
        for c in await closures.between(tools, f"{first:%Y-%m-%d %H:%M}", f"{now:%Y-%m-%d %H:%M}")
        if c["_whole"]
    ]
    out: List[Tuple[str, str]] = []
    passed: List[str] = []
    for back in range(0, _BACK_DAYS):
        day = now - timedelta(days=back)
        if day.weekday() not in weekdays:
            continue
        start = f"{day:%Y-%m-%d} {begins}"
        end = f"{day + timedelta(days=int(overnight)):%Y-%m-%d} {ends}"
        if end > f"{now:%Y-%m-%d %H:%M}":
            continue
        if any(c["from"] < end and c["to"] > start for c in shut):
            passed.append(f"{day:%Y-%m-%d}")
            continue
        out.append((start, end))
        if len(out) == _HOW_MANY[kind]:
            break
    return kind, out, passed


def _days_read(result: Dict[str, Any], has: Sequence[bool]) -> None:
    """Name the days the figure rests on, and those that have no readings."""
    days = result["days"]
    result["days"] = [d for d, yes in zip(days, has) if yes]
    empty = [d for d, yes in zip(days, has) if not yes]
    if empty:
        result["days_without_readings_left_out"] = empty
    result["usual_is"] = result["usual_is"].replace("last few", f"last {len(result['days'])}")


def _over_days(values: Sequence[float]) -> Dict[str, Any]:
    from .toolbox import _figure

    return {
        "usual": _figure(statistics.fmean(values)),
        "lowest_day": _figure(min(values)),
        "highest_day": _figure(max(values)),
        "days_read": len(values),
    }


#: A question that names a kind of day, in the words ``_which`` reads.
_NAMES_DAYS_RE = re.compile(
    r"\b(?:week-?(?:end|day)s?|working|work\s*days?|term|" + "|".join(_NAMES) + r")s?\b", re.I
)


async def _meant(
    tools: Any, days: str, place: str, of: str, kind: str
) -> Tuple[str, str, str, str, Any]:
    """(days, place, of, kind, the floor whose rooms are compared or None), put right.

    "Which computer labs have the most people on a normal Wednesday?" came as the building AND a
    kind of room; the building's 821 people were given as those of its computer labs. And "at
    night", asked on a Saturday, was looked up for weekend nights.
    """
    asked = str(tools.question or "")
    if tools.alone and asked and not _NAMES_DAYS_RE.search(asked):
        days = "every day"
    of = str(of or "").strip()
    if of and not re.match(r"(?:rooms?|floors?|places?|spaces?)$", of, re.IGNORECASE):
        kind, of = kind or of, "rooms"
    if re.match(r"(?:rooms?|floors?|places?|spaces?)$", str(kind or ""), re.IGNORECASE):
        of, kind = of or kind, ""
    if not place or not (of or kind):
        return days, place, of, kind, None
    _, match, _ = await tools._place(place)
    main = match.main if match is not None else None
    if main is None or main.kind == "building":
        return days, "", of, kind, None
    if main.kind == "floor" and not of.lower().startswith("floor"):
        return days, "", of, kind, main.floor
    return days, place, of, kind, None


async def look(
    tools: Any,
    quantity: str,
    days: str = "every day",
    from_time: str = "",
    to_time: str = "",
    place: str = "",
    of: str = "",
    kind: str = "",
    lowest: bool = False,
    top: int = 5,
) -> Dict[str, Any]:
    """The usual figure of a place, with its hours, or the rooms or floors in order of it."""
    from orchestrator.services.agent import question_notes
    from orchestrator.services.agent import toolbox as tb

    days, place, of, kind, floor = await _meant(tools, days, place, of, kind)
    if not (place or of or kind) and question_notes.asks_which_hour(tools.question):
        # "When does the building use the least power?" was answered with the floor that uses it.
        place = "the building"
    sort, spans, passed = await _spans(tools, days, from_time, to_time)
    windows = [tools._window(a, b) for a, b in spans]
    windows = [w for w in windows if isinstance(w, tuple)]
    if not windows:
        return {"status": tb.NO_ROWS, "note": f"no {days or 'day'} in the last {_BACK_DAYS} days"}
    result: Dict[str, Any] = {
        "status": tb.OK,
        "quantity": quantity,
        "usual_is": f"the average over the last few such days ({sort})",
        "days": [a[:10] for a, _ in spans],
        "hours": f"{spans[0][0][11:]} to {spans[0][1][11:]}",
    }
    if passed:
        result["days_passed_over_because_the_building_was_closed"] = passed[:10]
    if place:
        return await _of_a_place(tools, result, place, quantity, spans, windows)
    if str(of).lower().startswith("floor"):
        return await _of_floors(tools, result, quantity, windows, lowest)
    ranked = await _of_rooms(tools, dict(result), quantity, windows, kind, lowest, top, floor)
    if ranked.get("status") == tb.NOTHING_MATCHED and not (kind or of) and floor is None:
        # "What do we use on a usual Sunday?": the meter is the building's and no room's.
        whole = await _of_a_place(tools, result, "the building", quantity, spans, windows)
        return whole if whole.get("status") == tb.OK else ranked
    return ranked


async def _of_a_place(
    tools: Any,
    result: Dict[str, Any],
    place: str,
    quantity: str,
    spans: Sequence[Tuple[str, str]],
    windows: Sequence[Any],
) -> Dict[str, Any]:
    from orchestrator.services.agent import question_notes
    from orchestrator.services.agent import toolbox as tb

    reads = await asyncio.gather(*(tools._measure(place, quantity, w, "average") for w in windows))
    stop = next((r for r in reads if r.status == tb.NOT_PERMITTED), None)
    if stop:
        return stop.result()
    # Half a day's readings make half a day's total.
    has = [
        r.value is not None and not (r.is_total and r.used and r.used.covered < 0.9) for r in reads
    ]
    good = [(span, r) for span, r, yes in zip(spans, reads, has) if yes]
    if not good:
        return reads[0].result()
    _days_read(result, has)
    first = good[0][1]
    # The people of a building are the rooms' added up; 3.5 is how many are in one of them.
    added = all((r.detail or {}).get("total_people") is not None for _, r in good)
    values = [r.detail["total_people"] if added else r.value for _, r in good]
    result.update(place=first.place, unit=first.unit, **_over_days(values))
    result["figure_is"] = "the total of each day's hours" if first.is_total else "an average"
    if added:
        result["figure_is"] = (
            "people counted at one time, all rooms added up, averaged over the day"
        )
    elif (first.detail or {}).get("read_as"):
        result["read_as"] = first.detail["read_as"]
    result["each_day"] = [
        {"day": s[0][:10], "value": tb._figure(v)} for (s, _), v in zip(good, values)
    ]
    result["_series"] = sorted({s for _, r in good for s in (r.detail or {}).get("_series", [])})
    hours = await asyncio.gather(
        *(tools.read_over_time(place, quantity, a, b, "hour") for a, b in spans)
    )
    by_hour: Dict[str, List[float]] = defaultdict(list)
    for one in hours:
        for row in one.get("slices") or []:
            value = row.get("average", row.get("total"))
            if value is not None:
                many = float(row.get("rooms") or 1) if added else 1.0
                by_hour[str(row["when"])[11:16]].append(float(value) * many)
    usual = {h: tb._figure(statistics.fmean(v)) for h, v in sorted(by_hour.items())}
    if len(usual) >= 3:
        result["usual_by_hour"] = usual
        result["highest_hour"] = max(usual, key=lambda h: usual[h])
        result["lowest_hour"] = min(usual, key=lambda h: usual[h])
        if question_notes.asks_which_hour(tools.question):
            # "When does the building use the least power?" came out as the lowest of seven days.
            for of_days in ("lowest_day", "highest_day", "each_day"):
                result.pop(of_days, None)
            result["asked_for"] = (
                "a time of day: answer with highest_hour or lowest_hour and its figure in "
                "usual_by_hour"
            )
    held = (first.detail or {}).get("recommended_range")
    return {**result, "recommended_range": held} if held else result


async def _of_floors(
    tools: Any, result: Dict[str, Any], quantity: str, windows: Sequence[Any], lowest: bool
) -> Dict[str, Any]:
    from orchestrator.services.agent import toolbox as tb

    book = await tools._map()
    ranked = await asyncio.gather(
        *(tools._rank_floors(book, quantity, w, "average", lowest) for w in windows)
    )
    good = [r for r in ranked if r.get("status") == tb.OK]
    if not good:
        return ranked[0]
    _days_read(result, [r.get("status") == tb.OK for r in ranked])
    by_floor: Dict[str, List[float]] = defaultdict(list)
    for one in good:
        for row in one["floors"]:
            covers = re.match(r"(\d+)%", str(row.get("total_covers") or "100%"))
            if covers and int(covers.group(1)) >= 90:
                by_floor[row["floor"]].append(float(row["value"]))
    rows = [{"floor": f, **_over_days(v)} for f, v in by_floor.items() if v]
    if not rows:
        return {"status": tb.NO_ROWS, "note": "none of those days has nearly all its readings"}
    rows.sort(key=lambda r: (r["usual"] if lowest else -r["usual"], r["floor"]))
    result.update(unit=good[0]["unit"], figure_is=f"the {good[0]['statistic']} of each day's hours")
    result["floors"] = [{"rank": i + 1, **r} for i, r in enumerate(rows)]
    result["_series"] = sorted({s for r in good for s in r.get("_series", [])})
    return result


async def _of_rooms(
    tools: Any,
    result: Dict[str, Any],
    quantity: str,
    windows: Sequence[Any],
    kind: str,
    lowest: bool,
    top: int,
    floor: Any = None,
) -> Dict[str, Any]:
    from orchestrator.services.agent import toolbox as tb

    book = await tools._map()
    rooms: Sequence[cat.Place] = book.rooms_on(floor)
    if kind:
        listed = {} if suitable.of_kind(rooms, kind) else await tools._rooms_listed_as(kind)
        rooms = suitable.of_kind(rooms, kind) or [r for r in rooms if r.iri in listed]
        if not rooms:
            return {"status": tb.NOTHING_MATCHED, "note": f"no room type here is called '{kind}'"}
        result["kind"] = kind
    specs = await tools._specs(quantity)
    reads = await asyncio.gather(
        *(tools._figures_by_room(book, rooms, specs, w, "average") for w in windows)
    )
    good = [r for r in reads if not isinstance(r, dict) and r.rows]
    if not good:
        refused = next((r for r in reads if isinstance(r, dict)), None)
        if refused:
            return refused
        if book.measuring(specs, "floor"):
            return await _of_floors(tools, result, quantity, windows, lowest)
        return {"status": tb.NOTHING_MATCHED, "note": f"no such room has readings of {quantity}"}
    _days_read(result, [not isinstance(r, dict) and bool(r.rows) for r in reads])
    by_room: Dict[str, List[float]] = defaultdict(list)
    named: Dict[str, cat.Place] = {}
    for one in good:
        for room, value, _over in one.rows:
            by_room[room.iri].append(value)
            named[room.iri] = room
    rows = [
        {"room": named[i].said, "name": named[i].label or named[i].said, "floor": named[i].floor,
         **_over_days(v)}
        for i, v in by_room.items()
    ]  # fmt: skip
    rows.sort(key=lambda r: (r["usual"] if lowest else -r["usual"], r["room"]))
    kept = rows[: max(1, min(int(top or 5), 25))]
    result.update(unit=good[0].unit, figure_is="the average of each day's hours")
    if metered.kind_of(good[0].unit) in metered.AMOUNTS:
        result["figure_is"] = "the average of one reading, not a day's total"
    result["order"] = "lowest first" if lowest else "highest first"
    result["rooms"] = [{"rank": i + 1, **r} for i, r in enumerate(kept)]
    result["rooms_compared"] = len(rows)
    if len(rows) > 1:
        result["average_of_all_these_rooms"] = tb._figure(
            statistics.fmean(r["usual"] for r in rows)
        )
    if len(rows) > len(kept):
        # "From 298 lux in the brightest rooms to 290 in the dimmest" was read off the five
        # brightest of forty-nine (BUG-2150).
        end = rows[-1]
        result["rooms_are"] = (
            f"only the {len(kept)} {'lowest' if lowest else 'highest'} of {len(rows)}; the others "
            f"go {'up' if lowest else 'down'} to {end['usual']} {good[0].unit or ''}".rstrip()
            + f" ({end['room']})"
        )
    result["_series"] = sorted({s for r in good for s in r.stores})
    return result
