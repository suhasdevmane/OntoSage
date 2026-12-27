"""The floor of a space is the one its building states, never an even share (BUG-1793)."""

import pytest
from rdflib import RDF, Graph, Namespace

from scripts.generate_spatial_topology import (
    load,
    local,
    spread,
    stated_floor,
    topology,
    turtle,
)
from tests.building_files import folder_of, namespace_of

pytestmark = pytest.mark.unit

BRICK = Namespace("https://brickschema.org/schema/Brick#")
NS = "http://example.org/anywhere#"

HEAD = """
@prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix b: <http://example.org/anywhere#> .
b:low a brick:Floor . b:high a brick:Floor .
"""
SENSOR = "b:P.{0}.Temp a brick:Zone_Air_Temperature_Sensor ; ref:hasExternalReference [] .\n"


def _graph(body: str) -> Graph:
    return Graph().parse(data=HEAD + body, format="turtle")


def test_a_zones_floor_is_its_rooms_floor():
    """The zone says nothing; the room in it does, in either direction."""
    graph = _graph(
        "b:Z1 a brick:HVAC_Zone ; brick:hasPart b:Z1_room . b:Z1_room a brick:Room ;"
        " brick:isPartOf b:high .\n"
        "b:Z2 a brick:HVAC_Zone . b:Z2_room a brick:Room ; brick:isPartOf b:Z2 ."
        " b:low brick:hasPart b:Z2_room .\n" + SENSOR.format("Z1") + SENSOR.format("Z2")
    )
    located, on_floor, unstated = topology(graph, NS)
    assert located == {"P.Z1.Temp": "Z1", "P.Z2.Temp": "Z2"}
    assert on_floor == {"Z1": "high", "Z2": "low"}
    assert unstated == []


def test_a_space_nobody_places_is_reported_and_not_placed():
    """No statement, or two that disagree, is no floor; the old script gave it a share."""
    graph = _graph(
        "b:Z1 a brick:HVAC_Zone .\n"
        "b:Z2 a brick:HVAC_Zone ; brick:isPartOf b:low , b:high .\n"
        + SENSOR.format("Z1")
        + SENSOR.format("Z2")
    )
    _, on_floor, unstated = topology(graph, NS)
    assert on_floor == {} and unstated == ["Z1", "Z2"]
    placed = spread(unstated, ["low", "high"])
    assert placed == {"Z1": "low", "Z2": "high"}
    text = turtle("any", NS, {}, placed, unstated)
    assert text.count("placed evenly, not stated") == 2


def test_only_sensors_that_state_no_place_are_joined():
    graph = _graph(
        "b:Z1 a brick:HVAC_Zone ; brick:isPartOf b:low .\n"
        "b:P.Z1.Set a brick:Zone_Air_Temperature_Setpoint ; ref:hasExternalReference [] .\n"
        "b:P.Z1.CO2 a brick:CO2_Level_Sensor ; ref:hasExternalReference [] ;"
        " brick:hasLocation b:Z1 .\n" + SENSOR.format("Z1")
    )
    assert set(topology(graph, NS)[0]) == {"P.Z1.Temp"}


@pytest.mark.parametrize("building", ["bldg2", "bldg3"])
def test_the_shipped_files_agree_with_the_buildings_own_rooms(building):
    """What each building's file says of a floor is what its other files say."""
    folder = folder_of(building)
    if folder is None:
        pytest.skip(f"{building} is not on this machine")
    path = folder / f"{building}_spatial_topology.ttl"
    shipped = Graph().parse(path)
    own = load(folder)
    floors = {f for f in own.subjects(RDF.type, BRICK.Floor)}
    rows = list(shipped.subject_objects(BRICK.isPartOf))
    assert rows and str(rows[0][0]).startswith(namespace_of(folder))
    wrong = [local(s) for s, floor in rows if stated_floor(own, s, floors) != floor]
    assert wrong == []
