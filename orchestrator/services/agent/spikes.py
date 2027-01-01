# -*- coding: utf-8 -*-
"""Sudden rises of a quantity: which places had one, when, how high, and whether it goes on.

"Are there any sudden spikes in noise?", "has water use jumped anywhere?" One question in seventy
of those collected for development asks this, and no lookup could answer it: the newest reading
says nothing of an hour ago, and a day's highest value is a spike only beside what the same hour
usually is (28 December 2026).

Each place is held against itself. An hour is a spike when it stands far above what that place
read at the same hour of the days before, and when it got there suddenly. "None" is an answer, and
is given with the largest rise there was. Nothing here names a building or a place in it.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import catalogue as cat
from . import metered, one_sentence, why_so

Lookup = Tuple[str, Dict[str, Any]]

#: The days before the period that say what an hour usually is, and how many must hold a reading.
_DAYS_BEFORE, _DAYS_NEEDED = 7, 3
#: How far above the usual a spike is: this many times the place's own spread, and this share.
_SPREADS, _SHARE = 5.0, 0.2
#: A smaller rise than this is nothing anybody would notice, however even the place usually is.
_LEAST = {"people": 3.0, "db": 5.0, "ppm": 100.0, "\u00b0c": 1.5, "%": 8.0}
_LONGEST_PERIOD = timedelta(days=8)
#: Eight days of 233 rooms took minutes to read. The period alone is read for all of them, and the
#: days before for the few that rose most: beside the others in the same hour, and by themselves.
_MOST_AGAINST_THE_OTHERS, _MOST_BY_THEMSELVES = 8, 4
_SHOWN = 6

_SPIKE = (
    r"spik(?:e|es|ed|ing)|surg(?:e|es|ed|ing)|sudden(?:ly)?|abrupt(?:ly)?|"
    r"(?:unexpected|unusual|abnormal|sharp|big|strange)\s+(?:\w+\s+){0,2}?"
    r"(?:increases?|rises?|jumps?|peaks?|bursts?|events?|changes?)|"
    r"(?:jumped|shot|gone|went)\s+up"
)
_SPIKE_RE = re.compile(rf"\b(?:{_SPIKE})\b", re.IGNORECASE)
#: Whether there are any, and not what one would mean, cause or set off.
_ARE_THERE_RE = one_sentence.compiled(
    r"^\W*(?:(?:so|and|but|hi|hello|please)\W+)*(?:(?:are|is|was|were)\s+(?:there|any|the|we|you)|"
    r"(?:have|has|had|did)|any|where|which|show|list|find|check|look\s+for|"
    r"do\s+(?:we|you)\s+(?:have|see)|do\s+(?:any\s+|the\s+)?(?:\w+\s+){0,2}sensors?\s+(?:show|report|see)|"
    r"(?:can|could)\s+(?:you|i|we)\s+(?:please\s+)?(?:see|tell|show|find|check|spot|look\s+for|"
    r"investigate))\b",
    re.IGNORECASE,
)
_ASKS_ELSE_RE = re.compile(
    r"\b(?:in\s+case(?:\s+of)?|in\s+the\s+event|backups?|plans?|if|why|how|protect\w*|causes?|caused|reasons?|due\s+to|because|happens?|would|should|"
    r"prevent\w*|reduce\w*|avoid\w*|automatic\w*|respond\w*|react\w*|alerts?|notif\w+|predict\w*|"
    r"forecast\w*|difference|compared|mean|handle\w*|lightning|location\s+to|sorted|peak\s+\w+s\b|"
    r"(?:is|was)\s+(?:the|a)\s+\w+)\b",
    re.IGNORECASE,
)
_OF = (
    ("electricity", r"energy|electric\w*|power|kwh|kw|consumption"),
    ("water", r"water"),
    ("gas", r"gas"),
    ("noise", r"nois\w+|sounds?|loud\w*|decibels?|acoustic\w*"),
    ("CO2", r"co2|co\u2082|carbon\s+dioxide"),
    ("volatile organic compounds", r"t?vocs?|volatile\s+organic\s+\w+"),
    ("PM2.5", r"pm\s?2\.?5|particulates?|particles?|dust"),
    ("temperature", r"temperatures?|heat"),
    ("humidity", r"humidity"),
    ("people", r"occupan\w+|people|footfall|crowds?"),
    ("light level", r"light(?:ing)?\s+levels?|illuminance|brightness"),
    ("vibration", r"vibrations?"),
    ("voltage", r"voltage"),
    ("frequency", r"frequency"),
)
_THE_AIR_RE = re.compile(r"\b(?:air\s+quality|pollut\w+|air)\b", re.IGNORECASE)
#: What goes down suddenly is another question, but for the air, which is worse when it "drops".
_DOWN_RE = re.compile(r"\b(?:drops?|dropped|falls?|fell|dips?|dipped|decreas\w+)\b", re.IGNORECASE)
_UP_RE = re.compile(r"\b(?:spik\w+|surg\w+|increas\w+|ris\w+|jump\w*|peaks?)\b", re.IGNORECASE)
#: "In this room", "here": which one is asked first, and nothing is read before.
THIS_ONE_RE = re.compile(
    r"\b(?:here|(?:this|my|our)\s+(?:\w+\s+)?(?:room|floor|office|area|part|zone|space|lab\w*|level))\b",
    re.IGNORECASE,
)
_MOST_QUANTITIES = 3

CONTEXT = (
    "This asks for sudden rises. Say from 'spikes' whether there was one, where, when, how high and "
    "what is usual there at that hour, and whether it goes on now ('goes_on'). With none, say that "
    "there was none in the period and give the largest rise. The highest reading alone is no spike, "
    "and what caused one is not recorded unless a result says so."
)


def of_what(question: str) -> List[str]:
    """The quantities whose sudden rises a question asks for; [] when it does not ask that."""
    asked = question or ""
    if not _SPIKE_RE.search(asked) or not _ARE_THERE_RE.search(asked):
        return []
    if _ASKS_ELSE_RE.search(asked):
        return []
    named = [q for q, words in _OF if re.search(rf"\b(?:{words})\b", asked, re.IGNORECASE)]
    of_the_air = not named and bool(_THE_AIR_RE.search(asked))
    if _DOWN_RE.search(asked) and not _UP_RE.search(asked) and not of_the_air:
        return []
    if of_the_air:
        named = ["CO2", "volatile organic compounds", "PM2.5"]
    return named[:_MOST_QUANTITIES]


def lookups(question: str, place: str, now: datetime) -> List[Lookup]:
    """What is read for such a question, or nothing."""
    of = of_what(question)
    if not of or (place == "the building" and THIS_ONE_RE.search(question)):
        return []
    when = why_so.period_of(question, now)
    return [("find_spikes", {"quantity": q, "place": place, **when}) for q in of]


def context(question: str) -> str:
    """How such a question is answered, or ""."""
    return CONTEXT if of_what(question) else ""


def _spread(values: Sequence[float]) -> float:
    """How far values usually lie from nothing, without the few that lie far off."""
    return 1.4826 * statistics.median([abs(v) for v in values]) if values else 0.0


def rises(
    hours: Dict[int, float], first: int, last: int, least: float = 0.0
) -> Tuple[List[Dict[str, float]], Optional[Dict[str, float]]]:
    """(the spikes, the largest rise above the usual) of one place's hours from ``first`` on.

    ``hours`` holds a figure for each hour, counted from a start ``_DAYS_BEFORE`` days earlier.
    """
    usual: Dict[int, float] = {}
    for at in hours:
        same = [
            hours[at - 24 * k]
            for k in range(1, _DAYS_BEFORE + 1)
            if at - 24 * k in hours and at - 24 * k < first
        ]
        if at >= first and len(same) >= _DAYS_NEEDED:
            usual[at] = statistics.median(same)
    by_clock: Dict[int, List[float]] = {}
    for at, value in hours.items():
        if at < first:
            by_clock.setdefault(at % 24, []).append(value)
    off = [v - statistics.median(same) for same in by_clock.values() for v in same if len(same) > 1]
    usually_off = _spread(off)
    excess = {at: hours[at] - usual[at] for at in usual}
    for at in (first - 1, first - 2):
        if at in hours and len(by_clock.get(at % 24, [])) >= _DAYS_NEEDED:
            excess[at] = hours[at] - statistics.median(by_clock[at % 24])
    found: List[Dict[str, float]] = []
    largest: Optional[Dict[str, float]] = None
    for at in sorted(usual):
        above = hours[at] - usual[at]
        one = {"from": at, "to": at, "value": hours[at], "usual": usual[at], "above": above}
        if above > 0 and (largest is None or above > largest["above"]):
            largest = one
        if above <= max(_SPREADS * usually_off, _SHARE * abs(usual[at]), least):
            continue
        if found and found[-1]["to"] == at - 1:  # the same one, still going on
            before = found[-1]
            before["to"] = at
            if above > before["above"]:
                before.update(value=hours[at], usual=usual[at], above=above, at=at)
            continue
        # Beside the usual, and not as a figure: at eight every room is louder than at six.
        earlier = [excess[at - k] for k in (1, 2) if at - k in excess]
        if earlier and above - min(earlier) < above / 2:
            continue  # it crept up over the day: high, and not sudden
        found.append({**one, "at": at, "spreads": above / usually_off if usually_off else 0.0})
    return found, largest


def jumped(places: Dict[Any, Dict[int, float]]) -> List[Any]:
    """The places whose figure rose most from one hour to the next, for a second look.

    Every room gets louder at nine. What a place rose more than the others did in the same hour
    is its own; a rise all of them had is found by the places that rose most in all.
    """
    steps = {
        key: {at: v - hours[at - 1] for at, v in hours.items() if at - 1 in hours}
        for key, hours in places.items()
    }
    of_all: Dict[int, List[float]] = {}
    for own in steps.values():
        for at, step in own.items():
            of_all.setdefault(at, []).append(step)
    common = {at: statistics.median(some) for at, some in of_all.items()}
    most = {key: max(own.values()) for key, own in steps.items() if own}
    beside = {
        key: max(s - common[at] for at, s in own.items()) for key, own in steps.items() if own
    }
    first = sorted(beside, key=lambda k: -beside[k])[:_MOST_AGAINST_THE_OTHERS]
    rest = [k for k in sorted(most, key=lambda k: -most[k]) if k not in first]
    return first + rest[:_MOST_BY_THEMSELVES]


def _points(tools: Any, book: cat.Catalogue, match: cat.Match, specs: Sequence[Any]) -> List[Any]:
    """(the place, its sensor) for each place that is held against itself."""
    out = []
    main = match.main
    if main is not None and main.kind in ("building", "floor"):
        # What is metered has a meter on each floor; the few rooms with one of their own come after.
        for f in book.floors():
            at = cat.Match(cat.FOUND, f.said, [f])
            if main.kind == "floor" and f.floor != main.floor:
                continue
            picks = book.choose(at, specs) or book.choose_attached(at, specs)
            if picks and metered.kind_of(tools._unit(picks[0].point, specs)):
                out.append((f.said, f.floor, picks[0].point))
    if not out:
        for room in tools._rooms_of(book, match):
            picks = book.choose(cat.Match(cat.FOUND, room.said, [room]), specs)
            if picks:
                out.append((room.said, room.floor, picks[0].point))
    if not out:
        picks = book.choose(match, specs) or book.choose_attached(match, specs)
        out = [(match.said, getattr(main, "floor", None), c.point) for c in picks[:1]]
    if not out and main is not None and main.kind == "building":
        only = book.measuring(specs)
        for place in only[:20]:
            picks = book.choose(cat.Match(cat.FOUND, place.said, [place]), specs)
            if picks:
                out.append((place.said, place.floor, picks[0].point))
    return out


async def look(
    tools: Any, quantity: str, place: str = "the building", start: str = "", end: str = ""
) -> Dict[str, Any]:
    """The sudden rises of a quantity in a place, or in each room or floor of it."""
    from . import toolbox as tb

    now = tools._now()
    window = (now - timedelta(hours=24), now)
    if start or end:
        given = tools._window(start or end, end or start)
        if isinstance(given, dict):
            return given
        window = (given[0], min(given[1], now))
        if window[1] - window[0] > _LONGEST_PERIOD:
            window = (window[1] - timedelta(days=7), window[1])
    book, match, stop = await tools._place(place or "the building")
    if stop:
        return stop
    specs = await tools._specs(quantity)
    held = _points(tools, book, match, specs)
    if not held:
        return await tools._absent(book, match, quantity)
    points = [p for _said, _floor, p in held]
    refused = await tools._refused_by_policy(points, 60 * 24 * (_DAYS_BEFORE + 1), 3600)
    if refused:
        return refused
    # Whole hours, so that an hour is held against the same hour of the days before.
    first = window[0].replace(minute=0, second=0, microsecond=0)
    begins = first - timedelta(days=_DAYS_BEFORE)
    unit = Counter(tools._unit(p, specs) for p in points).most_common(1)[0][0]
    kind = metered.kind_of(unit)
    amounts = kind in metered.AMOUNTS
    ends = {} if amounts else {"extremes": True}
    read_at_all = len(points)
    if len(held) > _MOST_AGAINST_THE_OTHERS + _MOST_BY_THEMSELVES:
        shortly, failed = await tools._reader.buckets(
            points, first - timedelta(hours=1), window[1], 3600, **ends
        )
        hour_by_hour = {
            p.uuid: _figures(shortly[p.uuid], amounts, 10**6)
            for p in points
            if shortly.get(p.uuid) and tools._unit(p, specs) == unit
        }
        read_at_all = len(hour_by_hour)
        again = set(jumped(hour_by_hour))
        if again:
            held = [h for h in held if h[2].uuid in again]
            points = [p for _said, _floor, p in held]
    found, failed = await tools._reader.buckets(points, begins, window[1], 3600, **ends)
    if not found:
        if failed:
            return {"status": tb.FAILED, "error": next(iter(failed.values()))}
        note = f"no sensor for {quantity} in {match.said} sent a reading in this period"
        return {"status": tb.NO_ROWS, "place": match.said, "quantity": quantity, "note": note}
    from_hour = _DAYS_BEFORE * 24
    last = int((window[1] - begins) / timedelta(hours=1))
    spikes: List[Dict[str, Any]] = []
    read, thin, largest = 0, 0, None
    for said, floor, point in held:
        buckets = found.get(point.uuid)
        if not buckets or tools._unit(point, specs) != unit:
            continue
        hours = _figures(buckets, amounts, last)
        if not any(h >= from_hour for h in hours):
            continue
        read += 1
        if sum(1 for h in hours if h < from_hour) < 24 * _DAYS_NEEDED:
            thin += 1
            continue
        some, most = rises(hours, from_hour, last, _LEAST.get(str(unit).lower(), 0.0))
        for one in some:
            spikes.append({**one, "place": said, "floor": floor})
        if most and (largest is None or most["above"] > largest["above"]):
            largest = {**most, "at": most["from"], "place": said, "floor": floor}
    if not read:
        note = f"no sensor for {quantity} in {match.said} sent a reading in this period"
        return {"status": tb.NO_ROWS, "place": match.said, "quantity": quantity, "note": note}

    def told(one: Dict[str, Any]) -> Dict[str, Any]:
        began = begins + timedelta(hours=one["from"])
        to = begins + timedelta(hours=one["to"] + 1)
        return {
            "place": one["place"],
            "in_the_hour_from": tools._local_stamp(
                begins + timedelta(hours=one["at"]), "%Y-%m-%d %H:%M"
            ),
            "highest" if not amounts else "used_in_that_hour": tb._figure(one["value"]),
            "usual_at_that_hour": tb._figure(one["usual"]),
            "above_the_usual_by": tb._figure(one["above"]),
            **(
                {"lasted_from": tools._local_stamp(began, "%Y-%m-%d %H:%M"),
                 "lasted_to": tools._local_stamp(min(to, window[1]), "%Y-%m-%d %H:%M")}
                if one["to"] > one["from"]
                else {}
            ),
            "goes_on": one["to"] >= last - 1 and window[1] >= now - timedelta(minutes=5),
        }  # fmt: skip

    spikes.sort(key=lambda s: (-s["to"] if s["to"] >= last - 1 else 0, -s["above"]))
    result: Dict[str, Any] = {
        "status": tb.OK,
        "place": match.said,
        "quantity": quantity,
        "unit": unit,
        "from": tools._local_stamp(first if not start else window[0], "%Y-%m-%d %H:%M"),
        "to": tools._local_stamp(window[1], "%Y-%m-%d %H:%M"),
        "places_read": max(read, read_at_all),
        "number_of_spikes": len(spikes),
        "places_with_a_spike": len({s["place"] for s in spikes}),
        "spikes_going_on_now": sum(1 for s in spikes if told(s)["goes_on"]),
        "a_spike_is": (
            f"an hour far above what the same place read at that hour of the {_DAYS_BEFORE} days "
            "before, reached within two hours"
        ),
        "_series": sorted({p.store for p in points if p.uuid in found}),
    }
    if spikes:
        result["spikes"] = [told(s) for s in spikes[:_SHOWN]]
        if len(spikes) > _SHOWN:
            result["spikes_not_shown"] = len(spikes) - _SHOWN
        if read > 4 and result["places_with_a_spike"] > read / 2:
            result["note"] = (
                f"{result['places_with_a_spike']} of the {read} places looked at more closely had "
                "one: it may be something they all share"
            )
    elif largest and largest["above"] > 0:
        result["largest_rise"] = {k: v for k, v in told(largest).items() if k != "goes_on"}
    if thin:
        result["places_with_too_few_earlier_days"] = thin
    return result


def _figures(buckets: Sequence[Any], amounts: bool, last: int) -> Dict[int, float]:
    """One figure for each hour: the highest reading, or what a meter counted in it."""
    if not amounts:
        return {b.index: b.high if b.high is not None else b.mean for b in buckets}
    if metered.climbs([b.mean for b in buckets]):  # a running total: what was added in the hour
        mean = {b.index: b.mean for b in buckets}
        return {i: v - mean[i - 1] for i, v in mean.items() if i - 1 in mean and i < last}
    usually = statistics.median(b.n for b in buckets)
    even = metered.evened(buckets, lambda i: i < last)
    return {b.index: b.mean * b.n for b in even if b.index < last or b.n >= usually}
