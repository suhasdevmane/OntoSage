"""What a building made by someone else showed: its clock, its outside, its store and its meter.

A small building was written as a stranger might (American units and times, its own names, ids and
table) and its exports were loaded and asked about. Each test is a fault that came out of it. None
depends on which building is active.
"""

import asyncio
from datetime import datetime, timedelta

import pytest

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Bucket, Stat
from tests.building_files import runner

pytestmark = pytest.mark.unit

NS = "http://example.net/quay#"
#: As the graph store holds it: each thing has the wider classes of its own beside it.
TTL = f"""@prefix q: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> . @prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
q:Quay a brick:Building ; rdfs:label "Quay House" .
q:G a brick:Floor ; rdfs:label "Ground Floor" ; brick:isPartOf q:Quay .
q:Cafe a brick:Cafeteria ; rdfs:label "Quay Cafe" ; brick:isPartOf q:G .
q:AHU-1 a brick:Air_Handling_Unit ; rdfs:label "AHU-1" ; brick:hasLocation q:G .
q:kw a brick:Electric_Power_Sensor ; rdfs:label "Main demand" ; brick:isPointOf q:Quay ; brick:hasUnit unit:KiloW ; ref:hasExternalReference q:r1 .
q:oat a brick:Outside_Air_Temperature_Sensor, brick:Temperature_Sensor ; rdfs:label "Roof air temperature" ; brick:isPointOf q:Quay ; brick:hasUnit unit:DEG_F ; ref:hasExternalReference q:r2 .
q:oat2 a brick:Outside_Air_Temperature_Sensor, brick:Temperature_Sensor ; rdfs:label "AHU-1 intake temperature" ; brick:isPointOf q:AHU-1 ; brick:hasUnit unit:DEG_F ; ref:hasExternalReference q:r3 .
q:oaf a brick:Outside_Air_Flow_Sensor ; rdfs:label "AHU-1 intake flow" ; brick:isPointOf q:AHU-1 ; ref:hasExternalReference q:r4 .
q:r1 ref:hasTimeseriesId "MTR/kW" ; ref:storedAt q:readings .
q:r2 ref:hasTimeseriesId "OA-T" ; ref:storedAt q:readings .
q:r3 ref:hasTimeseriesId "AHU-1/OAT" ; ref:storedAt q:readings .
q:r4 ref:hasTimeseriesId "AHU-1/OAF" ; ref:storedAt q:readings .
"""


class Reader:
    """An hour's figure is the number of the hour, and every hour has six readings."""

    async def stats(self, points, start, end, above=None):
        held = {p.uuid: Stat(36, 1.0, 9.0, 5.0, 180.0, start, end, 0) for p in points}
        return held, {}

    async def buckets(self, points, start, end, seconds):
        self.seconds = seconds
        many = int((end - start).total_seconds() // seconds) + 1
        each = 6 * seconds // 3600
        return {p.uuid: [Bucket(i, each, float(i)) for i in range(many)] for p in points}, {}

    async def newest(self, points, start, end):
        return {}, {}

    async def reached_at(self, point, value, start, end):
        return None

    async def beside(self, point, start, end):
        return None, None

    async def left_out(self, points, start, end):
        return 0


def ask(tool, ttl=TTL, now=datetime(2026, 12, 1, 17, 0), **given):
    from rdflib import Graph

    async def _nothing(_q):
        return []

    cat.invalidate()
    box = tb.Toolbox(
        sparql=runner(Graph().parse(data=ttl, format="turtle")), reader=Reader(), concept_resolve=_nothing, namespace=NS,
        building_id="quay", tz="America/New_York", now=lambda: now,
    )  # fmt: skip
    return asyncio.run(box.call(tool, given)), box


def test_a_day_is_a_day_of_the_calendar_when_the_clocks_change():
    """Cut every 24 hours, November began with two Sundays, and each day after was an hour out."""
    got, box = ask("read_over_time", place="the building", quantity="electric power",
                   start="2026-10-31", end="2026-11-02", every="day")  # fmt: skip
    assert [(r["when"], r["readings"]) for r in got["slices"]] == [
        ("Sat 2026-10-31", 144), ("Sun 2026-11-01", 150), ("Mon 2026-11-02", 144),
    ]  # fmt: skip
    # Hours 24 to 48 are the Sunday's: their mean is 36.
    assert got["slices"][1]["average"] == 36.0 and box._reader.seconds == 3600
    got, box = ask("read_over_time", place="the building", quantity="electric power",
                   start="2026-11-10", end="2026-11-12", every="day")  # fmt: skip
    assert len(got["slices"]) == 3 and box._reader.seconds == 86400  # the store cuts even days


def test_the_outside_is_a_place_where_only_a_sensor_says_so():
    """ "How cold is it outside?" found nothing so named in a building with such a sensor."""
    window = {"start": "2026-11-10", "end": "2026-11-11"}
    got, box = ask("read_period", place="outside", quantity="temperature", **window)
    assert (got["status"], got["place"], got["sensor"]) == ("ok", "Outside", "Roof air temperature")
    # The room count is the building's, and the flow into a unit is no weather.
    assert len(asyncio.run(box._map()).rooms_on(None)) == 1
    got, _ = ask("read_period", place="outside", quantity="air flow", **window)
    assert got["status"] == "nothing_matched"
    # The unit's own intake is read when the building has no other.
    alone = TTL.replace("q:oat a brick:Outside_Air_Temperature_Sensor,", "q:oat a")
    got, _ = ask("read_period", ttl=alone, place="outside", quantity="temperature", **window)
    assert got["sensor"] == "AHU-1 intake temperature"


@pytest.mark.parametrize("first, second", [("electric power", "outside temperature"),
                                           ("outside temperature", "electric power")])  # fmt: skip
def test_the_weather_and_the_meter_are_compared_in_either_order(first, second):
    got, _ = ask("do_they_move_together", place="the building", quantity=first,
                 other_quantity=second, start="2026-11-10", end="2026-11-14")  # fmt: skip
    assert got["status"] == "ok" and got["correlation_r"] == 1.0


def test_what_a_meter_usually_reads_is_the_buildings():
    """No room has the meter, and the answer was that nothing measures it."""
    got, _ = ask("what_is_usual", quantity="electric power", days="Sundays")
    assert (got["status"], got["place"], got["usual"]) == ("ok", "Quay House", 5.0)


# ---------------------------------------------------------------- its store
def test_a_store_that_was_down_is_opened_later_and_never_replaced_by_another(monkeypatch):
    """Its sensors were read in the default store, which has none of them: "no reading"."""
    from orchestrator.services.adapters import registry as reg

    up = []

    class Store:
        async def connect(self):
            if not up:
                raise ConnectionError("no route")

    class Discovery:
        def __init__(self, adapter):
            pass

        async def run(self):
            pass

    async def story():
        held = reg.AdapterRegistry()
        monkeypatch.setattr(held, "_build_adapter", lambda kind, cfg: Store())
        monkeypatch.setattr(reg, "DatabaseSchemaDiscovery", Discovery)
        held._adapters["default"] = other = object()
        await held._open("readings", {"type": "timescaledb"})
        assert held.own("http://example.net/quay#readings") is None
        assert held.get("q:readings") is other  # the older lanes, as before
        up.append(True)
        held.own("q:readings")
        await asyncio.sleep(0)
        assert held.own("q:readings") is None  # not yet: once a minute
        held._tried["readings"] -= reg._TRY_AGAIN_S
        held.own("q:readings")
        await asyncio.gather(*held._opening)
        assert isinstance(held.own("q:readings"), Store)

    asyncio.run(story())


def test_a_table_made_after_the_start_is_found(monkeypatch):
    """What a PostgreSQL server did not answer was kept as "it has no such table"."""
    from orchestrator.services.adapters import postgresql_adapter as pg

    columns = [("tag", "text"), ("logged", "timestamp without time zone"), ("amount", "real")]
    answers = [ConnectionError("starting up"), [], [
        {"table_name": "trends", "column_name": c, "data_type": t} for c, t in columns
    ]]  # fmt: skip

    class Conn:
        def __init__(self, rows):
            self.rows = rows

        async def fetch(self, *_a):
            return self.rows

        async def close(self):
            pass

    async def connect(*_a, **_k):
        now = answers.pop(0)
        if isinstance(now, Exception):
            raise now
        return Conn(now)

    monkeypatch.setattr(pg.asyncpg, "connect", connect)
    own = pg.Columns("tag", "logged", "amount")
    adapter = pg.PostgreSQLAdapter(host="h", user="u", password="p@ss/word", database="d",
                                   table="trends", columns=own)  # fmt: skip
    assert "p%40ss%2Fword@h" in adapter._dsn
    found = [asyncio.run(adapter._detect_narrow()) for _ in range(4)]
    assert found[:2] == [None, None] and found[2] == found[3]
    assert found[2]["value"] == "amount" and not answers
