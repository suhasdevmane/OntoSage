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
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Sequence, Set

from shared.utils import get_logger

from . import instruments

logger = get_logger(__name__)

_LONG_AGO = datetime(1990, 1, 1)
#: Sensors asked for their first reading, for each quantity: they are installed together.
_ASKED = 2
_SHOW = 40


async def _since(tools: Any, points: Sequence[Any]) -> str:
    """The day of the first stored reading among a few sensors of a quantity, or ""."""
    first = []
    for point in points:
        _before, after = await tools._reader.beside(point, _LONG_AGO, _LONG_AGO)
        if after:
            first.append(after)
    return tools._to_local(min(first))[:10] if first else ""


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
    there = [p for p, _ in book.points_of(match)] + book.points_of_units(match)
    there += book.attached.get(main.iri, [])
    on = {p.iri for p in there}
    kept = [x for x in known if x[0].iri in on]
    # A room's readings are often its zone's or its unit's: counted under the room asked about.
    return [(p, main, its) for p, _at, its in kept], None


_KINDS_SHOWN = 25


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


async def look(tools: Any, about: str = "", place: str = "") -> Dict[str, Any]:
    """Each quantity with stored readings: its sensors, rooms, floors and first day."""
    from orchestrator.services.agent import toolbox as tb

    asked_in_words = " ".join(
        str(getattr(tools, name, "") or "") for name in ("question", "in_full")
    )
    book = await tools._map()
    names = {q.name for q in book.quantities}
    family: Set[str] = set()
    if str(about or "").strip():
        members = {m.replace(" ", "_") for m in await tools._members(str(about))}
        asked = {str(getattr(s, "name", "")) for s in await tools._specs(str(about))}
        family = asked - members if members else set()
        names = (members | asked) & names
        if not names:
            return {
                "status": tb.NOTHING_MATCHED,
                "note": f"no quantity here is called '{about}'",
                "measured_here": sorted(q.name.replace("_", " ") for q in book.quantities)[:_SHOW],
            }
    held: Dict[str, List[Any]] = {}
    known = [(p, place, book.quantities_of(p) & names) for p, place in book.sensors() if p.uuid]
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
    if not held:
        return {"status": tb.NOTHING_MATCHED, "note": "no sensor here has stored readings"}
    lines = []
    ordered = sorted(held.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    firsts = await asyncio.gather(
        *(_since(tools, [p for p, _ in its[:_ASKED]]) for _name, its in ordered[:_SHOW])
    )
    apart = [""] * len(firsts)
    of_the_sensors = instruments.ASKED_RE.search(asked_in_words)
    checks = await instruments.calibrations(tools) if of_the_sensors else {}
    today = tools._to_local(tools._now())[:10]
    if of_the_sensors or _HOW_OFTEN_RE.search(asked_in_words):
        apart = await asyncio.gather(
            *(_every(tools, [p for p, _ in its[:_ASKED]]) for _name, its in ordered[:_SHOW])
        )
    for (name, its), since, every in zip(ordered[:_SHOW], firsts, apart):
        places = {at.iri: at for _p, at in its if at}
        floors = sorted({p.floor for p in places.values() if p.floor is not None})
        line: Dict[str, Any] = {
            # Beside its own members the family's name reads as the sum of them: 68 sensors were
            # given as all there is on air quality, with 767 more under CO2, PM2.5 and others.
            "quantity": name.replace("_", " ") + (" (kind not said)" if name in family else ""),
            "sensors": len(its),
            "rooms": sum(1 for p in places.values() if p.kind == "room"),
        }
        if floors:
            line["floors"] = ", ".join(str(f) for f in floors)
        if since:
            line["readings_since"] = since
        if every:
            line["a_reading_is_stored"] = every
        if of_the_sensors:
            line.update(instruments.of(its, checks, today))
        lines.append({k: v for k, v in line.items() if v})
    dated = [line["readings_since"] for line in lines if line.get("readings_since")]
    return {
        "status": tb.OK,
        "at": tools._to_local(tools._now())[:16],
        **({"first_readings_of_any": min(dated)} if dated else {}),
        "sensors_in_all": sum(len(v) for v in held.values()),
        "quantities": lines,
        **({"readings_of_other_kinds": others} if others else {}),
        "note": (instruments.NOTE + " " if of_the_sensors else "")
        + "readings_since is the first stored reading of one or two sensors of each "
        "quantity; a sensor added later starts later, and there can be gaps",
    }
