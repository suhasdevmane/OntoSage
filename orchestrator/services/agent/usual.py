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
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import catalogue as cat
from . import closures, judgement, metered, opening, suitable

_NAMES = [d.lower() for d in calendar.day_name]
#: How many days of each kind are read, and how far back they are looked for.
_HOW_MANY = {"one weekday": 4, "weekdays": 5, "weekends": 4, "every day": 7}
_BACK_DAYS = 70
_CLOCK_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?")


def _which(days: str) -> Tuple[str, List[int]]:
    """(the kind of day, its weekdays) that a phrase like "a normal Wednesday" names."""
    said = str(days or "").lower()
    named = [i for i, name in enumerate(_NAMES) if name in said]
    if len(named) == 1:
        return "one weekday", named
    if named and named != [0, 1, 2, 3, 4]:
        return "several weekdays", named
    if re.search(r"week-?ends?", said):
        return "weekends", [5, 6]
    if named or re.search(r"week-?days?|working|work\s*days?|term", said):
        return "weekdays", [0, 1, 2, 3, 4]
    return "every day", list(range(7))


def _called(kind: str, weekdays: Sequence[int]) -> str:
    """The days that are read, by name: figures of Saturdays were given as those of Sundays."""
    named = kind in ("one weekday", "several weekdays")
    return ", ".join(f"{_NAMES[i].title()}s" for i in weekdays) if named else kind


def _clock(text: str, otherwise: str) -> str:
    found = _CLOCK_RE.search(str(text or ""))
    if not found or int(found.group(1)) > 24:
        return otherwise
    hour, minute = int(found.group(1)), int(found.group(2) or 0)
    return "23:59" if hour == 24 else f"{hour:02d}:{minute:02d}"


async def _spans(
    tools: Any, days: str, from_time: str, to_time: str, up_to: Optional[datetime] = None
) -> Tuple[str, List[Tuple[str, str]], List[str]]:
    """(the kind of day, [(start, end) in local time, newest first], days passed over)."""
    kind, weekdays = _which(days)
    begins, ends = _clock(from_time, "00:00"), _clock(to_time, "23:59")
    if from_time and begins == ends:
        # "How much is it at ten?" is of that hour, and not of the day until ten the next morning.
        ends = f"{(int(begins[:2]) + 1) % 24:02d}{begins[2:]}"
    overnight = ends <= begins
    now = datetime.strptime(tools._to_local(up_to or tools._now())[:16], "%Y-%m-%d %H:%M")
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
        if len(out) == _HOW_MANY.get(kind, max(4, len(weekdays))):
            break
    return _called(kind, weekdays), out, passed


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
#: A day like any other, in a building that is shut on some.
_A_USUAL_DAY_RE = re.compile(
    r"\b(?:typical|normal|usual|ordinary|average|regular|busy)\s+day\b", re.IGNORECASE
)
#: Words for places that are set beside each other. A question with none is of the whole.
_AMONG_PLACES_RE = re.compile(
    r"\b(?:which|where\w*|rooms?|floors?|levels?|spaces?|areas?|places?|zones?|labs?|laborator\w+|"
    r"offices?|suites?|kitchens?|cafes?|librar\w+|lobb\w+|halls?|theatres?|theaters?|"
    r"busiest|quietest|warmest|coldest|hottest|coolest|stuffiest|noisiest|brightest|darkest|"
    r"anywhere|somewhere)\b",
    re.IGNORECASE,
)
_A_DAY_NEAR_RE = re.compile(
    r"\b(?:today|tonight|tomorrow|yesterday|this\s+(?:morning|afternoon|evening)|now)\b",
    re.IGNORECASE,
)
_SETS_BESIDE_RE = re.compile(
    r"\b(?:than|compare[ds]?|versus|vs|other|rest|same|differ\w*)\b", re.IGNORECASE
)
_BY_DAY_RE = re.compile(
    r"\b(?:during\s+the\s+day|(?:in|during)\s+(?:the\s+)?day-?time|(?:working|office|opening|"
    r"business)\s+hours|(?:while|when)\s+(?:we|it|they|the\s+building)(?:'re|'s|\s+are|\s+is)\s+open)\b",
    re.IGNORECASE,
)


#: The hours meant by a part of the day, as a question names it.
_PART_HOURS = (
    (r"mid-?day|noon", ("12:00", "13:00")),
    (r"lunch\s*-?(?:time|break|hours?)|(?:at|over|during)\s+lunch", ("12:00", "14:00")),
    (
        r"(?:in|during|of|on|every|each)\s+(?:the\s+|an?\s+)?(?:\w+\s+)?mornings?",
        ("08:00", "12:00"),
    ),
    (
        r"(?:in|during|of|on|every|each)\s+(?:the\s+|an?\s+)?(?:\w+\s+)?afternoons?",
        ("13:00", "17:00"),
    ),
    (
        r"(?:in|during|of|on|every|each)\s+(?:the\s+|an?\s+)?(?:\w+\s+)?evenings?",
        ("18:00", "22:00"),
    ),
    (r"at\s+night(?:s|-?\s?time)?|over-?\s?night|during\s+the\s+night", ("22:00", "06:00")),
)


def _part_of_the_day(question: str) -> Tuple[str, ...]:
    """The hours of the one part of the day a question names, or () for none or several."""
    met = [
        hours
        for said, hours in _PART_HOURS
        if re.search(rf"\b(?:{said})\b", question or "", re.IGNORECASE)
    ]
    return met[0] if len(met) == 1 and not _SETS_BESIDE_TIMES_RE.search(question) else ()


#: "Is it warmer in the morning than at night?", "when in the afternoon is it ...?"
_SETS_BESIDE_TIMES_RE = re.compile(r"\bthan\b|\bwhen\b|\bwhat\s+time\b", re.IGNORECASE)


def _open_then(week: opening.Week, begins: str, ends: str) -> List[int]:
    """The weekdays on which a building is open for most of these hours."""
    a, b = (int(t[:2]) * 60 + int(t[3:]) for t in (begins, ends))
    if a >= b:
        return []
    inside = {
        d: sum(max(0, min(b, last) - max(a, first)) for first, last in spans)
        for d, spans in week.items()
    }
    return [d for d, minutes in sorted(inside.items()) if minutes > (b - a) * 2 / 3]


async def _when_meant(tools: Any, days: str, from_time: str, to_time: str) -> Tuple[str, str, str]:
    """(days, from, to) as the question means them, whatever the model made of it.

    "At night", asked on a Saturday, was looked up for weekend nights. "A normal Sunday" was looked
    up for weekends. "At lunchtime" was averaged with the two days a week the place is shut.
    """
    asked = str(tools.question or "")
    here = [n for n in _NAMES if re.search(rf"\b{n}s?\b", asked, re.IGNORECASE)]
    if not tools.alone and len(here) == 1 and here[0] not in str(days).lower():
        # "And how does the worst one look on a normal Thursday?" was read for all weekdays.
        if not _SETS_BESIDE_RE.search(asked):
            days = here[0]
    if not (tools.alone and asked):
        # "How much is it then?", after the hour of the day with the highest demand, was looked up
        # for Sundays because it was asked on one: 36 kW in place of 106.
        said = asked and (asked, getattr(tools, "in_full", ""), getattr(tools, "asked_before", ""))
        if (
            said
            and any(n in str(days).lower() for n in _NAMES)
            and not any(
                _NAMES_DAYS_RE.search(s or "") or _A_DAY_NEAR_RE.search(s or "") for s in said
            )
        ):
            return "every day", from_time, to_time
        return days, from_time, to_time
    named = [n for n in _NAMES if re.search(rf"\b{n}s?\b", asked, re.IGNORECASE)]
    if named:
        # Two that are compared have a call each.
        own = any(n in str(days).lower() for n in named) or _SETS_BESIDE_RE.search(asked)
        return (days if own else " ".join(named)), from_time, to_time
    week = (await opening.of_the_building(tools)).week
    if week and not from_time and not to_time and _BY_DAY_RE.search(asked):
        spans = [s for d in range(7) for s in week[d]]
        usual_span = max(sorted(set(spans)), key=spans.count)
        from_time, to_time = (opening._clock(m) if m < 24 * 60 else "23:59" for m in usual_span)
    if not from_time and not to_time:
        # "At midday on weekdays" came with no hours: 546 ppm of all day was given as noon's 742.
        part = _part_of_the_day(asked)
        if part:
            from_time, to_time = part
    if _NAMES_DAYS_RE.search(asked):
        return days, from_time, to_time
    begins, ends = _clock(from_time, ""), _clock(to_time, "")
    if not begins or not ends:
        if week and _A_USUAL_DAY_RE.search(asked):
            # "How many people come in on a typical day?" had the shut Sunday among its days: 31.
            spans = [s for d in range(7) for s in week[d]]
            most = max(sorted(set(spans)), key=spans.count)
            then = _open_then(week, *(opening._clock(min(m, 24 * 60 - 1)) for m in most))
            if then and len(then) < 7:
                return " ".join(_NAMES[d] for d in then), from_time, to_time
        return "every day", from_time, to_time
    if week:
        then = _open_then(week, begins, ends)
        # "Weekdays" for a lunch in a building that opens on Saturday morning is a good reading.
        then = [d for d in then if d in _which(days)[1]] or then
        return " ".join(_NAMES[d] for d in then) or "every day", from_time, to_time
    by_day = "06:00" <= begins < ends <= "20:00"
    return (days if by_day else "every day"), from_time, to_time


async def _meant(tools: Any, place: str, of: str, kind: str) -> Tuple[str, str, str, Any]:
    """(place, of, kind, the floor whose rooms are compared or None), put right.

    "Which computer labs have the most people on a normal Wednesday?" came as the building AND a
    kind of room; the building's 821 people were given as those of its computer labs.
    """
    of = str(of or "").strip()
    if of and not re.match(r"(?:rooms?|floors?|places?|spaces?)$", of, re.IGNORECASE):
        kind, of = kind or of, "rooms"
    if re.match(r"(?:rooms?|floors?|places?|spaces?)$", str(kind or ""), re.IGNORECASE):
        of, kind = of or kind, ""
    if not place or not (of or kind):
        return place, of, kind, None
    _, match, _ = await tools._place(place)
    main = match.main if match is not None else None
    if main is None or main.kind == "building":
        return "", of, kind, None
    if main.kind == "floor" and not of.lower().startswith("floor"):
        return "", of, kind, main.floor
    return place, of, kind, None


#: Readings older than this are not those of a sensor that was late with its last one.
_ENDED = timedelta(days=2)


async def look(tools: Any, quantity: str, *asked: Any) -> Dict[str, Any]:
    """What is usual, read from the last days that have readings when the recent ones have none.

    "When does this building use the most power?" was "not recorded", with a year of it stored
    until the meter stopped in August (BUG-2410). A building may also be given with old data only.
    """
    from orchestrator.services.agent import toolbox as tb

    got = await _look(tools, quantity, *asked)
    if got.get("status") not in (tb.NO_ROWS, tb.NOTHING_MATCHED):
        return got
    last = got.get("last_reading_before_it")
    if not last and got.get("status") == tb.NO_ROWS:
        whole = (await tools._measure("the building", quantity, None)).result()
        last = whole.get("last_reading_before_it")
    ended = tools._to_utc(str(last)) if last else None
    if ended is None or tools._now() - ended < _ENDED:
        return got
    then = await _look(tools, quantity, *asked, up_to=ended)
    if then.get("status") != tb.OK:
        return got
    day = str(last)[:10]
    return {
        "status": tb.OK,
        "nothing_stored_since": str(last)[:16],
        "say_first": f"no reading of {quantity} is stored after {day}: these are the figures of the last "
        f"days before that, and not of now. Say so, with the date",
        **{k: v for k, v in then.items() if k != "status"},
        "_goes_with": {
            "unless": rf"{day}|{_day_in_words(day)}",
            "text": f"No reading of {quantity} has been stored since {day}, so these are the figures "
            "from before that day."
            + (
                f" {then['_goes_with']['text']}"
                if then.get("only_metered_on") and then.get("_goes_with")
                else ""
            ),
        },
    }


def _day_in_words(day: str) -> str:
    """A pattern for the ways an answer writes a day: "5 August", "August 5"."""
    at = datetime.strptime(day, "%Y-%m-%d")
    month = f"{at:%b}(?:{at.strftime('%B')[3:]})?"
    return rf"\b{at.day}(?:st|nd|rd|th)?\s+(?:of\s+)?{month}|{month}\s+{at.day}\b"


async def _look(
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
    up_to: Optional[datetime] = None,
) -> Dict[str, Any]:
    """The usual figure of a place, with its hours, or the rooms or floors in order of it."""
    from orchestrator.services.agent import question_notes
    from orchestrator.services.agent import toolbox as tb

    said = (days, from_time, to_time)
    if tb._ON_OR_OFF_RE.search(quantity or "") and not from_time:
        pass  # "does the fan run at night?": the hours it runs are what is asked for
    else:
        days, from_time, to_time = await _when_meant(tools, days, from_time, to_time)
    place, of, kind, floor = await _meant(tools, place, of, kind)
    if not (place or of or kind) and question_notes.asks_which_hour(tools.question):
        # "When does the building use the least power?" was answered with the floor that uses it.
        place = "the building"
    elif (
        tools.question
        and not (place or of or kind)
        and not _AMONG_PLACES_RE.search(f"{tools.question} {getattr(tools, 'in_full', '')}")
    ):
        # "How many people come in on a typical day?" was given room by room, 3.4 to a room.
        place = "the building"
    sort, spans, passed = await _spans(tools, days, from_time, to_time, up_to)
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
    if (days, from_time, to_time) != said:
        # "Is that above the limit?", asked next, is of the days and hours that were read.
        result["_also_asked"] = {"days": days, "from_time": from_time, "to_time": to_time}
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
    reads = await tools.by_the_meters([place] * len(windows), windows, quantity, "average", reads)
    by_meter = any((r.detail or {}).get("read_as") == tb.BY_THE_METERS for r in reads)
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
    amounts = [r.used for _, r in good]
    of_a_rate = not first.is_total and all(u is not None and u.covered >= 0.9 for u in amounts)
    # "At what time is it highest?" and "how much is it at ten?" are of the rate: 106 kW was given
    # as 106 kWh, beside the day's own kilowatt hours.
    a_moment = question_notes.asks_which_hour(tools.question) or all(
        b - a <= timedelta(hours=1, minutes=1) for a, b in windows
    )
    if of_a_rate and metered.wants_the_amount(quantity) and not a_moment:
        result["average_rate"] = f"{tb._figure(statistics.fmean(values))} {first.unit}"
        values = [u.amount for u in amounts]
        result.update(place=first.place, unit=amounts[0].unit, **_over_days(values))
        result["figure_is"] = "the amount used in each day's hours, added up"
        result["usual_by_hour_is_in"] = first.unit
    else:
        result.update(place=first.place, unit=first.unit, **_over_days(values))
        result["figure_is"] = "the total of each day's hours" if first.is_total else "an average"
    if added:
        result["figure_is"] = (
            "people counted at one time, all rooms added up, averaged over the day"
        )
    elif (first.detail or {}).get("read_as"):
        result["read_as"] = first.detail["read_as"]
        result.update(tb.few_rooms_speak(first, float(result["usual"])))
        if first.detail.get("only_metered_on"):
            goes = {k: v for k, v in first.detail["_goes_with"].items() if k != "figure"}
            result.update(only_metered_on=first.detail["only_metered_on"], _goes_with=goes)
    result["each_day"] = [
        {
            "day": s[0][:10],
            "weekday": f"{datetime.fromisoformat(s[0][:10]):%A}",
            "value": tb._figure(v),
        }
        for (s, _), v in zip(good, values)
    ]
    result["_series"] = sorted({s for _, r in good for s in (r.detail or {}).get("_series", [])})
    hours = await asyncio.gather(
        # What a meter counts in an hour, in kWh, is its average power in that hour, in kW.
        *(
            tools.read_over_time(place, "energy" if by_meter else quantity, a, b, "hour")
            for a, b in spans
        )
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
        if added and result["hours"] == "00:00 to 23:59":
            # 43 on average, night included, of a building that 110 people are in by ten. Told so in
            # a note beside "usual", the answer was still the average (BUG-2348).
            most = usual[result["highest_hour"]]
            if re.search(r"\baverage\b", str(tools.question or ""), re.IGNORECASE):
                result["average_over_the_24_hours"] = result["usual"]
            result["usual"] = round(most)
            result["figure_is"] = (
                f"people here at one time at the busiest hour, {result['highest_hour']}"
            )
            for of_the_average in ("lowest_day", "highest_day", "each_day"):
                result.pop(of_the_average, None)
            result["asked_for"] = (
                f"how many are here on such a day is told by the busiest hour: about {round(most)} "
                f"at one time, around {result['highest_hour']}. "
                "These are people counted at one time, and not how many came in"
            )
        result["lowest_hour"] = min(usual, key=lambda h: usual[h])
        if question_notes.asks_which_hour(tools.question):
            # "When does the building use the least power?" came out as the lowest of seven days.
            for of_days in ("lowest_day", "highest_day", "each_day"):
                result.pop(of_days, None)
            result["asked_for"] = (
                "a time of day: answer with highest_hour or lowest_hour and its figure in "
                "usual_by_hour"
            )
    held = _held_against((first.detail or {}).get("recommended_range"), result)
    if (first.detail or {}).get("hours_on") is not None:
        return _in_hours_on(result, usual, [r.detail.get("hours_on") for _, r in good])
    return {**result, "recommended_range": held} if held else result


def _held_against(held: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    """A recommended range, with where the usual figure and its highest and lowest day lie.

    The verdicts beside it were those of the newest day alone: a suite at 1,015 ppm on every
    working day was "inside it", by its Saturday (BUG-2320).
    """
    if not isinstance(held, dict):
        return {}
    figures = {k: result.get(k) for k in ("usual", "highest_day", "lowest_day")}
    figures = {k: float(v) for k, v in figures.items() if isinstance(v, (int, float))}
    if any(k.startswith("up_to_for_") for k in held):
        return judgement.recommended("noise", str(held.get("unit")), figures) or {}
    out = {k: v for k, v in held.items() if not k.endswith("_is")}
    low, high = held.get("from"), held.get("to")
    for name, value in figures.items():
        above, below = high is not None and value > high, low is not None and value < low
        out[f"{name}_is"] = "above it" if above else "below it" if below else "inside it"
    return out


def _in_hours_on(
    result: Dict[str, Any], by_hour: Dict[str, Any], hours: Sequence[Any]
) -> Dict[str, Any]:
    """What is usual of a state of 0 and 1: how long it is on, and between which hours.

    "Does the fan run at night?" was answered from the manual, with its status stored every ten
    minutes; the lookup gave "usual 0.5" and an hour's "0.86" (BUG-2321).
    """
    out = {
        k: v
        for k, v in result.items()
        if k not in ("usual", "lowest_day", "highest_day", "unit", "figure_is", "asked_for")
    }
    each = [round(float(h), 1) for h in hours if h is not None]
    for row, on in zip(out.get("each_day") or [], each):
        row.pop("value", None)
        row["hours_on"] = on
    if each:
        out["usually_on_for_hours"] = round(statistics.fmean(each), 1)
        off = [r["weekday"] for r in out.get("each_day") or [] if r.get("hours_on") == 0]
        if off:
            out["not_on_at_all_on"] = off
    if len(by_hour) >= 3:
        # An hour is one it runs in when it does so on half of the days it runs at all.
        most = max(by_hour.values())
        spans: List[List[int]] = []
        for hour in (int(h[:2]) for h, v in sorted(by_hour.items()) if most and v >= most / 2):
            if spans and spans[-1][1] == hour:
                spans[-1][1] = hour + 1
            else:
                spans.append([hour, hour + 1])
        out["usually_on_between"] = [f"{a:02d}:00 and {b:02d}:00" for a, b in spans]
        out["hours_it_is_usually_off"] = [h for h, v in sorted(by_hour.items()) if not v]
    for key in ("usual_by_hour", "highest_hour", "lowest_hour", "usual_by_hour_is_in"):
        out.pop(key, None)
    out["read_this"] = "from its stored on and off readings: say when it runs, and on which days"
    return out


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
    # Two floors of four came back, and "the warmest floor" was said of them all (BUG-2389).
    for of_a_day in ("floors_without_a_figure", "say_this_too"):
        said = good[0].get(of_a_day)
        if said:
            result[of_a_day] = said
    few = {
        str(r["floor"]): re.match(r"\d+", str(r.get("read_from")))
        for r in good[0]["floors"]
        if r.get("rooms_with_a_sensor_and_no_reading")
    }
    named = [f"{f} from {n.group(0)}" for f, n in few.items() if n]
    if named:
        result["_goes_with"] = {
            "unless": r"\b(?:one|two|three|\d+)\s+rooms?\b|\bfew\s+rooms\b|\bmost\s+rooms\b",
            "text": f"Few rooms had readings then ({', '.join(named)}), so a floor's figure may not "
            "be the whole floor's.",
        }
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
    # "Is that above the limit?", of the room that came first, had no limit beside it.
    ends = {f"usual_of_{r['room']}": float(r["usual"]) for r in kept[:3]}
    held = (judgement.recommended(str(getattr(s, "name", "")), good[0].unit, ends) for s in specs)
    limits = next((h for h in held if h), None)
    if limits and not any(suitable.for_machines(named[i]) for i in named):
        result["recommended_range"] = limits
    result["_series"] = sorted({s for r in good for s in r.stores})
    return result
