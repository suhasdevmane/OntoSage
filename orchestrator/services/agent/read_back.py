"""What was understood of a building's files, and what a manager should put right.

A building manager supplies a model, a list of stores and some settings, and then finds out by
asking questions which of it was read. This says it before the first question: the building, its
floors and rooms, how many sensors are in a known place, what each unlabelled sensor is TAKEN to
read in, and which stores no reading can come from. It reads the same map the lookups use
(``catalogue``), so what it counts is what a question can reach, not what a file contains.

Nothing here names a building, and nothing is stored: run it again after every change.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Collection, Dict, Iterable, List, Mapping, Optional, Sequence

from orchestrator.services.store_names import READ, cannot_be_read
from shared.utils import get_logger

from . import catalogue as cat
from . import opening

logger = get_logger(__name__)

#: How much a finding costs: nothing can be answered, wrong answers are likely, or fewer answers.
STOPS, MISLEADS, NARROWS = "stops", "misleads", "narrows"
_ORDER = (STOPS, MISLEADS, NARROWS)
_EXAMPLES = 5
#: A share of the rooms or sensors below which a gap is the model's and not a few odd ones.
_MOST = 0.9
#: Quantities that are read in one unit here and in another elsewhere.
_DIFFERS = frozenset({"temperature", "pressure", "volumetric_flow", "volume", "energy", "power"})
_SAYS_NOTHING = frozenset({"Point", "Sensor", "Setpoint", "Status", "Command", "Alarm"})


def _finding(weight: str, what: str, do: str, of: Iterable[str] = ()) -> Dict[str, Any]:
    names = sorted({str(n) for n in of})
    out: Dict[str, Any] = {"weight": weight, "what": what, "do": do}
    if names:
        out["for_example"] = names[:_EXAMPLES]
    return out


def _places(book: cat.Catalogue, plans: int) -> List[Dict[str, Any]]:
    """What is wrong with the building, its floors and its rooms."""
    out: List[Dict[str, Any]] = []
    rooms, floors = book.rooms_on(None), book.floors()
    if book.whole() is None:
        out.append(
            _finding(
                STOPS if not rooms else MISLEADS,
                "no building was found",
                "give the building itself a type, brick:Building, and an rdfs:label",
            )
        )
    if not rooms:
        out.append(
            _finding(
                STOPS,
                "no room was found",
                "give each room a type that is a kind of brick:Room or rec:Room",
            )
        )
        return out
    numbers = Counter(f.floor for f in floors if f.floor is not None)
    unnumbered = [f.said for f in floors if f.floor is None]
    if unnumbered:
        out.append(
            _finding(
                NARROWS,
                f"{len(unnumbered)} of {len(floors)} floors have no number",
                "put the number in the floor's label (Floor 2) or in rec:levelNumber",
                unnumbered,
            )
        )
    twice = [f"floor {n}" for n, times in numbers.items() if times > 1]
    if twice:
        out.append(
            _finding(
                MISLEADS,
                f"{len(twice)} floor numbers belong to more than one floor",
                "describe each floor once, or say in its label how it differs",
                twice,
            )
        )
    adrift = [r.said for r in rooms if r.floor is None]
    if adrift:
        out.append(
            _finding(
                NARROWS,
                f"{len(adrift)} of {len(rooms)} rooms are on no known floor",
                "link each room to its floor with brick:isPartOf",
                adrift,
            )
        )
    named = Counter(r.said for r in rooms)
    same = [n for n, times in named.items() if times > 1]
    if same:
        out.append(
            _finding(
                MISLEADS,
                f"{len(same)} names are each given to more than one room",
                "give each room an rdfs:label of its own",
                same,
            )
        )
    sized = [r for r in rooms if book.area_m2.get(r.iri)]
    if not plans and len(sized) < _MOST * len(rooms):
        out.append(
            _finding(
                NARROWS,
                f"{len(rooms) - len(sized)} of {len(rooms)} rooms state no floor area",
                "add brick:area with its unit, or supply floor plans (DWG): a figure for each m2 "
                "and 'the largest room' need it",
            )
        )
    return out


def _taken_for(point: cat.Point) -> str:
    """The unit an answer would print for a sensor, whoever said it."""
    from .toolbox import Toolbox

    return Toolbox._unit(point, ())


def _sensors(
    book: cat.Catalogue, stores: Optional[Collection[str]], unlinked: Sequence[str]
) -> List[Dict[str, Any]]:
    """What is wrong with the sensors: their readings, their place, their unit, their kind."""
    from orchestrator.services.aggregate_support import resolve_unit, unit_in_round_brackets
    from orchestrator.services.units import quantity_kind

    out: List[Dict[str, Any]] = []
    points = list(book.points.values())
    if unlinked and points:
        out.append(
            _finding(
                NARROWS,
                f"{len(unlinked)} sensors are in the model and are linked to no stored readings",
                "give each ref:hasExternalReference with ref:hasTimeseriesId and ref:storedAt",
                unlinked,
            )
        )
    if not points:
        return [
            _finding(
                STOPS,
                (
                    f"none of the {len(unlinked)} sensors in the model is linked to stored readings"
                    if unlinked
                    else "there are no sensors in the model"
                ),
                "give each sensor ref:hasExternalReference with ref:hasTimeseriesId (the id its "
                "readings are stored under) and ref:storedAt (the store)",
            )
        ]
    by_store = Counter(p.store for p in points)
    if by_store.get(""):
        lost = [p.local for p in points if not p.store]
        out.append(
            _finding(
                STOPS if len(lost) == len(points) else MISLEADS,
                f"{len(lost)} sensors do not say which store holds their readings",
                "add ref:storedAt, naming a key of database_registry.yaml",
                lost,
            )
        )
    if stores is not None:
        known = set(stores)
        for store, n in sorted(by_store.items()):
            if isinstance(stores, Mapping) and cannot_be_read(stores.get(store)):
                out.append(
                    _finding(
                        STOPS if n == len(points) else MISLEADS,
                        f"{n} sensors are stored at '{store}', of a type that questions about "
                        "readings cannot use yet",
                        f"keep them in one of these: {', '.join(k for k in READ if k != 'mysql_narrow')}",
                    )
                )
            if store and store not in known:
                out.append(
                    _finding(
                        STOPS if n == len(points) else MISLEADS,
                        f"{n} sensors are stored at '{store}', which is not a registered store",
                        f"add '{store}' to database_registry.yaml, or name a registered store "
                        "in ref:storedAt",
                    )
                )
    whole = book.whole()
    loose = {p.iri for p in book.attached.get(whole.iri, ())} if whole is not None else set()
    placed = {p.iri for held in book.at.values() for p in held}
    placed |= {
        p.iri for iri, held in book.attached.items() if whole and iri != whole.iri for p in held
    }
    nowhere = [p.local for p in points if p.iri in loose and p.iri not in placed]
    if nowhere:
        out.append(
            _finding(
                NARROWS,
                f"{len(nowhere)} of {len(points)} sensors are in no room, floor or piece of "
                "equipment, and are read as the building's",
                "add brick:isPointOf or brick:hasLocation to each",
                nowhere,
            )
        )
    # Only where countries and makers differ: everyone counts people as people.
    # A colour temperature is in kelvin everywhere, and a unit in the label is a stated one.
    taken: Counter = Counter()
    assumed: List[str] = []
    for p in points:
        unit = "" if resolve_unit(p.unit, p.label)[0] else _taken_for(p)
        kind = quantity_kind(unit)
        if kind not in _DIFFERS or unit == "K" or unit_in_round_brackets(p.label, unit):
            continue
        taken[(kind.replace("volumetric_", ""), unit)] += 1
        assumed.append(p.local)
    if taken:
        read_as = ", ".join(f"{n} {kind} as {u}" for (kind, u), n in taken.most_common(8))
        out.append(
            _finding(
                MISLEADS,
                f"{sum(taken.values())} of {len(points)} sensors state no unit and are taken to "
                f"read in the usual one: {read_as}",
                "if any of these is wrong, say so once in building.yaml, for example "
                'units: {temperature: "°F"}, or add brick:hasUnit to the sensors',
                assumed,
            )
        )
    known_kinds = [p for p in points if set(p.classes) - _SAYS_NOTHING]
    if len(known_kinds) < len(points):
        vague = [p.local for p in points if not set(p.classes) - _SAYS_NOTHING]
        out.append(
            _finding(
                NARROWS,
                f"{len(vague)} of {len(points)} sensors have only a general class (Sensor, Point), "
                "so what they measure is known from their names alone",
                "give each the Brick class of its quantity, such as brick:CO2_Level_Sensor",
                vague,
            )
        )
    shared = [u for u, n in Counter(p.uuid for p in points).items() if n > 1]
    if shared:
        out.append(
            _finding(
                MISLEADS,
                f"{len(shared)} stored series are each given to more than one sensor",
                "give each sensor the id of its own readings",
                shared,
            )
        )
    return out


def of_the_map(
    book: cat.Catalogue,
    stores: Optional[Collection[str]] = None,
    unlinked: Sequence[str] = (),
    plans: int = 0,
) -> Dict[str, Any]:
    """What was read of a building and what to put right, from the lookups' own map.

    ``stores`` are the entries of the building's database_registry.yaml by key, or the keys alone;
    None when not known, and then nothing is said of them. ``unlinked`` are sensors without stored readings, and ``plans``
    the floor plans supplied, which rooms are measured from.
    """
    whole, rooms, floors = book.whole(), book.rooms_on(None), book.floors()
    points = list(book.points.values())
    in_rooms = [r for r in rooms if book.choose(cat.Match(cat.FOUND, r.said, [r]), [_Any()])]
    measured = Counter(q for p in points for q in book.quantities_of(p))
    findings = [*_places(book, plans), *_sensors(book, stores, unlinked)]
    findings.sort(key=lambda f: _ORDER.index(f["weight"]))
    return {
        "building": whole.said if whole else "",
        "floors": len(floors),
        "rooms": len(rooms),
        "rooms_with_a_reading": len(in_rooms),
        "equipment": sum(1 for p in book.places.values() if p.kind == "equipment")
        + len(book.silent),
        "sensors_with_readings": len(points),
        "sensors_without": len(unlinked),
        "quantities": {q: n for q, n in measured.most_common()},
        "stores": dict(Counter(p.store for p in points).most_common()),
        "to_put_right": findings,
    }


class _Any:
    """Every quantity: whether a room is measured at all."""

    name = label = ""
    by_name = False

    @staticmethod
    def matches(classes: Sequence[str], text: str) -> bool:
        return True


#: Whatever is a sensor or a setpoint by its class's name and has no link to readings.
_UNLINKED = """
SELECT DISTINCT ?p ?c WHERE {
  ?p a ?c .
  FILTER(REGEX(STR(?c), "(Sensor|Setpoint)$") && STRSTARTS(STR(?p), "%s"))
  FILTER NOT EXISTS { ?p <https://brickschema.org/schema/Brick/ref#hasExternalReference> ?r }
  FILTER NOT EXISTS { ?p <https://brickschema.org/schema/Brick#timeseries> ?t }
}"""


async def read_back(
    sparql: Any,
    namespace: str,
    stores: Optional[Collection[str]] = None,
    building_id: Optional[str] = None,
    plans: int = 0,
    book: Optional[cat.Catalogue] = None,
) -> Dict[str, Any]:
    """``of_the_map`` for a graph: of the map already in memory, or read afresh."""
    from .toolbox import Toolbox

    book = book or await cat.Catalogue.load(sparql, namespace)
    box = Toolbox(
        sparql=sparql,
        reader=None,
        record_classes=None,
        namespace=namespace,
        building_id=building_id or "",
        tz="UTC",
    )
    book.quantities = box._known_specs()
    rows = cat.bindings(await sparql(_UNLINKED % namespace)) if namespace else []
    unlinked = sorted({cat.local_name(r["p"]) for r in rows})
    report = of_the_map(book, stores, unlinked, plans)
    hours = await opening.Hours.load(sparql, namespace) if namespace else opening.Hours()
    report["opening_hours"] = opening.in_words(hours.week) if hours.week else ""
    if hours.week is None and book.places:
        report["to_put_right"].append(_no_hours(hours.text))
    return report


def _no_hours(text: str) -> Dict[str, Any]:
    """What to do about opening hours that are not recorded, or not understood."""
    do = (
        "set them on the Opening hours page of the console, days and then times. In the model it is "
        'ontosage:openingHours "Mon-Fri 07:00-19:00; Sat 09:00-13:00" on the building'
    )
    if text:
        return _finding(NARROWS, f'the opening hours are not understood: "{text[:120]}"', do)
    return _finding(
        NARROWS, "no opening hours are recorded, so nobody is told when it is not open", do
    )


def in_words(report: Dict[str, Any]) -> str:
    """The report as plain text for a building manager."""
    r = report
    lines = [
        f"Building: {r['building'] or '(not found)'}",
        f"{r['floors']} floors, {r['rooms']} rooms ({r['rooms_with_a_reading']} with a reading), "
        f"{r['equipment']} pieces of equipment, {r['sensors_with_readings']} sensors with stored "
        f"readings and {r['sensors_without']} without",
    ]
    if r.get("opening_hours"):
        lines.append(f"Open: {r['opening_hours']}")
    if r["quantities"]:
        shown = list(r["quantities"].items())[:20]
        lines.append("Measured: " + ", ".join(f"{q.replace('_', ' ')} ({n})" for q, n in shown))
    if r["stores"]:
        lines.append(
            "Stores: " + ", ".join(f"{s or '(none)'} ({n})" for s, n in r["stores"].items())
        )
    if r.get("record_documents"):
        lines.append("Records: " + "; ".join(r["record_documents"]))
    title = {
        STOPS: "Nothing can be answered until this is put right",
        MISLEADS: "Answers may be wrong",
        NARROWS: "Fewer questions can be answered",
    }
    for weight in _ORDER:
        found = [f for f in r["to_put_right"] if f["weight"] == weight]
        if not found:
            continue
        lines += ["", title[weight] + ":"]
        for f in found:
            eg = f" (such as {', '.join(f['for_example'])})" if f.get("for_example") else ""
            lines += [f"  - {f['what']}{eg}", f"    To do: {f['do']}"]
    if not r["to_put_right"]:
        lines += ["", "Nothing to put right."]
    return "\n".join(lines)
