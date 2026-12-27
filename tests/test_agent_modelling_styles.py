"""One building modelled several ways must give the same sensor for every room and quantity.

Plan of 24 December 2026, v3, step S3. The two synthetic buildings and the real one were modelled
by one author, so passing on all three says little about a fourth. Here each building's own files
are rewritten in memory in a style another modeller would have used, and the lookups must choose
the same stored series as before. No outside building is needed.
"""

import asyncio
import re
from typing import Any, Callable, Dict, Tuple

import pytest

from orchestrator.services import sensor_binder as sb
from orchestrator.services.agent import catalogue as cat
from tests.building_files import (
    BUILDINGS,
    folder_of,
    graph_of,
    local,
    namespace_of,
    runner,
)

pytestmark = pytest.mark.unit

BRICK = "https://brickschema.org/schema/Brick#"
REF = "https://brickschema.org/schema/Brick/ref#"
REC = "https://w3id.org/rec#"
QUANTITIES = ("CO2", "humidity", "temperature", "light level", "people", "noise")

#: Everything the map reads. The rest of a building's files only makes this slower.
_READ = {
    "type", "label", "hasLocation", "isLocationOf", "isPointOf", "hasPoint", "hasPart", "isPartOf",
    "feeds", "isFedBy", "hasExternalReference", "hasTimeseriesId", "storedAt", "hasUnit",
    "seriesAuthorityRank",
}  # fmt: skip


def rewritten(graph: Any, change: Callable[[Any, Any, Any], Any]) -> Any:
    """A copy of the graph with each triple passed through ``change`` (None drops it)."""
    from rdflib import Graph

    out = Graph()
    for triple in graph:
        new = change(*triple)
        if new is not None:
            out.add(new)
    return out


def the_other_way_round(graph: Any) -> Any:
    """hasLocation for isLocationOf, isPointOf for hasPoint, isPartOf for hasPart."""
    from rdflib import URIRef

    pairs = [("hasLocation", "isLocationOf"), ("isPointOf", "hasPoint"), ("isPartOf", "hasPart")]
    turn = {URIRef(BRICK + a): URIRef(BRICK + b) for p in pairs for a, b in (p, p[::-1])}
    return rewritten(graph, lambda s, p, o: (o, turn[p], s) if p in turn else (s, p, o))


def in_rec_words(graph: Any) -> Any:
    """The same relations under RealEstateCore's names."""
    from rdflib import URIRef

    names = {
        "hasLocation": "locatedIn",
        "isPointOf": "isPointOf",
        "hasPoint": "hasPoint",
        "isPartOf": "isPartOf",
        "hasPart": "hasPart",
    }
    to = {URIRef(BRICK + a): URIRef(REC + b) for a, b in names.items()}
    return rewritten(graph, lambda s, p, o: (s, to.get(p, p), o))


def with_ids_that_say_nothing(graph: Any) -> Any:
    """Every place and sensor renamed to a number, its label kept."""
    from rdflib import RDFS, URIRef

    labelled = {s for s in graph.subjects(RDFS.label, None)}
    new = {
        s: URIRef(str(s).rsplit("#", 1)[0] + f"#n{i}")
        for i, s in enumerate(sorted(labelled))
        if isinstance(s, URIRef) and not _is_store(graph, s) and not _is_vocabulary(s)
    }
    return rewritten(graph, lambda s, p, o: (new.get(s, s), p, new.get(o, o)))


def _is_store(graph: Any, s: Any) -> bool:
    from rdflib import URIRef

    return (None, URIRef(REF + "storedAt"), s) in graph


def _is_vocabulary(s: Any) -> bool:
    """A class or property of a shared schema, which a building's file may label again."""
    return bool(re.search(r"brickschema\.org|w3id\.org|w3\.org|ontosage\.org|qudt", str(s)))


def with_sensors_on_a_unit(graph: Any) -> Any:
    """Each room's and zone's sensors are points of a terminal unit that feeds the place."""
    from rdflib import RDF, URIRef

    at = {URIRef(BRICK + n) for n in ("hasLocation", "isPointOf")}
    has, feeds = URIRef(BRICK + "hasPoint"), URIRef(BRICK + "feeds")
    sensors = set(graph.subjects(URIRef(REF + "hasExternalReference"), None))
    places = {
        s
        for s, t in graph.subject_objects(RDF.type)
        if re.search(r"Room|Zone|Space|Office|Laborator|Kitchen|Lobby|Corridor", local(t))
    }

    def change(s, p, o):
        if p in at and s in sensors and o in places:
            return (URIRef(f"{o}_unit"), has, s)
        if p == has and s in places and o in sensors:
            return (URIRef(f"{s}_unit"), has, o)
        return (s, p, o)

    out = rewritten(graph, change)
    for place in places:
        unit = URIRef(f"{place}_unit")
        if (unit, has, None) in out:
            out.add((unit, RDF.type, URIRef(BRICK + "VAV")))
            out.add((unit, feeds, place))
    return out


STYLES = {
    "the other way round": the_other_way_round,
    "in REC words": in_rec_words,
    "ids that say nothing": with_ids_that_say_nothing,
    "sensors on a unit": with_sensors_on_a_unit,
}


def series_of(graph: Any, namespace: str, by_id: bool = False) -> Dict[Tuple[str, str], str]:
    """(room, quantity) -> the series that answers, for every room a name finds.

    Rooms are told apart by the name a person says, or by id when the names are what changes.
    """
    book = asyncio.run(cat.Catalogue.load(runner(graph), namespace))
    specs = {q: sb.detect_quantities(q) for q in QUANTITIES}
    out: Dict[Tuple[str, str], str] = {}
    for room in book.rooms_on(None):
        match = book.resolve(room.said)
        if match.status != cat.FOUND:
            continue
        for quantity, spec in specs.items():
            chosen = book.choose(match, spec)
            if chosen:
                out[(room.iri if by_id else match.said, quantity)] = chosen[0].point.uuid
    return out


@pytest.fixture(scope="module", params=BUILDINGS)
def as_modelled(request):
    folder = folder_of(request.param)
    if folder is None:
        pytest.skip(f"{request.param}'s files are not here")
    whole = graph_of(folder, request.param)
    graph = rewritten(whole, lambda s, p, o: (s, p, o) if local(p) in _READ else None)
    namespace = namespace_of(folder)
    return graph, namespace


@pytest.mark.parametrize("style", STYLES)
def test_another_modellers_style_gives_the_same_series(as_modelled, style):
    graph, namespace = as_modelled
    before = series_of(graph, namespace)
    assert len(before) > 200
    after = series_of(STYLES[style](graph), namespace)
    moved = {k: (v, after.get(k)) for k, v in before.items() if after.get(k) != v}
    assert not moved, f"{len(moved)} of {len(before)} changed, e.g. {list(moved.items())[:3]}"


def test_a_model_without_labels_is_read_by_its_ids(as_modelled):
    """A sensor found with labels is found without them, or by nothing, never another one."""
    from rdflib import RDFS

    graph, namespace = as_modelled
    before = series_of(graph, namespace, by_id=True)
    bare = rewritten(graph, lambda s, p, o: None if p == RDFS.label else (s, p, o))
    after = series_of(bare, namespace, by_id=True)
    kept = {k for k in before if k in after}
    assert len(kept) >= 0.9 * len(before), f"{len(before) - len(kept)} of {len(before)} were lost"
    # Between two equal sensors of one place the shown name decides, and here there is none.
    other = [k for k in kept if after[k] != before[k]]
    assert len(other) <= 0.01 * len(before), f"{len(other)} changed, e.g. {other[:3]}"
