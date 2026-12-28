# -*- coding: utf-8 -*-
"""What the other lookups hold, as entries of the search by meaning.

The search held the registers, the topics, the places, the documents and the logs. It did not hold
what the building says of itself, what is measured in it, or what the assistant can do, so a
question about one of those was led to the right lookup only when a pattern knew its wording: "How
big is this building?" was answered from the building's record, and "How big a building are you?"
with the areas of some rooms added up. A person's next wording is always a new one.

Each entry says what is held and names the lookup that reads it. Nothing here names a building, a
sensor or a quantity: all of it is read from the active building.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from typing import Any, Awaitable, Callable, Dict, List, Sequence, Set, Tuple

from shared.utils import get_logger

from .by_meaning import _TEXT, Entry, _pieces

logger = get_logger(__name__)

BUILDING, MEASURED, ASSISTANT = "the building itself", "readings", "the assistant"
MODELLED = "what there is"
#: How many of each are shown, beside the records and never in place of one.
BESIDE = {BUILDING: 3, MEASURED: 3, ASSISTANT: 2, MODELLED: 2}

_READ_WITH = (
    "read_now for now, read_period or read_over_time for a period, rank_places for the highest or "
    "lowest, compare_with_usual for whether it is normal; with this quantity"
)
#: So few places that they are named.
_NAMED = 4
#: Of a kind of thing, how many are named.
_NAMES = 8
#: A word of a fact's name -> how it is asked for. The name is the property's own, and nobody
#: asks for the "year built" of a building.
_ASKED_AS = (
    (r"area|size|footprint", "how big or large it is, its size, floor area, square metres"),
    (r"year|built|opened|construct\w* date|age", "how old it is, when it was built or opened"),
    (
        r"capacity|occupancy limit|maximum",
        "the maximum occupancy, how many people fit in it or may be in it at once",
    ),
    (r"owner|owned", "who owns it"),
    (r"operat\w*|managed", "who runs, manages and looks after it"),
    (r"architect\w*|designed", "who designed it, whose design or style it is"),
    (
        r"epc|energy (?:rating|class|certificate)",
        "how efficient or green it is, its energy certificate",
    ),
    (r"purpose|function|use|occupancy type", "what it is used for and who uses it"),
    (r"construction|structure|material|roof|envelope", "what it is made of and how it is built"),
    (r"access", "who may come in, whether it is open to the public"),
    (r"hours", "when it is open and when it closes"),
    (r"address|post", "where it is, its address and postcode"),
    (r"height|tall", "how tall or high it is"),
)


def of_the_building(about: Dict[str, Any]) -> List[Entry]:
    """Each fact the building states of itself, and how many floors and rooms it has."""
    more = "about_this_building for all its facts"
    out = []
    for name, value in (about.get("recorded") or {}).items():
        said = "; ".join(map(str, value)) if isinstance(value, list) else str(value)
        texts = [f"This building, {name}: {said}"[:_TEXT]]
        asked = [how for word, how in _ASKED_AS if re.search(rf"\b(?:{word})\b", name.lower())]
        if asked:
            texts.append(f"This building: {'; '.join(asked)}"[:_TEXT])
        out.append(Entry(BUILDING, name, texts, {"fact": name, "says": said[:400]}, more))
    counted = about.get("counted_here") or {}
    floors, rooms = counted.get("floors_and_levels") or [], counted.get("rooms")
    if floors or rooms:
        says = f"{len(floors)} floors ({', '.join(map(str, floors))}) and {rooms} rooms"
        text = f"This building: how many floors, storeys, levels and rooms it has. {says}"
        shown = {"fact": "floors and rooms, counted", "says": says}
        out.append(Entry(BUILDING, "floors and rooms", [text[:_TEXT]], shown, more))
    return out


#: Classes that say of a thing only that it is one.
_ANY_THING = frozenset(
    "Entity Asset Equipment Location Space Room Thing Class NamedIndividual Resource".split()
)


def of_floor_plans(plans: Sequence[Tuple[int, str, int]]) -> List[Entry]:
    """The floor plans held: (number, name, how many rooms are drawn), one entry for all of them.

    "The layout of the office floor" was said to be recorded nowhere, with a plan of every floor
    at hand (28 December 2026).
    """
    if not plans:
        return []
    held = sorted(plans)
    called = [
        name if str(number) in name else f"{name} (floor {number})" for number, name, _n in held
    ]
    return [
        Entry(
            "floor plan",
            "floor plans",
            [
                "floor plan, layout, map or drawing of a floor of the building",
                "how the rooms of a floor are laid out, and which room is beside which",
            ],
            {
                "floor_plans_are_held_of": called,
                "they_show": "the rooms and their numbers",
                "not_known": "whether emergency exits or anything else is marked on them",
                "to_see_one_the_person_asks": f'"show me the plan of floor {held[0][0]}"',
            },
            "find_places",
        )
    ]


def of_kinds(places: Sequence[Any]) -> List[Entry]:
    """Each kind of equipment and of room the building's model has, with where they are.

    "Does each floor have its own HVAC unit?" found a text about zones and none of the six air
    handlers, which have a name, a class and a floor and no text of their own.
    """
    from . import catalogue as cat

    held: Dict[Tuple[str, Tuple[str, ...]], List[Any]] = {}
    for place in places:
        kinds = tuple(sorted(t for t in place.types if t not in _ANY_THING))
        if place.kind in ("equipment", "room") and kinds:
            held.setdefault((place.kind, kinds), []).append(place)
    shared: Counter = Counter()
    for (_what, kinds), its in held.items():
        shared.update({cat.class_words(k): len(its) for k in kinds})
    out = []
    for (what, kinds), its in held.items():
        # "Boiler" says more than "HVAC equipment", which fifty things are; and of classes that
        # are of the same things the one with the most words, "air handling unit" for "AHU".
        words = {cat.class_words(k) for k in kinds}
        named = sorted(words, key=lambda w: (shared[w], -len(w.split()), w))
        called = [w for w in named if shared[w] == shared[named[0]]][:3]
        floors = sorted({p.floor for p in its if p.floor is not None})
        names = sorted(p.label or p.said for p in its)
        where = f"on floors {', '.join(map(str, floors))}" if floors else ""
        shown = {
            f"kind_of_{what}": ", ".join(called),
            "how_many": len(its),
            "floors": ", ".join(map(str, floors)),
            "names": names[:_NAMES],
        }
        if len(names) > _NAMES:
            shown["names_not_shown"] = len(names) - _NAMES
        texts = [
            f"{what.capitalize()} in the building: {', '.join(named)}. {len(its)} {where}"[:_TEXT],
            f"{what.capitalize()}: {', '.join(names)}"[:_TEXT],
        ]
        shown = {k: v for k, v in shown.items() if v}
        out.append(Entry(MODELLED, named[0], texts, shown, "find_places with this kind"))
    return out


def _said_for(classes: Set[str], concepts: Dict[str, Dict[str, Any]]) -> List[str]:
    """The everyday words for sensors of these classes, the narrowest concepts first."""
    found = []
    for entry in concepts.values():
        named = {str(c).split(":")[-1].split("#")[-1] for c in entry.get("brick_classes") or ()}
        if named & classes:
            found.append((len(named), [str(t) for t in entry.get("lay_terms") or ()]))
    out: List[str] = []
    for _, terms in sorted(found, key=lambda f: f[0]):
        out += [t for t in terms if t not in out]
    return out


def of_readings(tools: Any, book: Any, concepts: Dict[str, Dict[str, Any]]) -> List[Entry]:
    """Each quantity that is measured, where, and the words people have for it."""
    from . import catalogue as cat

    held: Dict[str, List[Tuple[Any, Any]]] = {}
    how_many: Counter = Counter()
    known = [(p, at, book.quantities_of(p)) for p, at in book.sensors(meters=True) if p.uuid]
    for _p, _at, its in known:
        how_many.update(its)
    for point, at, its in known:
        if its:
            name = min(its, key=lambda n: (how_many[n], n)).replace("_", " ")
        else:
            own = [c for c in point.classes if c not in ("Point", "Sensor", "Entity")]
            name = cat.class_words(max(own, key=len)) if own else ""
        name = " ".join(w for w in name.split() if w not in ("sensor", "sensors"))
        if name:
            held.setdefault(name, []).append((point, at))
    specs = tools._known_specs()
    out = []
    for name, its in held.items():
        places = {at.iri: at for _p, at in its if at is not None}
        rooms = [p for p in places.values() if p.kind == "room"]
        floors = sorted({p.floor for p in places.values() if p.floor is not None})
        if len(places) <= _NAMED:
            where = ", ".join(sorted(p.said for p in places.values()))
        else:
            # Six floors and one room of it were told as "1 rooms on floors 0, 1, 2, 3, 4, 5".
            of_rooms = len(rooms) > len(places) / 2
            where = f"{len(rooms)} rooms" if of_rooms else f"{len(places)} places"
            where += f" on floors {', '.join(map(str, floors))}" if floors else ""
        units = Counter(u for u in (tools._unit(p, specs) for p, _at in its) if u)
        unit = units.most_common(1)[0][0] if units else ""
        classes = {c for p, _at in its for c in p.classes} - {"Point", "Sensor"}
        # A class that most quantities share ("Air_Quality_Sensor") says nothing of this one.
        said = "; ".join(_said_for(classes, concepts))
        labels = (
            ", ".join(sorted({p.label for p, _at in its if p.label})[:2]) if len(its) < 5 else ""
        )
        texts = [f"Readings of {name}, measured in {where or 'the building'}. {labels}".strip(" .")]
        texts += _pieces(f"Readings of {name}", said) if said else []
        meters = sum(1 for p, _at in its if not cat.is_a_sensor(p))
        shown = {"quantity": name, "measured_in": where, "unit": unit}
        shown.update(sensors=len(its) - meters, meters=meters)
        shown = {k: v for k, v in shown.items() if v}
        out.append(Entry(MEASURED, name, [t[:_TEXT] for t in texts], shown, _READ_WITH))
    return out


def of_the_assistant(can: Dict[str, Any]) -> List[Entry]:
    """What the assistant does and does not do here, each as a sentence of its own."""
    more = "what_can_be_done for all of it, with the building's own alert rules"
    said: List[Tuple[str, str]] = []
    for key, name in (
        ("it_makes", "it makes"),
        ("it_takes_reports", "it takes reports"),
        ("it_remembers", "it remembers"),
    ):
        if can.get(key):
            said.append((name, str(can[key])))
    said += [("it cannot", str(one)) for one in can.get("it_cannot") or ()]
    warned = can.get("warnings") or {}
    if warned.get("an_alert_of_ones_own"):
        said.append(("alerts and warnings", str(warned["an_alert_of_ones_own"])))
    return [
        Entry(
            ASSISTANT,
            f"{name}: {text[:60]}",
            [f"What this assistant can and cannot do. {name}: {text}"[:_TEXT]],
            {name.replace(" ", "_"): text[:400]},
            more,
        )
        for name, text in said
    ]


async def entries(tools: Any, part: Callable[..., Awaitable[Any]]) -> List[Entry]:
    """All of them, each read as a ``by_meaning.part``."""
    from orchestrator.services.concept_resolver import concept_resolver

    from . import abilities, about

    out: List[Entry] = []

    async def _building() -> Sequence[Entry]:
        return of_the_building(await about.look(tools))

    async def _lay_words() -> Dict[str, Any]:
        concepts = await concept_resolver._load_concept_map()
        if not concepts:  # it says so of a store that did not answer
            raise LookupError("none were read")
        return concepts

    async def _readings() -> Sequence[Entry]:
        # The quantities are still found by their own names without the lay words.
        words = await part("lay words", _lay_words, {})
        return of_readings(tools, await tools._map(), words)

    async def _assistant() -> Sequence[Entry]:
        return of_the_assistant(await abilities.look(tools))

    async def _plans() -> Sequence[Entry]:
        from orchestrator.services.floor_plan_registry import get_floor_plan_registry

        def _held() -> List[Tuple[int, str, int]]:
            registry = get_floor_plan_registry()
            read = [registry.load_manifest(b, f) for b, f in registry.list_manifests()]
            return [(m.floor, m.floor_label, len(m.spaces)) for m in read if m and m.spaces]

        return of_floor_plans(await asyncio.get_running_loop().run_in_executor(None, _held))

    async def _kinds() -> Sequence[Entry]:
        book = await tools._map()
        return of_kinds([*book.places.values(), *book.silent.values()])

    for name, read in (
        ("facts", _building),
        ("readings", _readings),
        ("abilities", _assistant),
        ("kinds of things", _kinds),
        ("floor plans", _plans),
    ):
        out += await part(name, read, [])
    return out
