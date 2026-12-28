"""Readings of a kind the quantity map does not list, added to a building by its files alone.

Two small sources were given to a building as its manager would give them: the meter at the mains
supply (voltage, current, power factor, frequency) and a station on the roof. Before any question
was put to the running system, half of the plain ways to ask for them found nothing, or something
else. Each test is one of those. None depends on which building is active.
"""

import asyncio
from datetime import datetime

import pytest

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest
from tests.building_files import runner
from tests.test_agent_toolbox import Reader

pytestmark = pytest.mark.unit

NS = "http://example.net/mill#"
NOW = datetime(2026, 12, 1, 17, 0)
HEAD = f"""@prefix m: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> . @prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
m:Mill a brick:Building ; rdfs:label "The Mill" .
m:F1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf m:Mill .
m:Roof a brick:Rooftop, brick:Floor ; rdfs:label "Mill roof" ; brick:isPartOf m:Mill .
m:R a brick:Room ; rdfs:label "Room 1.07" ; brick:isPartOf m:F1 .
m:Main a brick:Building_Electrical_Meter, brick:Electrical_Meter, brick:Equipment ; rdfs:label "Main meter" ; brick:isPartOf m:Mill .
m:Fan a brick:Fan, brick:Equipment ; rdfs:label "Extract fan" ; brick:hasLocation m:F1 .
m:Stand a brick:IAQ_Sensor_Equipment, brick:Equipment ; rdfs:label "Outdoor air station" ; brick:hasLocation m:Roof .
"""
#: (id, classes as the store holds them, label, on, unit, reading)
POINTS = [
    ("v1", "Voltage_Sensor", "Voltage, phase 1", "Main", "V", 239.1),
    ("v2", "Voltage_Sensor", "Voltage, phase 2", "Main", "V", 238.0),
    ("i1", "Current_Sensor", "Load, phase 1", "Main", "A", 120.5),
    ("pf", "Power_Factor_Sensor", "PF", "Main", "UNITLESS", 0.95),
    ("hz", "Frequency_Sensor", "Supply frequency", "Main", "HZ", 49.98),
    ("fz", "Frequency_Sensor", "Extract fan drive frequency", "Fan", "HZ", 31.0),
    ("o3", "Ozone_Level_Sensor Air_Quality_Sensor", "Ozone", "Stand", "PPB", 24.0),
    ("co", "Outside_Air_CO2_Sensor CO2_Sensor Air_Quality_Sensor", "CO2, roof", "Stand", "PPM", 431.0),
    ("rc", "CO2_Level_Sensor CO2_Sensor Air_Quality_Sensor", "Room 1.07 CO2", "R", "PPM", 700.0),
    ("rv", "TVOC_Level_Sensor Air_Quality_Sensor", "Room 1.07 TVOC", "R", "PPB", 120.0),
]  # fmt: skip


def _ttl(points):
    out = [HEAD]
    for name, classes, label, on, unit, _value in points:
        kinds = ", ".join(f"brick:{c}" for c in classes.split() + ["Sensor", "Point"])
        out.append(
            f'm:{name} a {kinds} ; rdfs:label "{label}" ; brick:isPointOf m:{on} ; '
            f"brick:hasUnit unit:{unit} ; ref:hasExternalReference m:r_{name} .\n"
            f'm:r_{name} ref:hasTimeseriesId "id-{name}" ; ref:storedAt m:readings .\n'
        )
    return "".join(out)


def _box(points=POINTS):
    from rdflib import Graph

    async def _nothing(_q):
        return []

    cat.invalidate()
    return tb.Toolbox(
        sparql=runner(Graph().parse(data=_ttl(points), format="turtle")),
        reader=Reader(newest={f"id-{p[0]}": Newest(p[5], NOW) for p in points}),
        concept_resolve=_nothing, namespace=NS, building_id="mill", tz="Europe/London", now=lambda: NOW,
    )  # fmt: skip


def now(place, quantity, points=POINTS):
    return asyncio.run(_box(points).call("read_now", {"place": place, "quantity": quantity}))


@pytest.mark.parametrize(
    "said, sensor, value",
    [
        ("voltage", "Voltage, phase 1", 239.1),
        ("mains voltage", "Voltage, phase 1", 239.1),
        ("electric current", "Load, phase 1", 120.5),
        ("supply frequency", "Supply frequency", 49.98),
        ("power factor", "PF", 0.95),
    ],
)
def test_what_the_one_meter_measures_is_the_buildings(said, sensor, value):
    """ "It has no sensor for voltage as a whole", with the meter that has one named beside it."""
    got = now("the building", said)
    assert (got["status"], got["sensor"], got["value"]) == ("ok", sensor, value)
    assert got["place"] == "Main meter"


def test_every_phase_is_there():
    others = now("the building", "voltage")["other_sensors_there"]
    assert [(x["sensor"], x["value"]) for x in others] == [("Voltage, phase 2", 238.0)]


def test_the_mains_frequency_is_not_that_of_a_fans_drive():
    got = now("the building", "mains frequency")
    assert got["sensor"] == "Supply frequency" and "other_sensors_there" not in got


def test_a_power_factor_is_no_power():
    """The quantity map reads "power" in it, and a building with power meters answered with one."""
    power = ("kw", "Electric_Power_Sensor", "Main power", "Main", "KiloW", 88.0)
    assert now("the building", "power factor", [*POINTS, power])["value"] == 0.95
    assert now("Main meter", "power", [*POINTS, power])["value"] == 88.0


def test_a_station_on_the_roof_measures_the_outside():
    """Brick has a class for the CO2 of the outside air and none for its ozone."""
    for said, value in (("ozone", 24.0), ("CO2", 431.0)):
        got = now("outside", said)
        assert (got["place"], got["value"]) == ("Outside", value)
    parts = now("outside", "air quality")["made_of"]
    assert {(p["quantity"], p["value"]) for p in parts} == {("co2", 431.0), ("ozone", 24.0)}


def test_one_new_sensor_does_not_answer_for_the_air_of_every_room():
    """Ozone on the roof is an air quality sensor of no listed quantity: the rooms had lost theirs."""
    parts = now("Room 1.07", "air quality")["made_of"]
    assert {p["quantity"] for p in parts} == {"co2", "tvoc"}


def test_what_an_outdoor_place_does_not_measure_is_read_at_the_station():
    garden = ("rain", "Rainfall_Sensor", "Rain gauge", "Garden", "MilliM", 2.0)
    more = _ttl([*POINTS, garden]) + (
        'm:Garden a brick:Outdoor_Area ; rdfs:label "Garden" ; brick:isPartOf m:Mill .\n'
    )
    from rdflib import Graph

    box = _box([*POINTS, garden])
    cat.invalidate()
    box._sparql = runner(Graph().parse(data=more, format="turtle"))
    got = asyncio.run(box.call("read_now", {"place": "outside", "quantity": "ozone"}))
    assert (got["status"], got["value"]) == ("ok", 24.0)


NOTES = """# Supply and outdoor air

## Electricity supply
- The supply voltage is held between 216.2 V and 253.0 V on each phase. It is the operator's range.
- The supply frequency is held between 49.5 Hz and 50.5 Hz.
- The power factor should be at least 0.95. Below 0.95 the supplier charges for reactive power.
- The boiler room is kept below 30 C.

## Outdoor air
- Outdoor ozone should be below 60 ppb over eight hours.
"""


@pytest.mark.parametrize(
    "question, place, quantity, says",
    [
        ("Is the mains voltage right?", "building", "voltage", "216.2 V and 253.0 V"),
        ("Is the power factor good enough?", "Main meter", "power factor", "at least 0.95"),
        ("Is the mains frequency normal?", "building", "mains frequency", "49.5 Hz"),
        ("Is the ozone outside too high?", "outside", "ozone", "below 60 ppb"),
        ("What is the mains voltage?", "building", "voltage", None),  # nothing is judged
        ("Is Room 1.07 too warm?", "Room 1.07", "tvoc", None),  # no rule is written for it
    ],
)
def test_a_rule_that_names_a_quantity_judges_it_wherever_it_is_read(
    question, place, quantity, says, monkeypatch
):
    from orchestrator.services.agent import passages, should_be

    monkeypatch.setattr(should_be, "_read", lambda _b: passages.of_text(NOTES, "supply notes"))
    tools = _box()
    tools.question = question
    got = asyncio.run(tools.call("read_now", {"place": place, "quantity": quantity}))
    said = " ".join(s["says"] for s in got.get("the_buildings_documents_say", []))
    assert (says in said) if says else not said
    assert "boiler" not in said
