"""What the agent's tools read from a store, and the readings that are not measurements.

Plan of 24 December 2026, step S1 (BUG-1776). One room's humidity stream held 13 rows of a
99999 sentinel; averaged with the rest they said the room was at 437 per cent, and nothing in the
new tools objected. The declared physical range was in the ontology and the older lanes read it.
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from rdflib import Graph

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent.readings import StoreReader
from tests.building_files import runner

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
TTL = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix unit: <http://qudt.org/vocab/unit/> .
@prefix o: <http://ontosage.org/capabilities#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
brick:Temperature_Sensor o:measuresQuantityKind o:AirTemperature ; rdfs:subClassOf brick:Sensor .
brick:Water_Temperature_Sensor o:measuresQuantityKind o:WaterTemperature ;
  rdfs:subClassOf brick:Temperature_Sensor .
o:AirTemperature o:physicalMin -30 ; o:physicalMax 70 ; o:physicalUnit "degC" .
o:WaterTemperature o:physicalMin -10 ; o:physicalMax 120 ; o:physicalUnit "degC" .
b:R1 a brick:Room ; rdfs:label "Room 1" .
b:air a brick:Temperature_Sensor ; brick:hasLocation b:R1 ; ref:hasExternalReference b:r1 .
b:water a brick:Temperature_Sensor , brick:Water_Temperature_Sensor ; brick:hasLocation b:R1 ;
  brick:hasUnit unit:DEG_C ; ref:hasExternalReference b:r2 .
b:fahrenheit a brick:Temperature_Sensor ; brick:hasLocation b:R1 ; brick:hasUnit unit:DEG_F ;
  ref:hasExternalReference b:r3 .
b:other a brick:Gas_Sensor ; brick:hasLocation b:R1 ; ref:hasExternalReference b:r4 .
b:r1 ref:hasTimeseriesId "u-air" ; ref:storedAt b:s .
b:r2 ref:hasTimeseriesId "u-water" ; ref:storedAt b:s .
b:r3 ref:hasTimeseriesId "u-f" ; ref:storedAt b:s .
b:r4 ref:hasTimeseriesId "u-other" ; ref:storedAt b:s .
"""
START, END = datetime(2026, 9, 1), datetime(2026, 9, 2)


@pytest.fixture(scope="module")
def book():
    graph = Graph()
    graph.parse(data=TTL, format="turtle")
    return asyncio.run(cat.Catalogue.load(runner(graph), NS))


def test_a_point_carries_the_range_of_its_most_specific_class(book):
    band = {p.local: p.band for p in book.points.values()}
    assert band["air"] == (-30.0, 70.0)
    assert band["water"] == (-10.0, 120.0)  # a heating flow at 72 °C is ordinary
    assert band["other"] is None


def test_a_range_is_put_in_the_unit_of_the_sensor(book):
    """72 °F is a comfortable room and lies above 70 °C."""
    band = next(p for p in book.points.values() if p.local == "fahrenheit").band
    assert band == pytest.approx((-22.0, 158.0))


class Store:
    """A narrow MySQL store that keeps every statement it is sent."""

    adapter_type = SimpleNamespace(value="mysql")
    table = "readings"

    def __init__(self, rows):
        self.rows, self.sql = rows, []

    async def execute_query(self, sql, *args, **kwargs):
        self.sql.append(sql)
        return SimpleNamespace(success=True, rows=self.rows, data=self.rows, error=None)


def test_the_store_is_asked_to_leave_them_out(book, monkeypatch):
    """The range goes into the statement; nothing is loaded here to be filtered."""
    from orchestrator.services import aggregate_lane as lane

    seen = {}

    async def fake(adapter, uuids, window, limit, bands=None):
        seen["bands"] = bands
        return [
            lane.SensorAgg("u-air", n=4, minimum=20.0, maximum=22.0, total=84.0, excluded=2)
        ], []

    monkeypatch.setattr(lane, "run_aggregates", fake)
    points = [book.by_uuid[u] for u in ("u-air", "u-f")]
    reader = StoreReader(lambda store: Store([]))
    found, failed = asyncio.run(reader.stats(points, START, END))
    assert seen["bands"]["u-air"] == (-30.0, 70.0) and not failed
    assert seen["bands"]["u-f"] == pytest.approx((-22.0, 158.0))
    assert found["u-air"].mean == 21.0 and found["u-air"].left_out == 2
    assert asyncio.run(reader.left_out(points, START, END)) == 2
    assert asyncio.run(reader.left_out([book.by_uuid["u-other"]], START, END)) == 0


def test_a_newest_reading_outside_the_range_is_marked(book, monkeypatch):
    from orchestrator.services import aggregate_lane as lane

    async def fake(adapter, uuids, window):
        return [lane.SensorLatest(u, 99999.0, START) for u in uuids], []

    monkeypatch.setattr(lane, "run_latest", fake)
    points = [book.by_uuid[u] for u in ("u-air", "u-other")]
    found, _ = asyncio.run(StoreReader(lambda store: Store([])).newest(points, START, END))
    assert not found["u-air"].possible
    assert found["u-other"].possible  # no range is declared, which is not evidence of a fault


def test_the_readings_beside_a_gap_are_one_step_each_way(book):
    """BUG-1921: the whole series was summarised to say when it has readings."""
    from orchestrator.services import aggregate_lane as lane

    class Sides(Store):
        async def execute_query(self, sql, *args, **kwargs):
            await super().execute_query(sql)
            rows = [{"ts": START}] if "DESC" in sql else []
            return SimpleNamespace(success=True, rows=rows, data=rows, error=None)

    store = Sides([])
    window = lane.Window("2026-09-01 00:00:00", "2026-09-02 00:00:00", "")
    held = asyncio.run(lane.readings_beside(store, "00000001-aaaa", window))
    assert held == (START, None) and len(store.sql) == 2
    assert all("LIMIT 1" in sql and "SUM(" not in sql for sql in store.sql)
    assert "< '2026-09-01" in store.sql[0] and "> '2026-09-02" in store.sql[1]


def test_a_store_that_cannot_be_asked_leaves_the_gap_unexplained(book):
    reader = StoreReader(lambda _s: None)
    assert asyncio.run(reader.beside(book.by_uuid["u-air"], START, END)) == (None, None)


@pytest.mark.parametrize(
    "of, impossible, possible",
    [
        ("Power_Factor_Sensor", 45.5, 0.96),
        ("Voltage_Sensor", -3.0, 0.0),  # no voltage at all is a power cut, and is a reading
        ("Frequency_Sensor", 4000.0, 49.98),
        ("Current_Sensor", 99999.0, 120.0),
    ],
)
def test_the_supply_of_electricity_has_physical_ranges_too(of, impossible, possible):
    """A generator without a range for it wrote a power factor of 45.5, ready to be told."""
    from pathlib import Path

    from rdflib import Graph, Namespace

    ons = Namespace("http://ontosage.org/capabilities#")
    brick = Namespace("https://brickschema.org/schema/Brick#")
    g = Graph()
    g.parse(Path(__file__).resolve().parents[1] / "ontology/measurand_kinds.ttl")
    [kind] = g.objects(brick[of], ons.measuresQuantityKind)
    low, high = (float(g.value(kind, ons[p])) for p in ("physicalMin", "physicalMax"))
    assert not low <= impossible <= high and low <= possible <= high
