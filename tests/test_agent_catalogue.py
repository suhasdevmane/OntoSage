"""The building map the tool loop asks: what a name means, what is measured there, which answers.

Plan of 24 December 2026, v3, step S1. The second half runs over the three buildings' OWN files
in memory. It is the check that would have caught BUG-1761 before any building was swapped: the
loop's first version found CO2 and humidity in none of the rooms of two buildings, because a
room and its HVAC zone share a name there and it read whichever came first.
"""

import asyncio
import re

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
    subjects,
)

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
BRICK = "https://brickschema.org/schema/Brick#"
REF = "https://brickschema.org/schema/Brick/ref#"

TTL = f"""@prefix b: <{NS}> . @prefix brick: <{BRICK}> . @prefix ref: <{REF}> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ontosage: <http://ontosage.org/capabilities#> .
b:Tower a brick:Building ; rdfs:label "The Tower" .
b:L7 a brick:Floor ; rdfs:label "Level 7" ; brick:isPartOf b:Tower .
b:L0 a brick:Floor ; rdfs:label "Ground Floor (0)" ; brick:isPartOf b:Tower .
b:RM731_room a brick:Room ; brick:isPartOf b:RM731, b:L7 .
b:RM731 a brick:HVAC_Zone, brick:Space ; brick:hasPart b:RM731_room ; brick:isPartOf b:L7 .
b:Room7.32 a brick:Office ; rdfs:label "Room 7.32 — Seminar Suite" ; brick:isPartOf b:L7 .
b:Room7.33 a brick:Office ; rdfs:label "Room 7.33 — Quiet Room" ; brick:isPartOf b:L7 .
b:ExitA a brick:Space ; rdfs:label "Fire Exit" ; brick:isPartOf b:L7 .
b:ExitB a brick:Space ; rdfs:label "Fire Exit" ; brick:isPartOf b:L0 .
b:Pump1 a brick:Pump ; rdfs:label "Pump 1" .
b:t_zone a brick:Zone_Air_Temperature_Sensor ; brick:isPointOf b:RM731 ; ref:hasExternalReference b:r1 .
b:c_room a brick:CO2_Level_Sensor ; brick:hasLocation b:RM731_room ; ref:hasExternalReference b:r2 .
b:t32_a a brick:Air_Temperature_Sensor ; rdfs:label "A" ; brick:hasLocation b:Room7.32 ; ref:hasExternalReference b:r3 .
b:t32_b a brick:Air_Temperature_Sensor ; rdfs:label "B" ; brick:hasLocation b:Room7.32 ; ref:hasExternalReference b:r4 .
b:p1 a brick:Water_Temperature_Sensor ; ref:hasExternalReference b:r5 .
b:Pump1 brick:hasPoint b:p1 .
b:r1 ref:hasTimeseriesId "00000001" ; ref:storedAt b:store_a .
b:r2 ref:hasTimeseriesId "00000002" ; ref:storedAt b:store_a .
b:r3 ref:hasTimeseriesId "00000003" ; ref:storedAt b:store_a .
b:r4 ref:hasTimeseriesId "00000004" ; ref:storedAt b:store_b .
b:r5 ref:hasTimeseriesId "00000005" ; ref:storedAt b:store_a .
"""


UNITS = """@prefix qudt: <http://qudt.org/schema/qudt/> . @prefix unit: <http://qudt.org/vocab/unit/> .
b:t_zone brick:hasUnit "L/s" . b:c_room brick:hasUnit "PPM" ; qudt:hasUnit unit:PPM .
b:t32_a qudt:hasUnit unit:DEG_C . b:t32_b brick:hasUnit unit:L-PER-SEC .
"""


def test_a_unit_is_read_whole_and_from_either_vocabulary():
    units = {p.local: p.unit for p in build(UNITS).points.values()}
    assert units["t_zone"] == "L/s"  # it was told as "s"
    assert (units["c_room"], units["t32_a"], units["t32_b"]) == ("PPM", "DEG_C", "L-PER-SEC")
    assert units["p1"] == ""


def build(extra: str = "") -> cat.Catalogue:
    from rdflib import Graph

    graph = Graph()
    graph.parse(data=TTL + extra, format="turtle")
    return asyncio.run(cat.Catalogue.load(runner(graph), NS))


@pytest.fixture(scope="module")
def tower():
    return build()


def picked(book, place, quantity):
    return [c.point.local for c in book.choose(book.resolve(place), sb.detect_quantities(quantity))]


EXTRA = """
b:Lab1 a brick:Laboratory ; rdfs:label "Room 7.40 — Research Laboratory" ; brick:isPartOf b:L7 .
b:Lab2 a brick:Laboratory ; rdfs:label "Room 7.41 — Wet Lab" ; brick:isPartOf b:L7 .
b:Lab3 a brick:Laboratory ; rdfs:label "Room 0.40 — Teaching Laboratory" ; brick:isPartOf b:L0 .
b:north-Zone a brick:Space ; brick:isPartOf b:L7 .
b:Garden a brick:Outdoor_Area, brick:Space ; rdfs:label "Weather mast" .
b:Roof a brick:Outdoor_Area ; rdfs:label "Green roof" .
b:w1 a brick:Outside_Air_Temperature_Sensor ; brick:hasLocation b:Garden ; ref:hasExternalReference b:r9 .
b:d1 a brick:Damper ; rdfs:label "Outside air damper 1" ; brick:isPartOf b:L7 .
b:r9 ref:hasTimeseriesId "00000009" ; ref:storedAt b:store_a .
"""


@pytest.fixture(scope="module")
def annexe():
    return build(EXTRA)


def test_the_short_word_for_a_laboratory_is_any_laboratory(annexe):
    """ "The lab" fitted the two rooms with "Lab" in their names, in a building with 71 of them."""
    match = annexe.resolve("the lab")
    assert match.status == cat.SEVERAL
    assert {p.local for p in match.candidates} == {"Lab1", "Lab2", "Lab3"}


def test_a_kind_on_a_floor_is_that_kind_and_not_the_floor(annexe):
    assert {p.local for p in annexe.resolve("the lab on floor 7").candidates} == {"Lab1", "Lab2"}
    assert annexe.resolve("ground floor lab").main.local == "Lab3"
    # Words that name nothing on the floor leave the floor itself.
    assert annexe.resolve("the north side of floor 7").main.local == "L7"
    assert annexe.resolve("the whole of level 7").main.local == "L7"


def test_a_space_that_calls_itself_a_zone_is_not_a_room(annexe):
    """BUG-1857: six such zones shared their sensors with the rooms in them and were ranked too."""
    assert annexe.resolve("north zone").main.kind == "zone"
    assert "north-Zone" not in {p.local for p in annexe.rooms_on(None)}
    assert "ExitA" in {p.local for p in annexe.rooms_on(None)}


@pytest.mark.parametrize("said", ["outside", "outdoors", "the weather"])
def test_outside_is_the_one_outdoor_place_with_readings(annexe, said):
    """BUG-1848: it fitted every damper that lets outside air in, and none of them is the weather."""
    assert annexe.resolve(said).main.local == "Garden"
    assert "Garden" not in {p.local for p in annexe.rooms_on(None)}


def test_every_sensor_is_counted_once_with_its_place():
    from rdflib import Graph

    g = Graph()
    typed = " ".join(f"b:{n} a brick:Sensor ." for n in ("t_zone", "c_room", "t32_a", "t32_b"))
    g.parse(data=TTL + typed, format="turtle")
    book = asyncio.run(cat.Catalogue.load(runner(g), NS))
    assert len(book.sensors()) == 5  # with p1, which is in no place: a sensor by its class
    warm = book.sensors(sb.detect_quantities("temperature"))
    assert {(p.local, at.floor) for p, at in warm} == {("t_zone", 7), ("t32_a", 7), ("t32_b", 7)}


# --- what a name means ------------------------------------------------------------------------


@pytest.mark.parametrize("said", ["RM731", "rm731", "room RM731", "Zone RM731", "RM731_room"])
def test_a_room_and_the_zone_with_its_name_are_one_place(tower, said):
    match = tower.resolve(said)
    assert match.status == cat.FOUND
    assert {p.local for p in match.places} == {"RM731_room", "RM731"}


def test_the_room_leads_unless_the_zone_was_asked_for(tower):
    assert tower.resolve("RM731").main.kind == "room"
    assert tower.resolve("Zone RM731").main.kind == "zone"


@pytest.mark.parametrize("said", ["Room 7.32", "7.32", "room 7.32", "Room 7.32 — Seminar Suite"])
def test_a_room_is_found_by_its_number_or_its_full_label(tower, said):
    match = tower.resolve(said)
    assert match.status == cat.FOUND and match.main.local == "Room7.32"


def test_a_descriptive_name_is_found_and_said_back(tower):
    match = tower.resolve("the seminar suite")
    assert match.main.local == "Room7.32" and "Room 7.32" in match.note


def test_a_bare_number_that_names_no_room_is_the_floor_of_that_number():
    """ "Zone 5" was asked back as a fire exit, a server room or a telecoms room of floor 5."""
    book = build(
        """
b:X1 a brick:Space ; rdfs:label "Fire Exit 7 North" ; brick:isPartOf b:L7 .
b:X2 a brick:Space ; rdfs:label "Fire Exit 7 South" ; brick:isPartOf b:L7 .
b:X3 a brick:Space ; rdfs:label "Store 3 East" ; brick:isPartOf b:L7 .
b:X4 a brick:Space ; rdfs:label "Store 3 West" ; brick:isPartOf b:L7 .
"""
    )
    for said in ("Zone 7", "room 7"):
        match = book.resolve(said)
        assert match.status == cat.FOUND and match.main.local == "L7", said
        assert "read as floor 7" in match.note
    assert book.resolve("room 3").status == cat.SEVERAL  # no floor has that number


def test_two_places_with_one_name_are_a_question_and_never_the_first(tower):
    match = tower.resolve("fire exit")
    assert match.status == cat.SEVERAL and match.main is None
    assert {p.local for p in match.candidates} == {"ExitA", "ExitB"}


def test_a_name_the_building_does_not_hold_is_nothing(tower):
    assert tower.resolve("Room 7.99").status == cat.NONE
    assert tower.resolve("").status == cat.NONE
    assert "no floor 4" in tower.resolve("floor 4").note


@pytest.mark.parametrize(
    "said, floor",
    [("floor 7", "L7"), ("level 7", "L7"), ("7th floor", "L7"), ("the ground floor", "L0")],
)
def test_floors_are_found_by_number_and_by_word(tower, said, floor):
    assert tower.resolve(said).main.local == floor


def test_the_building_and_equipment_are_places_too(tower):
    assert tower.resolve("the building").main.local == "Tower"
    assert tower.resolve("pump 1").main.kind == "equipment"


def test_rooms_on_a_floor_are_its_rooms_and_not_its_zones(tower):
    assert [r.local for r in tower.rooms_on(7)] == ["ExitA", "RM731_room", "Room7.32", "Room7.33"]
    assert tower.rooms_on(3) == []


# --- what is measured there, and which series answers ------------------------------------------


def test_a_room_has_its_own_points_and_its_zones(tower):
    assert picked(tower, "RM731", "CO2") == ["c_room"]
    assert picked(tower, "RM731", "temperature") == ["t_zone"]
    assert picked(tower, "Zone RM731", "CO2") == ["c_room"]


def test_equipment_points_are_reached_through_has_point(tower):
    points = [p.local for p, _ in tower.points_of(tower.resolve("pump 1"))]
    assert points == ["p1"]


def test_with_no_stated_order_both_series_are_returned(tower):
    assert sorted(picked(tower, "Room 7.32", "temperature")) == ["t32_a", "t32_b"]


def test_the_building_says_which_store_answers_first():
    ranked = build("b:store_b ontosage:seriesAuthorityRank 1 .\n")
    assert picked(ranked, "Room 7.32", "temperature") == ["t32_b", "t32_a"]
    other = build("b:store_a ontosage:seriesAuthorityRank 1 .\n")
    assert picked(other, "Room 7.32", "temperature") == ["t32_a", "t32_b"]


def test_a_rooms_own_point_comes_before_its_zones_when_the_order_is_level():
    both = build(
        "b:t_room a brick:Air_Temperature_Sensor ; brick:hasLocation b:RM731_room ; "
        "ref:hasExternalReference b:r9 .\n"
        'b:r9 ref:hasTimeseriesId "00000009" ; ref:storedAt b:store_a .\n'
    )
    assert picked(both, "RM731", "temperature") == ["t_room", "t_zone"]


# --- the kept copy ------------------------------------------------------------------------------


class Copy:
    def __init__(self, tag, age):
        import time

        self.tag, self.loaded_at = tag, time.monotonic() - age


async def _count_unknown():
    return None


def test_a_stale_copy_is_served_while_a_fresh_one_is_read():
    kept = cat.Kept("t", lambda c: True, _count_unknown)
    reads = []

    async def scenario():
        async def load():
            reads.append(1)
            return Copy(f"copy{len(reads)}", cat.MAX_AGE_S + 1 if len(reads) == 1 else 0)

        first = await kept.get("k", load)
        second = await kept.get("k", load)  # stale: still the first copy, refresh started
        await asyncio.sleep(0.01)
        third = await kept.get("k", load)
        kept.forget()
        fourth = await kept.get("k", load)
        return first.tag, second.tag, third.tag, fourth.tag

    assert asyncio.run(scenario()) == ("copy1", "copy1", "copy2", "copy3")


@pytest.mark.parametrize(
    "counts, age, expected",
    [
        ([5, 5], cat.MAX_AGE_S + 1, "copy2"),  # nothing added or removed: not read again
        ([5, 6], cat.MAX_AGE_S + 1, "copy3"),  # a statement was added
        ([None, None], cat.MAX_AGE_S + 1, "copy3"),  # the graph would not say
        ([5, 5], cat.LONGEST_AGE_S + 1, "copy3"),  # an edit may leave the count unchanged
    ],
)
def test_a_stale_copy_is_read_again_only_when_the_graph_has_changed(counts, age, expected):
    """BUG-1824: every quarter of an hour the whole building was read again, unchanged."""
    left, reads = list(counts), []

    async def count():
        return left.pop(0)

    kept = cat.Kept("t", lambda c: True, count)

    async def scenario():
        async def load():
            reads.append(1)
            return Copy(f"copy{len(reads)}", age if len(reads) < 3 else 0)

        await kept.get("k", load)  # the first read, whose count nobody asked
        for _ in range(2):
            await kept.get("k", load)
            await asyncio.sleep(0.01)
        return kept._held["k"].tag

    assert asyncio.run(scenario()) == expected


# --- the three buildings' own files ------------------------------------------------------------

_PLACED = (BRICK + "hasLocation", BRICK + "isPointOf")


@pytest.fixture(scope="module", params=BUILDINGS)
def real(request):
    folder = folder_of(request.param)
    if folder is None:
        pytest.skip(f"{request.param}'s files are not here")
    graph = graph_of(folder, request.param)
    book = asyncio.run(cat.Catalogue.load(runner(graph), namespace_of(folder)))
    return request.param, graph, book


def test_every_room_is_found_by_the_name_a_person_would_say(real):
    _name, _graph, book = real
    rooms = book.rooms_on(None)
    assert len(rooms) > 40
    said = [r.said for r in rooms]
    for room in rooms:
        match = book.resolve(room.said)
        if match.status == cat.SEVERAL:
            assert said.count(room.said) > 1, f"{room.said} is one room and was read as several"
        else:
            assert match.status == cat.FOUND and room.local in {p.local for p in match.places}


@pytest.mark.parametrize(
    "quantity, classes",
    [
        ("CO2", r"CO2"),
        ("humidity", r"Humidity"),
        ("temperature", r"^(Zone_Air|Air)_Temperature_Sensor$"),
        ("light level", r"Illuminance"),
        ("people", r"Occupancy_Count"),
    ],
)
def test_a_quantity_placed_on_a_room_is_found_from_the_rooms_name(real, quantity, classes):
    """The expectation is read from the triples directly, not through the map under test."""
    from rdflib import RDF, URIRef

    name, graph, book = real
    specs = sb.detect_quantities(quantity)
    missed, held = [], 0
    for room in book.rooms_on(None):
        match = book.resolve(room.said)
        if match.status != cat.FOUND:
            continue
        stored = [
            p
            for p in subjects(graph, _PLACED, URIRef(room.iri))
            if (p, URIRef(REF + "hasExternalReference"), None) in graph
        ]
        if any(re.search(classes, local(t)) for p in stored for t in graph.objects(p, RDF.type)):
            held += 1
            if not book.choose(match, specs):
                missed.append(room.said)
    assert held > 0, f"{name} places no {quantity} sensor on a room"
    assert missed == []


def test_every_room_but_the_unplaced_has_a_floor(real):
    _name, _graph, book = real
    rooms = book.rooms_on(None)
    assert sum(r.floor is None for r in rooms) <= 0.05 * len(rooms)


def _map(*named):
    book = cat.Catalogue()
    for iri, kind, label in named:
        place = cat.Place(iri, kind, label)
        place.names = {cat.tokens(label), cat.tokens(iri)}
        book.places[iri] = place
    return book


CODED = _map(
    ("RM101", "zone", ""),
    ("RM101_room", "room", "RM101 room"),
    ("RM007B", "room", "RM007B storage"),
    ("RM027", "room", "RM027 room"),
    ("RM209A", "room", "RM209A"),
    ("RM209B", "room", "RM209B"),
    ("AHU01", "equipment", "AHU01"),
    ("Seminar", "room", "Room 7.31"),
)


@pytest.mark.parametrize(
    "said, meant",
    [
        ("room 101", "RM101_room"),
        ("Room 101", "RM101_room"),
        ("101", "RM101_room"),
        ("office 101", "RM101_room"),
        ("R101", "RM101_room"),
        ("room 27", "RM027"),
        ("room 027", "RM027"),
        ("room 7B", "RM007B"),
        ("AHU 1", "AHU01"),
        ("AHU-01", "AHU01"),
    ],
)
def test_a_room_is_found_by_the_number_people_say(said, meant):
    """Rooms coded RM101 were "not in the building model" to everybody who said "room 101"."""
    match = CODED.resolve(said)
    assert (match.status, match.main.iri) == (cat.FOUND, meant)
    assert said in match.note


@pytest.mark.parametrize(
    "said", ["room 102", "room 1", "AHU 2", "chiller 1", "room 7.32", "desk 27"]
)
def test_a_number_nothing_has_is_still_not_found(said):
    assert CODED.resolve(said).status == cat.NONE


def test_a_number_two_rooms_share_is_asked_back():
    match = CODED.resolve("room 209")
    assert match.status == cat.SEVERAL
    assert {p.iri for p in match.candidates} == {"RM209A", "RM209B"}


def test_every_coded_room_of_the_buildings_is_found_by_its_bare_number(real):
    """Whatever letters a building puts before its room numbers."""
    _name, _graph, book = real
    numbers = {}
    for room in book.rooms_on(None):
        for letters, zeros, digits, tail in {c for n in room.names for c in cat.codes(n)}:
            if len(zeros + digits) >= 3:
                numbers.setdefault(f"{zeros}{digits}{tail}", set()).add(room.iri)
    for number, rooms in numbers.items():
        match = book.resolve(f"room {number}")
        assert match.status in (cat.FOUND, cat.SEVERAL), number
        if match.status == cat.FOUND and len(rooms) == 1:
            assert match.main.iri in rooms, number


def test_a_building_asked_for_twice_at_once_is_read_once():
    """BUG-2380: the start and the first question each read it, 30 s for what takes ten."""
    from types import SimpleNamespace

    reads = []

    async def load():
        reads.append(1)
        await asyncio.sleep(0.02)
        return SimpleNamespace(loaded_at=0.0)

    async def both():
        kept = cat.Kept("t", lambda c: True, _count_unknown)
        first = asyncio.ensure_future(kept.get("a", load))
        given_up = asyncio.ensure_future(kept.get("a", load))
        await asyncio.sleep(0)
        given_up.cancel()  # a turn that is dropped does not take the reading with it
        return await first

    assert asyncio.run(both()) is not None
    assert len(reads) == 1


def test_a_reading_that_fails_is_made_again():
    from types import SimpleNamespace

    tries = []

    async def load():
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("the graph is not up yet")
        return SimpleNamespace(loaded_at=0.0)

    async def twice():
        kept = cat.Kept("t", lambda c: True, _count_unknown)
        with pytest.raises(RuntimeError):
            await kept.get("a", load)
        return await kept.get("a", load)

    assert asyncio.run(twice()) is not None
    assert len(tries) == 2
