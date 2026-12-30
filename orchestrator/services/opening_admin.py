# -*- coding: utf-8 -*-
"""When the building is open, set in the console: its normal hours, and the days it is shut.

Both are facts of the building's model (``ontosage:openingHours`` and ``ontosage:ClosurePeriod``),
and answers about today, about free rooms and about readings at night rest on them. What is set here
goes in one file of its own, ``<building_id>_calendar.ttl``. A closure written by hand in another
file is listed with the name of that file, and is changed there: rewriting a file somebody wrote
would lose their comments.

Nothing here names a building.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from orchestrator.services import input_ttl_store as store
from orchestrator.services.building_calendar import week_of
from shared.config import settings

_ONTO = "http://ontosage.org/capabilities#"
_XSD = "http://www.w3.org/2001/XMLSchema#"
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MADE = "calendar_closure_"


@dataclass
class Closure:
    """One period in which the building, a floor or a room is shut."""

    id: str
    title: str
    start: str
    end: str
    reason: str = ""
    of: str = ""  # an IRI; empty is the whole building
    file: str = ""


def own_file() -> Path:
    """The file the console keeps the hours and closures in."""
    return store.writable_input_dir() / f"{settings.BUILDING_ID}_calendar.ttl"


def _graphs() -> List[Tuple[Path, Any]]:
    """The building's files that say something of opening, parsed."""
    from rdflib import Graph

    out = []
    for path in sorted(store.writable_input_dir().glob("*.ttl")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "openingHours" in text or "ClosurePeriod" in text:
            try:
                out.append((path, Graph().parse(data=text, format="turtle")))
            except Exception:  # nosec B112 - the Files page says what is wrong with a file
                continue
    return out


def week_in_words(text: str) -> List[str]:
    """The hours as they are understood, one line a day; empty when they are not."""
    week = week_of(text) if text else None
    if week is None:
        return []

    def clock(minute: int) -> str:
        return f"{minute // 60:02d}:{minute % 60:02d}"

    return [
        f"{_DAYS[d]}: "
        + (", ".join(f"{clock(int(a))} to {clock(int(b))}" for a, b in week[d]) or "closed")
        for d in range(7)
    ]


def read(whole: str) -> Dict[str, Any]:
    """The normal hours of the building whose IRI this is, and every closure, newest last."""
    from rdflib import RDF, RDFS, Namespace, URIRef

    onto, hours, kept_in = Namespace(_ONTO), "", ""
    closures: List[Closure] = []
    for path, graph in _graphs():
        for said in graph.objects(URIRef(whole), onto.openingHours):
            hours, kept_in = str(said), path.name
        for one in graph.subjects(RDF.type, onto.ClosurePeriod):

            def of(prop: Any) -> str:
                found = graph.value(one, prop)  # noqa: B023 - used within this turn
                return "" if found is None else str(found)

            closures.append(
                Closure(
                    id=str(one),
                    title=of(RDFS.label),
                    start=of(onto.startedAt)[:16],
                    end=of(onto.endedAt)[:16],
                    reason=of(onto.closureReason),
                    of=of(onto.appliesTo),
                    file=path.name,
                )
            )
    return {
        "hours": hours,
        "hours_file": kept_in,
        "week": week_in_words(hours),
        "closures": [
            {**c.__dict__, "editable": c.file == own_file().name}
            for c in sorted(closures, key=lambda c: c.start)
        ],
        "file": own_file().name,
        "timezone": settings.BUILDING_TIMEZONE,
    }


def _text(value: str) -> str:
    said = re.sub(r"\s+", " ", value).strip().replace("\\", "\\\\").replace('"', '\\"')
    return f'"{said}"'


def _file_of(hours: str, whole: str, closures: List[Closure]) -> str:
    """The whole of the console's file."""
    lines = [
        "# Opening hours and closures, kept by the console's Opening hours page.",
        "# Times are the building's own, not UTC.",
        "",
        f"@prefix bldg:     <{settings.BUILDING_NAMESPACE}> .",
        f"@prefix ontosage: <{_ONTO}> .",
        "@prefix rdfs:     <http://www.w3.org/2000/01/rdf-schema#> .",
        f"@prefix xsd:      <{_XSD}> .",
        "",
    ]
    if hours:
        lines += [f"<{whole}> ontosage:openingHours {_text(hours)} .", ""]
    for c in closures:
        lines += [
            f"<{c.id}> a ontosage:ClosurePeriod ;",
            f"    rdfs:label {_text(c.title)} ;",
            f"    ontosage:appliesTo <{c.of or whole}> ;",
            *([f"    ontosage:closureReason {_text(c.reason)} ;"] if c.reason else []),
            f'    ontosage:startedAt "{c.start}:00"^^xsd:dateTime ;',
            f'    ontosage:endedAt "{c.end}:00"^^xsd:dateTime .',
            "",
        ]
    return "\n".join(lines)


def _own(whole: str) -> Tuple[str, List[Closure]]:
    """What the console's own file says now."""
    now = read(whole)
    mine = [
        Closure(**{k: v for k, v in c.items() if k != "editable"})
        for c in now["closures"]
        if c["editable"]
    ]
    return (now["hours"] if now["hours_file"] == own_file().name else ""), mine


async def set_hours(whole: str, hours: str) -> Dict[str, Any]:
    """Set the normal hours. Where another file states them, the words are changed in that file."""
    hours = re.sub(r"\s+", " ", hours or "").strip()
    if not week_in_words(hours):
        raise ValueError(
            "these hours are not understood; write them as 'Mon-Fri 07:00-19:00; Sat 09:00-13:00'"
        )
    now = read(whole)
    if now["hours_file"] and now["hours_file"] != own_file().name:
        path = store.writable_input_dir() / now["hours_file"]
        text = path.read_text(encoding="utf-8")
        said = re.compile(rf"(openingHours\s+){re.escape(_text(now['hours']))}")
        if len(said.findall(text)) != 1:
            raise ValueError(f"the hours are stated in {path.name}; change them there")
        changed = said.sub(lambda m: m[1] + _text(hours), text)
        return await store.persist_ttl_file(path.name, changed)
    return await store.persist_ttl_file(own_file().name, _file_of(hours, whole, _own(whole)[1]))


def _moment(said: str, what: str) -> datetime:
    try:
        return datetime.fromisoformat(str(said)[:16])
    except ValueError:
        raise ValueError(f"the {what} has to be a date and a time") from None


async def save_closure(whole: str, given: Closure) -> Dict[str, Any]:
    """Add a closure, or change one that was made here."""
    start, end = _moment(given.start, "start"), _moment(given.end, "end")
    if end <= start:
        raise ValueError("it ends before it starts")
    if not given.title.strip():
        raise ValueError("give it a name, such as 'New Year closure'")
    if given.of and re.search(r"[\s<>\"]", given.of):
        raise ValueError("that is no place in the model")
    hours, mine = _own(whole)
    if given.id and given.id not in {c.id for c in mine}:
        raise ValueError("this closure is kept in another file; change it there")
    taken = {c.id for c in mine}
    if not given.id:
        n = 1
        while (made := f"{settings.BUILDING_NAMESPACE}{_MADE}{start:%Y%m%d}_{n}") in taken:
            n += 1
        given.id = made
    given.start, given.end = f"{start:%Y-%m-%dT%H:%M}", f"{end:%Y-%m-%dT%H:%M}"
    mine = sorted([c for c in mine if c.id != given.id] + [given], key=lambda c: c.start)
    done = await store.persist_ttl_file(own_file().name, _file_of(hours, whole, mine))
    return {**done, "id": given.id}


async def remove_closure(whole: str, closure_id: str) -> Dict[str, Any]:
    """Take away a closure that was made here."""
    hours, mine = _own(whole)
    left = [c for c in mine if c.id != closure_id]
    if len(left) == len(mine):
        raise ValueError("this closure is kept in another file; change it there")
    return await store.persist_ttl_file(own_file().name, _file_of(hours, whole, left))


def whole_of(book: Optional[Any]) -> str:
    """The IRI of the building itself, from its map; '' when the model has none."""
    place = book.whole() if book is not None else None
    return place.iri if place is not None else ""
