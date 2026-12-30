"""A list of sensors is made into Turtle, whatever kind of id its readings are kept under."""

import pytest
from rdflib import Graph, URIRef

from orchestrator.services.sensor_ttl_generator import generate_timeseries_ttl, parse_sensor_csv

pytestmark = pytest.mark.unit

_NS = "http://example.org/house#"


@pytest.mark.parametrize("held_as", ["0b6b2b5e-3f0a-4c1e-9a53-0f6d2c1d9b11", "AHU1.SAT-01"])
def test_a_sensor_is_linked_to_its_readings(held_as: str) -> None:
    text = f"local_id,brick_class,label,location,uuid\nT1,Temperature_Sensor,Hall,Hall,{held_as}\n"
    rows, _ = parse_sensor_csv(text)
    ttl, _, made = generate_timeseries_ttl(rows, "house_data", _NS)
    graph = Graph().parse(data=ttl, format="turtle")
    kept = URIRef("https://brickschema.org/schema/Brick/ref#hasTimeseriesId")
    assert made == 1
    assert [str(o) for o in graph.objects(None, kept)] == [held_as]
