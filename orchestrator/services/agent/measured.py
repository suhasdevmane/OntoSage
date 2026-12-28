# -*- coding: utf-8 -*-
"""What the building measures, in how many rooms, and since when.

"What air quality data do you have, and how far back does it go?" could not be answered: every
lookup gives the readings of a place and a time, and none says which readings there are
(FEAT-1967). A person asks this before anything else when they mean to use the data.
"""

from __future__ import annotations

import asyncio
import re
import statistics
import time
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from shared.utils import get_logger

from . import catalogue as cat
from . import instruments

logger = get_logger(__name__)

_LONG_AGO = datetime(1990, 1, 1)
#: Sensors asked for their first reading, for each quantity: they are installed together.
_ASKED = 2
_SHOW = 40


#: When each sensor first read, by its series, and when that was looked up. In a table with a
#: column for every sensor the first value of one is found by passing over the rows before it: 3.5 s
#: each, and 67 s for the whole building, for a date that does not change (BUG-2365).
_FIRST: Dict[str, Tuple[float, datetime]] = {}
_KEEP_S = 24 * 3600.0


def _units_said(units: "Counter[str]") -> str:
    """The unit, or the two most common, that a quantity's sensors state.

    One noise sensor of 234 had QUDT's DEC, a ratio of frequencies, and a researcher was told that
    noise is recorded "in decibels or deci-decibels". A unit nobody knows is left out where another
    is known, and is said where it is all there is.
    """
    from orchestrator.services.units import quantity_kind

    named = [u for u, _n in units.most_common() if u]
    known = [u for u in named if quantity_kind(u)]
    return " or ".join((known or named)[:2])


def forget() -> None:
    """Drop what was kept: another building's series, or a store that was filled further back."""
    _FIRST.clear()


async def _first_of(tools: Any, point: Any) -> Optional[datetime]:
    """The moment of a sensor's first stored reading, or None."""
    key = f"{point.store}|{point.uuid}"
    kept = _FIRST.get(key)
    if kept and time.monotonic() - kept[0] < _KEEP_S:
        return kept[1]
    _before, after = await tools._reader.beside(point, _LONG_AGO, _LONG_AGO)
    if after:
        _FIRST[key] = (time.monotonic(), after)
    return after


async def _since(tools: Any, points: Sequence[Any]) -> str:
    """The day of the first stored reading among a few sensors of a quantity, or ""."""
    first = []
    for point in points:
        after = await _first_of(tools, point)
        if after:
            first.append(after)
    return tools._to_local(min(first))[:10] if first else ""


async def _firsts(
    tools: Any, of_each: Sequence[Sequence[Any]], asked: bool
) -> Tuple[List[str], bool]:
    """(the first day of each quantity, whether some were not looked up in the time there is).

    For a whole building this is a search through every table, 90 s after a restart, and it was
    made for "how much of the building is recorded?" as well, which asks for no date. Unasked, only
    a few quantities are looked up, and of many those already known.
    """
    if not asked and len(of_each) > _FEW:
        kept = [[_FIRST.get(f"{p.store}|{p.uuid}") for p in points] for points in of_each]
        return [
            tools._to_local(min(k[1] for k in row if k))[:10] if any(row) else "" for row in kept
        ], False
    jobs = [asyncio.ensure_future(_since(tools, points)) for points in of_each]
    if not jobs:
        return [], False
    _done, late = await asyncio.wait(jobs, timeout=_LOOK_FOR_S)
    for job in late:
        job.cancel()
    return [job.result() if job not in late and not job.exception() else "" for job in jobs], bool(
        late
    )


#: So many quantities are looked up for their first day without being asked.
_FEW = 6
#: Asked how often and not since when, the first readings are not looked for.
_SINCE_WHEN_RE = re.compile(
    r"\bhow\s+(?:far|long)\b|\bsince\b|\b(?:first|start(?:s|ed)?|began|begins?|oldest|earliest|history)\b|"
    r"\bwhat\s+(?:[\w-]+\s+){0,3}(?:data|readings|measurements)\b",
    re.IGNORECASE,
)
#: What a model writes when it means every quantity: "all" was matched to the sensors with "all" in
#: their names (rainfall), and a building of thousands of sensors was said to have 89.
_EVERYTHING_RE = re.compile(
    r"^\s*(?:all|any|every|everything|anything|whole|\*)?\s*(?:of\s+)?(?:the\s+)?(?:building(?:'s)?\s+)?"
    r"(?:sensors?|quantit(?:y|ies)|data|readings?|measurements?|things?|building|it|them)?\s*$",
    re.IGNORECASE,
)
#: Seconds given to the search for first readings. What is not found by then is left out, and said.
_LOOK_FOR_S = 15.0
_HOW_OFTEN_RE = re.compile(
    r"\bhow\s+(?:often|frequent\w*|regularly)\b|\b(?:frequency|interval|resolution|sampl\w+|"
    r"granularity|every\s+(?:minute|hour|few))\b",
    re.IGNORECASE,
)


async def _every(tools: Any, points: Sequence[Any]) -> str:
    """How far apart a sensor's readings are, from the readings it has in its last two days."""
    for point in points:
        last, _after = await tools._reader.beside(point, tools._now(), tools._now())
        if not last:
            continue
        found, _failed = await tools._reader.buckets([point], last - timedelta(days=2), last, 3600)
        # The first and the last hour are read in part.
        counts = [b.n for b in found.get(point.uuid, [])][1:-1]
        if not counts:
            continue
        apart = 60.0 / statistics.median(counts)
        if apart < 1:
            return f"about every {round(60 * apart)} seconds"
        return "about every minute" if round(apart) == 1 else f"about every {round(apart)} minutes"
    return ""


#: Asked of the sensors with no period named, this many days back are looked at for gaps.
_GAPS_OVER = timedelta(days=30)


async def _without(tools: Any, points: Sequence[Any], start: datetime, end: datetime) -> str:
    """The days of a period on which a sensor stored nothing, as runs of days, or "".

    "Any of them been unreliable in December?" was answered "none", of sensors that had stored
    nothing for the first ten days of it (BUG-2379).
    """
    seconds = 86400
    for point in points:
        found, failed = await tools._reader.buckets([point], start, end, seconds)
        if failed:
            continue
        have = {b.index for b in found.get(point.uuid, [])}
        days = max(1, -(-int((end - start).total_seconds()) // seconds))
        if not have:
            return f"all {days} days looked at"
        missing = [n for n in range(days) if n not in have]
        runs: List[List[int]] = []
        for n in missing:
            if runs and runs[-1][1] == n - 1:
                runs[-1][1] = n
            else:
                runs.append([n, n])
        said = []
        for first, last in runs[:3]:
            a, b = (tools._to_local(start + timedelta(days=n))[:10] for n in (first, last))
            said.append(a if a == b else f"{a} to {b}")
        more = f" and {len(runs) - 3} more stretches" if len(runs) > 3 else ""
        return f"{len(missing)} of {days} days: {', '.join(said)}{more}" if runs else ""
    return ""


def _period_looked_at(tools: Any, question: str) -> Tuple[datetime, datetime]:
    """The period a question on reliability names, in the stores' time, or the last weeks."""
    from orchestrator.services.agent import why_so
    from orchestrator.services.requested_interval import to_store

    now = tools._now()
    here = datetime.fromisoformat(tools._to_local(now)[:19].replace(" ", "T"))
    named = why_so.period_of(question, here)
    if not named:
        return now - _GAPS_OVER, now
    start = datetime.strptime(named["start"][:16], "%Y-%m-%d %H:%M")
    end = min(datetime.strptime(named["end"][:16], "%Y-%m-%d %H:%M"), here)
    if start >= end:
        return now - _GAPS_OVER, now
    return to_store(start, tools.tz), to_store(end, tools.tz)


async def _kept_to(tools: Any, place: str, known: List[Any]) -> Any:
    """(the sensors on a place, a result to return when it means no one place)."""
    book, match, stop = await tools._place(place)
    if stop:
        return known, stop
    main = match.main
    if main.kind == "building":
        return known, None
    if main.kind == "floor":
        return [x for x in known if x[1] is not None and x[1].floor == main.floor], None
    if main.kind == "rooms":
        # "The labs on floor 1" were said to have no stored readings, with nine kinds of them held
        # (BUG-2363): several rooms have the sensors of each.
        several: List[Any] = []
        for room in match.candidates:
            alone = cat.Match(cat.FOUND, room.said, [room])
            have = [p for p, _ in book.points_of(alone)] + book.points_of_units(alone)
            of_it = {p.iri for p in have + book.attached.get(room.iri, [])}
            several += [(p, room, its) for p, _at, its in known if p.iri in of_it]
        return several, None
    there = [p for p, _ in book.points_of(match)] + book.points_of_units(match)
    there += book.attached.get(main.iri, [])
    on = {p.iri for p in there}
    kept = [x for x in known if x[0].iri in on]
    # A room's readings are often its zone's or its unit's: counted under the room asked about.
    return [(p, main, its) for p, _at, its in kept], None


_KINDS_SHOWN = 25
_ELECTRIC_RE = re.compile(r"\b(?:electric\w*|energy|consumption)\b", re.IGNORECASE)
#: A quantity with no newer reading than this is one that is no longer measured.
_SILENT_FOR = timedelta(days=2)


async def _silent_since(tools: Any, points: Sequence[Any]) -> str:
    """The local time of the last reading of sensors that have all stopped, or ""."""
    now, last = tools._now(), []
    for point in points:
        before, _after = await tools._reader.beside(point, now, now)
        if before is None or now - before < _SILENT_FOR:
            return ""
        last.append(before)
    return tools._to_local(max(last))[:16] if last else ""


def _of_no_quantity(points: Sequence[Any]) -> Dict[str, int]:
    """What else has stored readings, by the class each point is given, the commonest first.

    Two thirds of the points of a building modelled by others were none of the quantities known
    here (pump speeds, valve positions, coil temperatures), and "what do you measure?" was answered
    as if they did not exist (BUG-2175).
    """
    from .catalogue import class_words

    kinds: Counter = Counter()
    for p in points:
        # The narrowest class is the one with the longest name: the rest are what it is a kind of.
        own = [c for c in p.classes if c not in ("Point", "Sensor", "Entity")]
        kinds[class_words(max(own, key=len)) if own else "of no kind recorded"] += 1
    return dict(kinds.most_common(_KINDS_SHOWN))


def _by_the_words_of_its_sensors(
    tools: Any, book: Any, specs: Sequence[Any], about: str
) -> Dict[str, Any]:
    """What is measured under a word that is no quantity known here, by the sensors named with it.

    "Is anything vibrating too much?" was answered "there is no vibration sensor in the building":
    a lift has one, whose reading another lookup had just given.
    """
    found = [(p, at) for p, at in book.sensors(specs) if p.uuid] if specs else []
    if not found:
        return {}
    words = [w for w in re.findall(r"[a-z]{4,}", about.lower())]
    silent = sorted(
        p.label or p.said
        for p in book.silent.values()
        if words and all(w in f"{p.label} {p.local}".lower() for w in words)
    )
    sensors = [
        {
            "sensor": p.label,
            **({"on": at.said} if at else {}),
            **({"unit": tools._unit(p, specs)} if tools._unit(p, specs) else {}),
        }
        for p, at in found[:_KINDS_SHOWN]
    ]
    return {
        "quantities": [{"quantity": about, "sensors": len(found), "these_are": sensors}],
        **({"in_the_model_with_no_readings_stored": silent[:_KINDS_SHOWN]} if silent else {}),
    }


async def look(tools: Any, about: str = "", place: str = "") -> Dict[str, Any]:
    """Each quantity with stored readings: its sensors, rooms, floors and first day."""
    from orchestrator.services.agent import toolbox as tb

    asked_in_words = " ".join(
        str(getattr(tools, name, "") or "") for name in ("question", "in_full")
    )
    if _EVERYTHING_RE.match(str(about or "")):
        about = ""
    book = await tools._map()
    names = {q.name for q in book.quantities}
    family: Set[str] = set()
    if str(about or "").strip():
        members = {m.replace(" ", "_") for m in await tools._members(str(about))}
        asked = {str(getattr(s, "name", "")) for s in await tools._specs(str(about))}
        family = asked - members if members else set()
        names = (members | asked) & names
        if not names and not str(place or "").strip():
            # "How often do the sensors in the lab record?" gives the lab as what it is about.
            _b, match, stop = await tools._place(str(about))
            if not stop and match.main is not None:
                return await look(tools, "", str(about))
        if not names:
            named = _by_the_words_of_its_sensors(tools, book, await tools._specs(str(about)), about)
            if named:
                return {"status": tb.OK, **named}
            # What this building has readings of, not every quantity there are words for: lift
            # states and parking bays were given as measured in a building with neither.
            kept = book.sensors(meters=True)
            here = {n for p, _at in kept if p.uuid for n in book.quantities_of(p)}
            return {
                "status": tb.NOTHING_MATCHED,
                "note": f"no quantity here is called '{about}'",
                "measured_here": sorted(n.replace("_", " ") for n in here)[:_SHOW],
            }
    held: Dict[str, List[Any]] = {}
    known = [
        (p, on, book.quantities_of(p) & names) for p, on in book.sensors(meters=True) if p.uuid
    ]
    if str(place or "").strip():
        known, stop = await _kept_to(tools, str(place), known)
        if stop:
            return stop
    how_many = Counter(name for _p, _place, its in known for name in its)
    for point, on, its in known:
        if its:
            # A PM2.5 sensor is one of the air-quality sensors too: counted as the narrower one.
            name = min(its, key=lambda n: (how_many[n], n))
            held.setdefault(name, []).append((point, on))
    others: Dict[str, int] = {}
    if not str(about or "").strip():
        if not str(place or "").strip():
            pool: List[Any] = list(book.points.values())
        else:
            _b, match, _stop = await tools._place(str(place))
            pool = [p for p, _ in book.points_of(match)] + book.attached.get(match.main.iri, [])
        others = _of_no_quantity([p for p in pool if not book.quantities_of(p)])
    if not held and others:
        return {"status": tb.OK, "readings_of_other_kinds": others}
    if not held and _ELECTRIC_RE.search(str(about or "")) and "power" not in str(about).lower():
        # The words for it name the energy meters. A building with a power sensor and no other
        # was told that it "does not record electricity usage anywhere" (BUG-2403).
        return await look(tools, "electric power", place)
    if not held:
        return {"status": tb.NOTHING_MATCHED, "note": "no sensor here has stored readings"}
    lines = []
    ordered = sorted(held.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    firsts: Sequence[str] = [""] * len(ordered[:_SHOW])
    since_when, not_all = bool(_SINCE_WHEN_RE.search(asked_in_words)), False
    if since_when or not _HOW_OFTEN_RE.search(asked_in_words):
        firsts, not_all = await _firsts(
            tools, [[p for p, _ in its[:_ASKED]] for _name, its in ordered[:_SHOW]], since_when
        )
    apart = [""] * len(firsts)
    of_the_sensors = instruments.ASKED_RE.search(asked_in_words)
    checks = await instruments.calibrations(tools) if of_the_sensors else {}
    today = tools._to_local(tools._now())[:10]
    if of_the_sensors or _HOW_OFTEN_RE.search(asked_in_words):
        apart = await asyncio.gather(
            *(_every(tools, [p for p, _ in its[:_ASKED]]) for _name, its in ordered[:_SHOW])
        )
    gone = [""] * len(firsts)
    if of_the_sensors:
        start, end = _period_looked_at(tools, asked_in_words)
        gone = await asyncio.gather(
            *(_without(tools, [p for p, _ in its[:_ASKED]], start, end)
              for _name, its in ordered[:_SHOW])
        )  # fmt: skip
    stopped = [""] * len(firsts)
    if str(about or "").strip():
        stopped = await asyncio.gather(
            *(_silent_since(tools, [p for p, _ in its[:_ASKED]]) for _name, its in ordered[:_SHOW])
        )
    # A room is measured by the sensor of the zone it is in: "temperature, in 2 rooms" was said of
    # a building with a thermostat in each of 52.
    of_room = {
        r.iri: {r.iri, *(z.iri for z in book.serving_zones(r))}
        for r in book.places.values()
        if r.kind == "room"
    }
    # Made once: made anew for each of 3,240 sensors it took a minute, and held the server (BUG-2382)
    specs = tools._known_specs()
    for (name, its), since, every, none, ended in zip(
        ordered[:_SHOW], firsts, apart, gone, stopped
    ):
        places = {at.iri: at for _p, at in its if at}
        floors = sorted({p.floor for p in places.values() if p.floor is not None})
        line: Dict[str, Any] = {
            # Beside its own members the family's name reads as the sum of them: 68 sensors were
            # given as all there is on air quality, with 767 more under CO2, PM2.5 and others.
            "quantity": name.replace("_", " ") + (" (kind not said)" if name in family else ""),
            # One may serve several of the rooms.
            "sensors": len({p.iri for p, _at in its if cat.is_a_sensor(p)}),
            "meters": len({p.iri for p, _at in its if not cat.is_a_sensor(p)}),
            "rooms": sum(1 for zones in of_room.values() if zones & places.keys()),
        }
        line["unit"] = _units_said(Counter(tools._unit(p, specs) for p, _at in its))
        if floors:
            line["floors"] = ", ".join(str(f) for f in floors)
        if since:
            line["readings_since"] = since
        if ended:
            line["nothing_stored_since"] = ended
            line["on"] = ", ".join(sorted({at.said for _p, at in its if at})[:3])
        if every:
            line["a_reading_is_stored"] = every
        if none:
            line["one_of_them_stored_nothing_on"] = none
        if of_the_sensors:
            line.update(instruments.of(its, checks, today))
        lines.append({k: v for k, v in line.items() if v})
    dated = [line["readings_since"] for line in lines if line.get("readings_since")]
    asked_about = [p for its in held.values() for p, _at in its] if about else None
    if asked_about is None and str(place or "").strip():
        asked_about = [p for p, _at, _its in known]
    return {
        "status": tb.OK,
        "at": tools._to_local(tools._now())[:16],
        **({"first_readings_of_any": min(dated)} if dated and not not_all else {}),
        **(
            {
                "first_day_not_looked_up_for_all": "ask for one quantity to learn since when it is kept"
            }
            if not_all
            else {}
        ),
        # Those of no quantity known here are sensors too: 1,214 were given of 1,220.
        "sensors_in_all": (
            sum(line.get("sensors", 0) for line in lines)
            if about
            else len({p.iri for p, _a, _i in known if cat.is_a_sensor(p)})
        ),
        **(instruments.in_all(asked_about, checks, today) if len(lines) > 1 else {}),
        "quantities": lines,
        **({"readings_of_other_kinds": others} if others else {}),
        "note": (instruments.NOTE + " " if of_the_sensors else "")
        + "readings_since is the first stored reading of one or two sensors of each "
        "quantity; a sensor added later starts later, and there can be gaps",
    }
