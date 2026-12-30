"""The lookups on models written the way the standards' own authors write them.

Brick's public example files were run through the lookups on 26 December 2026. They had been
written by other people, and each fault pinned here showed on one of them and on none of this
project's three buildings. The graph below is written for this test in the same style: REC classes
in one word, areas and capacities as small descriptions, a meter that ``meters`` a floor, sensors
hosted by a device, a setpoint beside the sensor, equipment with no stored reading. Types a live
graph infers are NOT added, so the lookups must read the asserted ones.
"""

import asyncio
from datetime import datetime, timedelta

import pytest

from orchestrator.services import design_occupancy
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import tables
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest
from orchestrator.services.modality_units import qudt_unit_display
from tests.building_files import runner

pytestmark = pytest.mark.unit

NS = "http://example.net/villa#"
NOW = datetime(2026, 8, 12, 9, 0)
TTL = f"""@prefix v: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> . @prefix rec: <https://w3id.org/rec#> .
@prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
v:plot a rec:Site ; rdfs:label "14 Mill Lane, the plot" ; rec:hasPart v:villa .
v:villa a rec:Building ; rdfs:label "Mill Lane House" ; rec:hasPart v:l1, v:l2 ; brick:isMeteredBy v:mainmeter ;
  rec:address [ a rec:PostalAddress ; rec:city "Ambleford" ; rec:postalCode "AB1 2CD" ] .
v:l1 a rec:Level ; rdfs:label "Garden storey" ; rec:levelNumber 1 ; rec:hasPart v:cook, v:Room1071 .
v:l2 a rec:RoofLevel ; rdfs:label "Upper storey" ; rec:levelNumber 2 .
v:cook a rec:CookingRoom ; rdfs:label "Scullery" ; rec:area v:cook_area ; rec:capacity v:cook_cap .
v:cook_area a rec:ArchitectureArea ; rec:grossArea 16.0 ; rec:netArea 14.0 .
v:cook_cap a rec:ArchitectureCapacity ; rec:seatingCapacity 6 .
v:Room1071 a rec:ConferenceRoom ; brick:area [ brick:value 215.2782 ; brick:hasUnit unit:FT2 ] .
v:yard a rec:OutdoorSpace ; rdfs:label "Back yard" ; rec:isPartOf v:plot .
v:box a brick:IAQ_Sensor_Equipment ; rdfs:label "Wall box 7" ; rec:locatedIn v:cook ; brick:hosts v:co2, v:ozone .
v:co2 a brick:CO2_Level_Sensor ; rdfs:label "Box 7 CO2" ; brick:hasUnit unit:PPM ; ref:hasExternalReference [ ref:hasTimeseriesId "u-co2" ; ref:storedAt "postgres://somewhere/iaq" ] .
v:ozone a brick:Ozone_Level_Sensor ; rdfs:label "Box 7 ozone" ; brick:hasUnit unit:PPB ; ref:hasExternalReference [ ref:hasTimeseriesId "u-o3" ; ref:storedAt "postgres://somewhere/iaq" ] .
v:yardt a brick:Air_Temperature_Sensor ; rdfs:label "Yard air" ; brick:isPointOf v:yard ; ref:hasExternalReference [ ref:hasTimeseriesId "u-yard" ] .
v:vav a brick:VAV ; rdfs:label "VAV 1071" ; brick:feeds v:Room1071 ; brick:hasPoint v:zt, v:zsp, v:saf .
v:zt a brick:Zone_Air_Temperature_Sensor ; rdfs:label "ZT-1071" ; ref:hasExternalReference [ ref:hasTimeseriesId "u-zt" ] .
v:zsp a brick:Zone_Air_Temperature_Setpoint ; rdfs:label "ZSP-1071" ; ref:hasExternalReference [ ref:hasTimeseriesId "u-zsp" ] .
v:saf a brick:Supply_Air_Flow_Sensor ; rdfs:label "SAF-1071" ; brick:hasUnit unit:FT3-PER-MIN ; ref:hasExternalReference [ ref:hasTimeseriesId "u-saf" ] .
v:ahu a brick:AHU ; rdfs:label "Attic air handler" ; brick:feeds v:vav ; brick:hasPoint v:dat, v:fan .
v:dat a brick:Discharge_Air_Temperature_Sensor ; rdfs:label "AH DAT" ; ref:hasExternalReference [ ref:hasTimeseriesId "u-dat" ] .
v:fan a brick:Fan_Speed_Status ; rdfs:label "AH fan speed" ; ref:hasExternalReference [ ref:hasTimeseriesId "u-fan" ] .
v:rtu a brick:Rooftop_Unit ; rdfs:label "Packaged cooler" ; rec:locatedIn v:l2 ; brick:ratedPowerInput [ brick:value 32 ; brick:hasUnit unit:W ] .
v:mainmeter a brick:Building_Electrical_Meter ; rdfs:label "Incomer" .
v:l1meter a brick:Electrical_Meter ; rdfs:label "Garden storey board" ; brick:meters v:l1 ; brick:hasLocation v:cook .
v:l1kwh a brick:Energy_Sensor ; brick:isPointOf v:l1meter ; brick:hasUnit unit:KiloW-HR ; ref:hasExternalReference [ ref:hasTimeseriesId "u-l1" ] .
v:l2meter a brick:Electrical_Meter ; brick:meters v:l2 ; brick:hasPoint v:l2kw .
v:l2kw a brick:Electric_Power_Sensor ; brick:hasUnit unit:KiloW ; ref:hasExternalReference [ ref:hasTimeseriesId "u-l2" ] .
v:CHW_Supply_Temp a brick:Temperature_Sensor ; ref:hasExternalReference [ ref:hasTimeseriesId "u-chw" ] .
"""


class Reader:
    impossible = 0

    async def newest(self, points, start, end):
        return {p.uuid: Newest(20.0 + len(p.uuid), NOW - timedelta(minutes=2)) for p in points}, {}

    async def beside(self, point, start, end):
        return None, None

    async def left_out(self, points, start, end):
        return 0


@pytest.fixture(autouse=True)
def fresh_copies():
    cat.invalidate()
    reg.invalidate()
    yield
    cat.invalidate()
    reg.invalidate()


@pytest.fixture(scope="module")
def graph():
    from rdflib import Graph

    g = Graph()
    g.parse(data=TTL, format="turtle")
    return g


@pytest.fixture(scope="module")
def book(graph):
    return asyncio.run(cat.Catalogue.load(runner(graph), NS))


@pytest.fixture
def ask(graph):
    async def none():
        return []

    box = tb.Toolbox(
        sparql=runner(graph),
        reader=Reader(),
        record_classes=none,
        namespace=NS,
        building_id="villa",
        tz="UTC",
        now=lambda: NOW,
    )
    return lambda tool, **kw: asyncio.run(box.call(tool, kw))


# --- places --------------------------------------------------------------------------------------


def test_rec_writes_its_kinds_in_one_word(book):
    kinds = {p.local: p.kind for p in book.places.values()}
    assert kinds["cook"] == kinds["Room1071"] == "room"
    assert kinds["l1"] == kinds["l2"] == "floor"


def test_an_amenity_named_for_a_room_is_not_made_one():
    """An amenity of class PrayerRoom became a room of its own when the rule read every class."""
    from rdflib import Graph

    g = Graph()
    g.parse(
        data=f"@prefix v: <{NS}> . v:p a <http://ontosage.org/capabilities#PrayerRoom> .",
        format="turtle",
    )
    assert not asyncio.run(cat.Catalogue.load(runner(g), NS)).places


def test_the_building_is_the_building_and_not_its_plot(book):
    assert book.resolve("the building").said == "Mill Lane House"


def test_a_floor_named_for_something_else_has_the_number_of_its_level(book):
    assert book.resolve("floor 1").said == "Garden storey"
    assert {p.local for p in book.rooms_on(1)} == {"cook", "Room1071"}


def test_a_room_without_a_label_is_called_as_people_call_it(book):
    assert book.resolve("room 1071").said == "Room 1071"


def test_an_outdoor_space_is_the_outside_and_no_room_of_the_building(ask, book):
    assert ask("read_now", place="outside", quantity="temperature")["place"] == "Back yard"
    assert "yard" not in {p.local for p in book.rooms_on(None)}


# --- sensors -------------------------------------------------------------------------------------


def test_a_sensor_hosted_by_a_device_measures_the_room_the_device_is_in(ask):
    for quantity, unit in (("CO2", "ppm"), ("ozone", "ppb")):
        read = ask("read_now", place="the scullery", quantity=quantity)
        assert (read["status"], read["unit"]) == (tb.OK, unit)


def test_what_a_room_is_set_to_is_not_what_it_measures(ask):
    assert ask("read_now", place="room 1071", quantity="temperature")["sensor"] == "ZT-1071"
    for said in ("temperature setpoint", "set point", "target temperature"):
        read = ask("read_now", place="room 1071", quantity=said)
        assert read["sensor"] == "ZSP-1071", said
        assert "not_measured" not in read


def test_a_setpoint_nobody_stores_is_not_read_from_the_sensor_unsaid(ask):
    read = ask("read_now", place="outside", quantity="temperature setpoint")
    assert read["status"] != tb.OK or read.get("sensor") != "Yard air"


def test_supply_air_and_discharge_air_are_one_thing(ask):
    read = ask("read_now", place="attic air handler", quantity="supply air temperature")
    assert read["sensor"] == "AH DAT"


def test_a_machine_without_the_quantity_says_what_it_has(ask):
    read = ask("read_now", place="attic air handler", quantity="vibration")
    assert read["status"] == tb.NOTHING_MATCHED
    assert set(read["points_there"]) == {"AH DAT", "AH fan speed"}


def test_a_meter_counts_for_the_floor_it_meters(ask):
    read = ask("read_now", place="floor 1", quantity="electricity")
    assert (read["status"], read["unit"]) == (tb.OK, "kWh")
    # Brick's own example of submeters gives each floor a power sensor and no energy sensor.
    read = ask("read_now", place="floor 2", quantity="electricity")
    assert (read["status"], read["unit"]) == (tb.OK, "kW")


def test_a_meter_does_not_measure_the_room_it_stands_in(ask):
    # A new building's main meter stood in its plant room, and "how much electricity did the
    # building use in November?" was the average of the plant room's readings: 53,468 kWh, the
    # counter's own figure, where 10,458 had been used.
    assert "average_of_rooms" not in ask("read_now", place="floor 1", quantity="electricity")
    assert ask("read_now", place="Scullery", quantity="electricity")["status"] != tb.OK


def test_a_sensor_in_no_place_at_all_is_the_buildings(ask, book):
    read = ask("read_now", place="the building", quantity="chilled water supply temperature")
    assert read["status"] == tb.OK and "CHW" in read["sensor"]
    assert "CHW_Supply_Temp" in {p.local for p, _at in book.sensors()}


def test_equipment_without_a_reading_is_in_the_building_all_the_same(ask):
    """ "Nothing in the building model is named 'rooftop unit'" was said of its only one."""
    for name in ("packaged cooler", "rooftop unit"):
        read = ask("read_now", place=name, quantity="power")
        assert read["status"] == tb.NOTHING_MATCHED and read["place"] == "Packaged cooler"
    found = ask("find_places", text="packaged cooler")
    assert found["status"] == tb.OK and found["places"][0]["readings"] == "none stored"
    assert found["places"][0]["facts"]["ratedPowerInput"] == "32 W"


def test_what_is_measured_in_a_room_counts_its_zone_and_its_unit(ask):
    told = ask("what_is_measured", place="room 1071")
    assert "temperature" in {q["quantity"] for q in told["quantities"]}


def test_points_of_no_known_quantity_are_listed_by_their_kind(ask):
    assert "fan speed status" in ask("what_is_measured")["readings_of_other_kinds"]


# --- what is stated ------------------------------------------------------------------------------


def test_an_area_is_read_from_its_description_in_square_metres(ask, book):
    held = {cat.local_name(k): v for k, v in book.area_m2.items()}
    assert held == {"cook": 14.0, "Room1071": 20.0}  # the net figure; 215 square feet
    shown = ask("find_places", text="scullery")["places"][0]
    assert shown["area_m2"] == 14.0 and "net area 14" in shown["facts"]["area"]
    _columns, rows = tables.of_rooms(book, None, book.area_m2)
    assert {r["room"]: r["area_m2"] for r in rows}["Scullery"] == 14.0


def test_an_area_in_a_unit_nobody_knows_is_left_out():
    from orchestrator.services.agent import stated

    async def run(_q):
        row = {"s": {"value": "x"}, "v": {"value": "3"}, "u": {"value": "http://u/ACRE"}}
        return {"results": {"bindings": [row]}}

    assert asyncio.run(stated.areas(run)) == ({}, {})


def test_a_capacity_is_read_from_its_description(graph):
    graph.parse(
        data="@prefix brick: <https://brickschema.org/schema/Brick#> . @prefix rec: <https://w3id.org/rec#> ."
        " @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> . rec:CookingRoom rdfs:subClassOf brick:Location .",
        format="turtle",
    )
    held = asyncio.run(design_occupancy.declared_design_occupancy(runner(graph)))
    assert held[NS + "cook"].value == 6


def test_a_us_buildings_units_are_written_as_people_write_them():
    said = {u: qudt_unit_display("http://qudt.org/vocab/unit/" + u) for u in
            ("FT3-PER-MIN", "PERCENT_RH", "GAL_US-PER-MIN", "DEG_F", "HZ")}  # fmt: skip
    assert said == {"FT3-PER-MIN": "cfm", "PERCENT_RH": "%", "GAL_US-PER-MIN": "gal/min",
                    "DEG_F": "°F", "HZ": "Hz"}  # fmt: skip


def test_the_older_link_to_the_readings_is_inferred_from_the_shared_ontology():
    """Brick 1.1 to 1.2 wrote brick:timeseries; every query here reads ref:hasExternalReference."""
    from pathlib import Path

    from rdflib import RDFS, Graph, URIRef

    path = Path(__file__).resolve().parents[1] / "ontology" / "ontosage_schema.ttl"
    g = Graph()
    g.parse(path.as_uri(), format="turtle")
    brick, ref = (
        "https://brickschema.org/schema/Brick#",
        "https://brickschema.org/schema/Brick/ref#",
    )
    for old, new in (
        ("timeseries", "hasExternalReference"),
        ("hasTimeseriesId", "hasTimeseriesId"),
        ("storedAt", "storedAt"),
    ):
        assert (URIRef(brick + old), RDFS.subPropertyOf, URIRef(ref + new)) in g


@pytest.mark.parametrize(
    "asked, classes, name, theirs",
    [
        ("supply air temperature", ("Point",), "AHU1.SAT", True),
        ("discharge air temperature", ("Temperature_Sensor",), "ahu1_dat", True),
        # A building that writes "_sat_" in the name of every point it stores.
        ("air flow", ("Water_Flow_Sensor",), "Floor0_sat_water_flow_rate", False),
        ("server room temperature", ("CO2_Level_Sensor",), "Server Room R2_sat_co2", False),
        ("supply temperature", ("Temperature_Sensor",), "R2_sat_temperature", False),
        # How warm the light looks is no temperature of the room, unless it is what was asked.
        ("room temperature", ("Color_Temperature_Sensor",), "Room 2 light", False),
        ("colour temperature", ("Colour_Temperature_Sensor",), "Room 2 light", True),
    ],
)
def test_three_letters_are_a_temperature_only_where_the_name_leaves_it_open(
    asked, classes, name, theirs
):
    assert tb._Words(asked, tuple(asked.split())).matches(classes, name) is theirs


def test_words_every_point_found_is_named_with_are_not_left_out(ask):
    """ "Bin fill level" went to other sensors, the word "bin" being in no quantity's name."""
    from rdflib import Graph

    g = Graph()
    g.parse(
        data=f"""@prefix v: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> . @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
v:b a brick:Building ; rdfs:label "Mill Lane House" ; brick:hasPart v:l1 .
v:l1 a brick:Floor ; rdfs:label "Floor 1" .
v:t1 a brick:Zone_Air_Temperature_Sensor ; rdfs:label "Attic temperature north" ; brick:isPointOf v:l1 ; ref:hasExternalReference [ ref:hasTimeseriesId "u-1" ] .
v:t2 a brick:Zone_Air_Temperature_Sensor ; rdfs:label "Attic temperature south" ; brick:isPointOf v:l1 ; ref:hasExternalReference [ ref:hasTimeseriesId "u-2" ] .
""",
        format="turtle",
    )

    async def none():
        return []

    box = tb.Toolbox(
        sparql=runner(g),
        reader=Reader(),
        record_classes=none,
        namespace=NS,
        building_id="villa",
        tz="UTC",
        now=lambda: NOW,
    )
    specs = asyncio.run(box._specs("attic temperature"))
    assert [s.name for s in specs] == ["temperature"]
    assert not asyncio.run(box._more_than_is_measured("attic temperature"))


def test_a_room_says_which_equipment_stands_in_it(ask):
    """It said none was listed: the model says it of the machines, and not of the room."""
    room = ask("find_places", text="scullery")["places"][0]
    assert room["equipment_in_it"] == ["Garden storey board", "Wall box 7"]
    assert "equipment_that_serves_it" not in room
    # Equipment without one stored reading stands there all the same.
    assert ask("find_places", text="Upper storey")["places"][0]["equipment_in_it"] == [
        "Packaged cooler"
    ]


def test_a_room_says_which_equipment_serves_it(ask):
    assert ask("find_places", text="Room1071")["places"][0]["equipment_that_serves_it"] == [
        "VAV 1071"
    ]


def test_a_room_given_as_the_floor_is_that_room(ask):
    """'Equipment' on the floor 'Plant room' was refused, or answered with four of the eight."""
    for text in ("equipment", ""):
        got = ask("find_places", text=text, floor="Scullery")
        assert [p["name"] for p in got["places"]] == ["Scullery"], text


def test_a_kind_of_machine_is_every_machine_of_it_with_or_without_readings():
    """Two air handling units, one without a stored reading: the rooms of one were given as all."""
    from rdflib import Graph

    g = Graph()
    g.parse(data=TTL, format="turtle")
    g.update(
        "PREFIX v: <http://example.net/villa#> PREFIX brick: <https://brickschema.org/schema/Brick#> "
        "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> INSERT DATA { "
        "v:ahu a brick:Air_Handling_Unit ; rdfs:label 'AHU 1' . "
        "v:ahu2 a brick:Air_Handling_Unit ; rdfs:label 'AHU 2' ; brick:feeds v:l1, v:l2 }"
    )
    book = asyncio.run(cat.Catalogue.load(runner(g), NS))
    first = [book.places[NS + "ahu"]]
    assert [p.local for p in book.others_of_the_kind("air handling unit", first)] == ["ahu2"]
    assert not book.others_of_the_kind("AHU 1", first)  # one machine, by its own name
    assert not book.others_of_the_kind("scullery", [book.places[NS + "cook"]])
