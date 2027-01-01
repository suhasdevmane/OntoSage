"""The tool loop's lookups: by name, one place at a time, and always saying WHICH nothing.

Plan of 24 December 2026, v3, step S1. The graph is a small one in memory, the store reader and
the live log are fakes, and no test depends on which building is active. The faults each test
pins were measured on the keyed benchmark or on the other two buildings' files: BUG-1746 to
BUG-1748, BUG-1761 to BUG-1766.
"""

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from orchestrator.services import record_registry as rr
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Bucket, Newest, Stat
from tests.building_files import runner

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
O = "http://ontosage.org/capabilities#"
TTL = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> . @prefix o: <{O}> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:Tower a brick:Building ; rdfs:label "The Tower" .
b:L7 a brick:Floor ; rdfs:label "Level 7" ; brick:isPartOf b:Tower .
b:Room7.31 a brick:Office ; rdfs:label "Room 7.31 — Office" ; brick:isPartOf b:L7 ; o:roomCapacity "4" .
b:Room7.32 a brick:Conference_Room ; rdfs:label "Room 7.32 — Meeting Room" ; brick:isPartOf b:L7 .
b:Room7.33 a brick:Conference_Room ; rdfs:label "Room 7.33 — Meeting Room" ; brick:isPartOf b:L7 .
b:t31 a brick:Air_Temperature_Sensor ; rdfs:label "T31" ; brick:hasLocation b:Room7.31 ; ref:hasExternalReference b:r1 .
b:t31b a brick:Air_Temperature_Sensor ; rdfs:label "T31b" ; brick:hasLocation b:Room7.31 ; ref:hasExternalReference b:r2 .
b:t32 a brick:Air_Temperature_Sensor ; rdfs:label "T32" ; brick:hasLocation b:Room7.32 ; ref:hasExternalReference b:r3 .
b:t33 a brick:Air_Temperature_Sensor ; rdfs:label "T33" ; brick:hasLocation b:Room7.33 ; ref:hasExternalReference b:r4 .
b:o31 a brick:Occupancy_Count_Sensor ; rdfs:label "Room 7.31 occupancy [persons]" ; brick:hasLocation b:Room7.31 ; ref:hasExternalReference b:r5 .
b:r1 ref:hasTimeseriesId "00000001" ; ref:storedAt b:main_store .
b:r2 ref:hasTimeseriesId "00000002" ; ref:storedAt b:other_store .
b:r3 ref:hasTimeseriesId "00000003" ; ref:storedAt b:main_store .
b:r4 ref:hasTimeseriesId "00000004" ; ref:storedAt b:main_store .
b:r5 ref:hasTimeseriesId "00000005" ; ref:storedAt b:main_store .
b:main_store o:seriesAuthorityRank 1 .
b:DR-1 a o:DoorHardware ; rdfs:label "Reception turnstile" ; o:recordId "DR-1" ; o:recordStatus "active" ; o:lastTestedOn "2026-08-12" ; o:effectiveFrom "2026-09-01" .
b:DR-2 a o:DoorHardware ; rdfs:label "Loading bay shutter" ; o:recordId "DR-2" ; o:recordStatus "active" ; o:lastTestedOn "2026-06-16" ; o:effectiveFrom "2026-09-01" .
b:EV-1 a o:EvacuationProvision ; rdfs:label "Refuge point north" ; o:recordId "EV-1" ; o:recordStatus "active" ; o:provisionState "defective" ; o:effectiveFrom "2026-09-01" .
b:EV-2 a o:EvacuationProvision ; rdfs:label "Refuge point south" ; o:recordId "EV-2" ; o:recordStatus "active" ; o:provisionState "ready" ; o:effectiveFrom "2026-09-01" .
b:WO-9 a o:WorkOrder ; rdfs:label "Reader fault" ; o:recordId "WO-9" ; o:recordStatus "open" ; o:primarySystem "DR-1" ; o:effectiveDate "2026-10-02" ; o:effectiveFrom "2026-09-01" .
b:WO-8 a o:WorkOrder ; rdfs:label "Hinge" ; o:recordId "WO-8" ; o:recordStatus "closed" ; o:primarySystem "DR-2" ; o:effectiveDate "2026-10-09" ; o:effectiveFrom "2026-09-01" .
"""
NOW = datetime(2026, 8, 12, 9, 0)  # UTC; 10:00 in the building
DAY = datetime(2026, 8, 11, 8, 0)
WINDOW = {"start": "2026-08-11T09:00", "end": "2026-08-11T12:00"}


def stat(mean, low=None, high=None, n=36, above=0):
    return Stat(n, low if low is not None else mean - 1, high if high is not None else mean + 1,
                mean, mean * n, DAY, DAY + timedelta(hours=3), above)  # fmt: skip


class Reader:
    """Readings by series id; records what it was asked for."""

    def __init__(self, stats=None, newest=None, buckets=None, failed=None, beside=None):
        self._stats, self._newest = stats or {}, newest or {}
        self._buckets, self._failed, self._beside = buckets or {}, failed or {}, beside
        self.asked = []
        self.impossible = 0

    def _of(self, points, held):
        self.asked.append([p.uuid for p in points])
        return (
            {p.uuid: held[p.uuid] for p in points if p.uuid in held},
            {p.uuid: self._failed[p.uuid] for p in points if p.uuid in self._failed},
        )

    async def stats(self, points, start, end, above=None):
        self.window = (start, end)
        return self._of(points, self._stats)

    async def newest(self, points, start, end):
        return self._of(points, self._newest)

    async def buckets(self, points, start, end, seconds):
        self.seconds = seconds
        return self._of(points, self._buckets)

    async def reached_at(self, point, value, start, end):
        return DAY + timedelta(hours=1)

    async def beside(self, point, start, end):
        return self._beside or (None, None)

    async def left_out(self, points, start, end):
        return self.impossible


class Policy:
    """Records what it was asked; refuses when told to."""

    def __init__(self, refuse="", explode=False):
        self.refuse, self.explode, self.asked = refuse, explode, []

    async def __call__(self, n_sensors, presence, age_minutes, asked="", n_spaces=None, gives_s=0):
        self.asked.append({"n": n_sensors, "presence": presence, "age": age_minutes, "q": asked})
        self.asked[-1].update(rooms=n_spaces, gives_s=gives_s)
        if self.explode:
            raise RuntimeError("policy store unreachable")
        return self.refuse or None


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


@pytest.fixture
def box(graph):
    def make(reader=None, **kw):
        async def classes():
            def one(name, label, n, lays=""):
                return rr.RecordClass(name, label, n, rr._terms_for(name, label, lays))

            return [
                one("DoorHardware", "Door hardware", 2, "turnstile|turnstiles"),
                one("EvacuationProvision", "Evacuation provision", 2, ""),
                one("WorkOrder", "Work order", 2, "maintenance job|maintenance jobs"),
            ]

        return tb.Toolbox(
            sparql=runner(graph),
            reader=reader or Reader(),
            record_classes=classes,
            namespace=NS,
            building_id="bx",
            tz="Europe/London",
            now=lambda: NOW,
            **kw,
        )

    return make


def call(toolbox, tool, **arguments):
    return asyncio.run(toolbox.call(tool, arguments))


# --- the contract every tool keeps --------------------------------------------------------------


def test_every_tool_has_a_spec_and_takes_no_ids():
    assert all(hasattr(tb.Toolbox, name) for name in tb.TOOL_NAMES)
    text = str(tb.TOOL_SPECS)
    assert "uuid" not in text and "stored_at" not in text  # a model garbles an id it must copy


def test_a_call_that_cannot_be_read_says_nothing_about_the_building(box):
    t = box()
    for result in (
        call(t, "drop_tables"),
        call(t, "read_now", wrong=1),
        asyncio.run(t.call("read_now", "Room 7.31")),
        call(t, "read_period", place="Room 7.31", quantity="temperature", start="x", end="y"),
        call(t, "read_period", place="Room 7.31", quantity="temperature",
             start="2026-08-11T12:00", end="2026-08-11T09:00"),
        call(t, "compare", quantity="temperature", sides=[{"place": "Room 7.31"}]),
    ):  # fmt: skip
        assert result["status"] == tb.BAD_ARGUMENTS
        assert result["status"] not in tb.ABOUT_THE_BUILDING


def test_a_day_to_come_is_to_be_looked_up_for_each_of_the_places_named(box):
    sides = [
        {"place": p, "start": "2026-08-13", "end": "2026-08-13"} for p in ("Level 7", "Level 8")
    ]
    result = call(box(), "compare", quantity="temperature", sides=sides)
    assert result["status"] == tb.BAD_ARGUMENTS and "days='Thursday'" in result["error"]
    assert "once for each of: Level 7; Level 8" in result["error"]


def test_a_tool_that_raises_is_a_failed_lookup_not_an_absence():
    async def broken(_q):
        raise RuntimeError("graph unreachable")

    t = tb.Toolbox(sparql=broken, namespace=NS)
    result = call(t, "read_now", place="Room 7.31", quantity="temperature")
    assert result["status"] == tb.FAILED and "graph unreachable" in result["error"]


def test_arguments_a_model_filled_with_nothing_were_not_given(box):
    t = box(Reader(newest={"00000001": Newest(21.5, NOW)}))
    result = call(t, "rank_places", quantity="temperature", order="highest first",
                  floor="", start="?", end=None)  # fmt: skip
    assert result["status"] == tb.OK and result["within"] == "the building"


# --- one place's readings -----------------------------------------------------------------------


def test_now_is_the_newest_value_with_its_age_and_never_a_maximum(box):
    at = NOW - timedelta(minutes=4)
    result = call(box(Reader(newest={"00000001": Newest(22.254, at)})), "read_now",
                  place="Room 7.31", quantity="temperature")  # fmt: skip
    assert (result["value"], result["age"]) == (22.25, "4 minutes")
    assert result["time"] == "2026-08-12 09:56:00"  # the building's own time
    assert (result["unit"], result["place"]) == ("°C", "Room 7.31")
    assert "highest" not in result


def test_a_period_gives_average_highest_lowest_and_when(box):
    reader = Reader(stats={"00000001": stat(22.613, 21.4, 23.9)})
    result = call(box(reader), "read_period", place="Room 7.31", quantity="temperature", **WINDOW)
    assert (result["average"], result["highest"], result["lowest"]) == (22.61, 23.9, 21.4)
    assert result["highest_at"] == "2026-08-11 10:00:00" and result["readings"] == 36
    # 09:00 to 12:00 in the building is 08:00 to 10:59:59 on the stores' clock in August.
    assert reader.window == (datetime(2026, 8, 11, 8), datetime(2026, 8, 11, 10, 59, 59))


def test_a_limit_is_judged_here_with_its_share(box):
    reader = Reader(stats={"00000001": stat(25.0, 24.0, 26.1, n=40, above=10)})
    result = call(box(reader), "read_period", place="Room 7.31", quantity="temperature",
                  above=25.5, below=20, **WINDOW)  # fmt: skip
    assert result["limit"] == {
        "above": 25.5, "went_above": True, "readings_above": 10, "about_hours_above": 0.8,
        "hours_in_the_period": 3.0,
        "share_of_readings_percent": 25.0,
    }  # fmt: skip
    assert result["limit_below"] == {"below": 20.0, "went_below": False}


def test_the_buildings_stated_order_picks_the_series_and_the_other_is_shown(box):
    reader = Reader(stats={"00000001": stat(22.0), "00000002": stat(24.0)})
    result = call(box(reader), "read_period", place="Room 7.31", quantity="temperature", **WINDOW)
    assert (result["sensor"], result["average"]) == ("T31", 22.0)
    assert result["other_sensors_there"] == [
        {"sensor": "T31b", "average": 24.0, "highest": 25.0, "lowest": 23.0}
    ]


def test_a_series_with_no_rows_then_gives_way_to_the_one_that_has_them(box):
    reader = Reader(stats={"00000002": stat(24.0)})
    result = call(box(reader), "read_period", place="Room 7.31", quantity="temperature", **WINDOW)
    assert result["status"] == tb.OK and result["sensor"] == "T31b"


# --- the kinds of nothing -----------------------------------------------------------------------


def test_a_place_the_model_does_not_hold_is_not_found(box):
    result = call(box(), "read_now", place="Room 7.99", quantity="temperature")
    assert result["status"] == tb.NOT_FOUND and "Room 7.99" in result["note"]


def test_a_quantity_the_place_does_not_measure_is_nothing_matched_and_lists_what_it_does(box):
    result = call(box(), "read_now", place="Room 7.31", quantity="radon")
    assert result["status"] == tb.NOTHING_MATCHED
    assert "has no sensor for radon" in result["note"]
    assert {"temperature", "occupancy"} <= set(result["measured_there"])


def test_an_empty_period_says_when_there_are_readings(box):
    around = (datetime(2026, 1, 1), None)
    result = call(box(Reader(beside=around)), "read_period", place="Room 7.31",
                  quantity="temperature", **WINDOW)  # fmt: skip
    assert result["status"] == tb.NO_ROWS
    assert result["last_reading_before_it"].startswith("2026-01-01")
    assert "first_reading_after_it" not in result
    never = call(box(), "read_period", place="Room 7.31", quantity="temperature", **WINDOW)
    assert "nor at any other time" in never["note"]


def test_a_store_that_cannot_be_read_is_a_failed_lookup(box):
    down = {u: "store 'x' could not be read" for u in ("00000001", "00000002")}
    result = call(box(Reader(failed=down)), "read_period", place="Room 7.31",
                  quantity="temperature", **WINDOW)  # fmt: skip
    assert result["status"] == tb.FAILED and "could not be read" in result["error"]


def test_a_name_that_fits_two_places_lists_them(box):
    result = call(box(), "read_now", place="meeting room", quantity="temperature")
    assert result["status"] == tb.AMBIGUOUS
    assert {c["name"] for c in result["candidates"]} == {"Room 7.32", "Room 7.33"}
    assert tb.AMBIGUOUS not in tb.ABOUT_THE_BUILDING


# --- floors, comparisons, rankings, time -------------------------------------------------------


def test_a_record_that_says_ground_floor_is_told_with_the_floor_that_is(box, monkeypatch):
    """BUG-2194: a cafe "on the ground floor" was put on floor 1 of a building with a floor 0."""
    toolbox = box()

    async def record(name):
        return {"status": tb.OK, "found": [{"name": "Cafe", "where": "Ground-floor corner"}]}

    floors = [SimpleNamespace(floor=n, said=f"Level {n}") for n in (0, 1, 2)]

    async def book():
        return SimpleNamespace(floors=lambda: floors)

    monkeypatch.setattr(toolbox, "find_record", record)
    monkeypatch.setattr(toolbox, "_map", book)
    assert call(toolbox, "find_record", name="cafe")["the_ground_floor_here_is"] == "floor 0"
    del floors[0]  # counted from 1 there
    assert call(toolbox, "find_record", name="cafe")["the_ground_floor_here_is"] == "floor 1"
    del floors[0]  # only the second floor is in the model
    assert "the_ground_floor_here_is" not in call(toolbox, "find_record", name="cafe")


@pytest.mark.parametrize("said", ["any room", "all the rooms", "every floor", "anywhere"])
def test_any_room_is_the_building(box, said):
    warm = {"00000001": Newest(22.0, NOW), "00000003": Newest(23.5, NOW)}
    result = call(box(Reader(newest=warm)), "read_now", place=said, quantity="temperature")
    assert result["status"] == tb.OK and result["highest_room"]["room"] == "Room 7.32"


def test_the_newest_readings_of_a_floor_say_when_they_were_taken(box):
    """ "When was that last measured?" was told that no lookup gives the time."""
    warm = {"00000001": Newest(22.0, NOW), "00000003": Newest(23.5, NOW)}
    result = call(box(Reader(newest=warm)), "read_now", place="floor 7", quantity="temperature")
    assert result["newest_reading_at"] and "oldest_of_these_readings_at" not in result
    warm["00000001"] = Newest(22.0, NOW - timedelta(hours=5))
    result = call(box(Reader(newest=warm)), "read_now", place="floor 7", quantity="temperature")
    assert result["oldest_of_these_readings_at"] < result["newest_reading_at"]


def test_a_floor_is_read_as_its_rooms(box):
    reader = Reader(stats={"00000001": stat(20.0), "00000003": stat(24.0)})
    result = call(box(reader), "read_period", place="floor 7", quantity="temperature", **WINDOW)
    assert result["average_of_rooms"] == 22.0 and result["read_as"].startswith("2 rooms")
    assert result["highest_room"] == {"room": "Room 7.32", "value": 24.0}
    assert result["rooms_without_a_reading"] == 1


def test_the_rooms_that_passed_a_limit_are_named(box):
    """ "Which rooms went above 1000 ppm yesterday?" was answered "66 rooms", and named none."""
    reader = Reader(
        stats={"00000001": stat(22.0, 20.0, 26.5, n=40, above=2),
               "00000003": stat(24.0, 21.0, 27.0, n=40, above=10),
               "00000004": stat(20.0, 18.5, 22.0, n=40)})  # fmt: skip
    limit = {"above": 25, "below": 20, **WINDOW}
    got = call(box(reader), "read_period", place="floor 7", quantity="temperature", **limit)
    assert got["limit"]["rooms_whose_average_is_above"] == 0
    assert got["limit"]["rooms_with_at_least_one_reading_above"] == 2
    assert got["limit"]["those_rooms"] == [
        {
            "room": "Room 7.32",
            "highest": 27.0,
            "percent_of_readings_above": 25.0,
            "about_hours_above": 0.8,
        },
        {
            "room": "Room 7.31",
            "highest": 26.5,
            "percent_of_readings_above": 5.0,
            "about_hours_above": 0.2,
        },
    ]
    assert got["limit"]["hours_in_the_period"] == 3.0  # "how long for?" is a share of these
    assert got["limit_below"]["those_rooms"] == [{"room": "Room 7.33", "lowest": 18.5}]


def test_a_long_list_of_rooms_is_cut_and_says_by_how_much():
    """Given 20 rooms of 60, a model made up the figures of the others (BUG-1866)."""
    rooms = [
        cat.Place(iri=f"b:{n}", label=f"Room {n}", kind="room", floor=n % 2) for n in range(14)
    ]
    said = tb._the_rest(rooms)
    assert said["how_many_per_floor"] == {"floor 0": 7, "floor 1": 7}
    assert said["rooms_not_listed"].startswith("4 more")
    assert tb._the_rest(rooms[:1]) == {}


def test_a_period_says_which_room_had_the_single_highest_reading(box):
    """The highest room by its average is seldom the room of the highest reading."""
    reader = Reader(stats={"00000001": stat(24.0, 23.0, 25.0), "00000003": stat(22.0, 19.0, 29.0)})
    got = call(box(reader), "read_period", place="floor 7", quantity="temperature", **WINDOW)
    assert got["highest_room"]["room"] == "Room 7.31"
    assert got["highest_single_reading"] == {
        "value": 29.0, "room": "Room 7.32", "at": "2026-08-11 10:00:00",
    }  # fmt: skip


def test_one_moment_is_read_as_the_half_hour_around_it(box):
    """ "What was it like an hour ago?" gives one time; refused, it cost another model call."""
    reader = Reader(stats={"00000001": stat(22.0)})
    at = "2026-08-11T10:00"
    result = call(box(reader), "read_period", place="Room 7.31", quantity="temperature",
                  start=at, end=at)  # fmt: skip
    assert (result["from"], result["to"]) == ("2026-08-11 09:45:00", "2026-08-11 10:15:00")
    assert "it_read_then" not in result  # nothing was read in the quarter of an hour before it
    backwards = call(box(reader), "read_period", place="Room 7.31", quantity="temperature",
                     start=at, end="2026-08-11T09:00")  # fmt: skip
    assert backwards["status"] == tb.BAD_ARGUMENTS


def test_one_moment_is_given_what_the_sensor_read_then(box):
    """ "How many were in the room at two?" was answered with an average of 7.23 people and "I
    have no reading for that exact instant"."""
    last = Newest(21.5, DAY + timedelta(hours=8, minutes=58))
    reader = Reader(stats={"00000001": stat(22.0)}, newest={"00000001": last})
    at = "2026-08-11T10:00"
    said = dict(place="Room 7.31", quantity="temperature")
    result = call(box(reader), "read_period", **said, start=at, end=at)
    assert result["it_read_then"] == 21.5 and result["asked_about"] == "2026-08-11 10:00:00"
    assert list(result)[0] == "status"
    assert "it_read_then" not in call(box(reader), "read_period", **said, **WINDOW)
    whole_day = dict(start="2026-08-11", end="2026-08-11")
    assert "it_read_then" not in call(box(reader), "read_period", **said, **whole_day)


def test_a_comparison_is_computed_here(box):
    reader = Reader(stats={"00000001": stat(22.0), "00000003": stat(23.5)})
    sides = [{"place": "Room 7.31", **WINDOW}, {"place": "Room 7.32", **WINDOW}]
    result = call(box(reader), "compare", quantity="temperature", sides=sides)
    assert (result["highest"], result["lowest"], result["difference"]) == (
        "Room 7.32", "Room 7.31", 1.5,
    )  # fmt: skip


def test_a_comparison_with_one_side_missing_names_no_winner(box):
    reader = Reader(stats={"00000001": stat(22.0)})
    sides = [{"place": "Room 7.31", **WINDOW}, {"place": "Room 7.32", **WINDOW}]
    result = call(box(reader), "compare", quantity="temperature", sides=sides)
    assert result["status"] == tb.NO_ROWS and "highest" not in result
    assert "NO COMPARISON IS POSSIBLE" in result["note"] and "Room 7.32" in result["note"]


def test_two_periods_of_one_room_are_told_apart_by_their_hours(box):
    class Two(Reader):
        async def stats(self, points, start, end, above=None):
            return {"00000001": stat(22.0 if start.hour < 11 else 24.0)}, {}

    sides = [
        {"place": "Room 7.31", **WINDOW},
        {"place": "Room 7.31", "start": "2026-08-11T13:00", "end": "2026-08-11T17:00"},
    ]
    result = call(box(Two()), "compare", quantity="temperature", sides=sides)
    assert result["highest"] == "2026-08-11 13:00:00 to 2026-08-11 17:00:00"


def test_rooms_are_ranked_with_ties_kept_and_the_unread_counted(box):
    reader = Reader(newest={"00000001": Newest(24.0, NOW), "00000003": Newest(24.0, NOW)})
    result = call(box(reader), "rank_places", quantity="temperature", order="highest first",
                  floor="floor 7", top=1)  # fmt: skip
    assert [r["room"] for r in result["rooms"]] == ["Room 7.31", "Room 7.32"]
    assert result["rooms_with_a_sensor_and_no_reading"] == 1
    assert call(box(reader), "rank_places", quantity="temperature", order="lowest first",
                floor="floor 3")["status"] == tb.NOT_FOUND  # fmt: skip


def test_rooms_of_one_kind_are_ranked_among_themselves(box):
    reader = Reader(
        newest={
            "00000001": Newest(26.0, NOW),
            "00000003": Newest(24.0, NOW),
            "00000004": Newest(23.0, NOW),
        }
    )
    asked = dict(quantity="temperature", order="highest first")
    result = call(box(reader), "rank_places", kind="meeting room", **asked)
    assert [r["room"] for r in result["rooms"]] == ["Room 7.32", "Room 7.33"]
    assert result["within"] == "the 2 rooms in the building of the kind 'meeting room'"
    assert call(box(reader), "rank_places", **asked)["rooms"][0]["room"] == "Room 7.31"
    none = call(box(reader), "rank_places", kind="swimming pool", **asked)
    assert none["status"] == tb.NOTHING_MATCHED and "swimming pool" in none["note"]


def test_the_rooms_of_a_kind_are_read_together(box):
    """'The third floor labs' was asked back as which one of fourteen (BUG-2221)."""
    newest = {f"0000000{n}": Newest(v, NOW) for n, v in ((1, 26.0), (3, 24.0), (4, 23.0))}
    got = call(box(Reader(newest=newest)), "read_now", place="seventh floor meeting rooms",
               quantity="temperature")  # fmt: skip
    assert got["status"] == tb.OK and got["average_of_rooms"] == 23.5
    assert got["each_room"] == {"Room 7.32": 24.0, "Room 7.33": 23.0}


def test_the_kind_of_room_is_taken_from_the_question(box):
    """'Which meeting room is the warmest?' was answered with a laboratory (BUG-2214)."""
    newest = {f"0000000{n}": Newest(v, NOW) for n, v in ((1, 26.0), (3, 24.0), (4, 23.0))}
    tools = box(Reader(newest=newest))
    asked = dict(quantity="temperature", order="highest first")
    for question, first in (
        ("Which meeting room is the warmest?", "Room 7.32"),
        ("Which room is warmer than the meeting rooms?", "Room 7.31"),
        ("Which classroom is the warmest?", "Room 7.31"),  # the building has none
    ):
        tools.question, tools.in_full = question, ""
        assert call(tools, "rank_places", **asked)["rooms"][0]["room"] == first, question


def test_a_period_is_sliced_and_its_change_computed(box):
    slices = [Bucket(i, 10, 20.0 + i) for i in range(6)]
    reader = Reader(buckets={"00000001": slices})
    result = call(box(reader), "read_over_time", place="Room 7.31", quantity="temperature",
                  start="2026-08-04", end="2026-08-09", every="day")  # fmt: skip
    assert reader.seconds == 86400 and result["slices_total"] == 6
    assert result["highest"]["average"] == 25.0 and result["lowest"]["when"] == "Tue 2026-08-04"
    assert result["change_from_first_to_last_third"] == 4.0


def test_the_peak_of_a_day_that_is_not_over_is_the_one_so_far(box):
    """ "The peak occupancy time today is 10:00" was said at 10:21."""
    reader = Reader(buckets={"00000001": [Bucket(i, 10, 20.0 + i) for i in range(6)]})
    asked = dict(place="Room 7.31", quantity="temperature", every="hour")
    today = call(
        box(reader), "read_over_time", start="2026-08-12T04:00", end="2026-08-12T23:59", **asked
    )
    assert "read up to 10:00" in today["so_far"]
    before = call(
        box(reader), "read_over_time", start="2026-08-11T04:00", end="2026-08-11T12:00", **asked
    )
    assert "so_far" not in before


def test_one_slice_is_a_period_with_its_own_highest_reading(box):
    """'And the maximum?' of one hour was given the average of its only slice (BUG-2212)."""
    reader = Reader(stats={"00000001": stat(22.0, low=20.5, high=24.5)})
    for every in ("day", "hour"):
        result = call(box(reader), "read_over_time", place="Room 7.31", quantity="temperature",
                      start="2026-08-11T09:00", end="2026-08-11T10:00", every=every)  # fmt: skip
        assert result["highest"] == 24.5 and result["average"] == 22.0, every
        assert "slices" not in result


# --- readings that cannot be measurements ---------------------------------------------------------


def _with_left_out(st, n):
    return replace(st, left_out=n)


def test_impossible_readings_are_counted_beside_the_figure(box):
    reader = Reader(stats={"00000001": _with_left_out(stat(22.0), 3)})
    result = call(box(reader), "read_period", place="Room 7.31", quantity="temperature", **WINDOW)
    assert result["status"] == tb.OK and result["average"] == 22.0
    assert result["readings_left_out"].startswith("3 readings outside the physically possible")
    clean = Reader(stats={"00000001": stat(22.0)})
    assert "readings_left_out" not in call(box(clean), "read_period", place="Room 7.31",
                                           quantity="temperature", **WINDOW)  # fmt: skip


def test_an_impossible_newest_reading_is_not_the_current_value(box):
    """The next sensor in the room answers; with none, there is no current value, and why."""
    wrong = Newest(99999.0, NOW, possible=False)
    both = Reader(newest={"00000001": wrong, "00000002": Newest(21.0, NOW)})
    assert call(box(both), "read_now", place="Room 7.31", quantity="temperature")["value"] == 21.0
    only = call(box(Reader(newest={"00000001": wrong})), "read_now", place="Room 7.31",
                quantity="temperature")  # fmt: skip
    assert only["status"] == tb.NO_ROWS and "not a measurement" in only["note"]
    assert "99999" not in str(only)


def test_a_period_of_impossible_readings_only_is_not_an_empty_period(box):
    reader = Reader()
    reader.impossible = 13
    for tool, extra in (("read_period", {}), ("read_over_time", {"every": "day"})):
        result = call(box(reader), tool, place="Room 7.31", quantity="temperature",
                      **WINDOW, **extra)  # fmt: skip
        assert result["status"] == tb.NO_ROWS and "(13)" in result["note"], tool
        assert "holds no reading" not in result["note"], tool


def test_a_short_ranking_says_how_far_the_rest_go(box):
    """The five quietest rooms were told as the range of the whole building."""
    reader = Reader(newest={"00000001": Newest(24.0, NOW), "00000003": Newest(21.0, NOW)})
    asked = dict(quantity="temperature", order="lowest first", floor="floor 7")
    cut = call(box(reader), "rank_places", top=1, **asked)
    assert [r["room"] for r in cut["rooms"]] == ["Room 7.32"]
    assert cut["rooms_are"].startswith("only the 1 lowest of 2; the others go up to 24")
    assert cut["rooms_are"].endswith("(Room 7.31)")
    assert "rooms_are" not in call(box(reader), "rank_places", top=5, **asked)


def test_a_ranking_does_not_put_an_impossible_reading_first(box):
    reader = Reader(newest={"00000001": Newest(99999.0, NOW, False), "00000003": Newest(24.0, NOW)})
    result = call(box(reader), "rank_places", quantity="temperature", order="highest first")
    assert [r["room"] for r in result["rooms"]] == ["Room 7.32"]
    assert result["readings_left_out"].endswith("Room 7.31")


# --- the access policy ---------------------------------------------------------------------------


def test_a_refusal_reads_nothing(box):
    reader, policy = Reader(stats={"00000001": stat(22.0)}), Policy(refuse="needs a manager")
    for name, extra in (
        ("read_period", {"place": "Room 7.31", **WINDOW}),
        ("read_now", {"place": "Room 7.31"}),
        ("rank_places", {"order": "highest first"}),
        ("compare", {"sides": [{"place": "Room 7.31"}, {"place": "Room 7.32"}]}),
        ("read_over_time", {"place": "Room 7.31", "every": "day", **WINDOW}),
    ):
        result = call(box(reader, policy=policy), name, quantity="temperature", **extra)
        assert result["status"] == tb.NOT_PERMITTED and "needs a manager" in result["note"], name
    assert reader.asked == []


def test_the_policy_is_told_how_many_series_and_whether_they_show_presence(box):
    policy = Policy()
    call(box(policy=policy), "read_now", place="Room 7.31", quantity="temperature")
    assert (policy.asked[0]["n"], policy.asked[0]["presence"]) == (2, False)
    people = Policy()
    call(box(policy=people), "read_now", place="Room 7.31", quantity="people")
    assert people.asked[0]["presence"] is True and people.asked[0]["age"] == 0.0


def test_a_question_about_people_counts_as_presence_whatever_the_series(box):
    policy = Policy()
    t = box(policy=policy, question="How many people were in Room 7.31?")
    call(t, "read_period", place="Room 7.31", quantity="temperature", **WINDOW)
    assert policy.asked[0]["presence"] is True and policy.asked[0]["age"] == 25 * 60.0


def test_a_policy_that_cannot_be_consulted_reads_nothing(box):
    reader = Reader()
    result = call(box(reader, policy=Policy(explode=True)), "read_now", place="Room 7.31",
                  quantity="temperature")  # fmt: skip
    assert result["status"] == tb.FAILED and reader.asked == []


# --- registers -----------------------------------------------------------------------------------


def test_a_record_is_found_by_name_without_knowing_its_register(box):
    result = call(box(), "find_record", name="the reception turnstile")
    assert result["match"] == "exact" and len(result["records"]) == 1
    row = result["records"][0]
    assert (row["id"], row["lastTestedOn"], row["register"]) == (
        "DR-1",
        "2026-08-12",
        "DoorHardware",
    )
    assert [r["id"] for r in result["linked_records"]] == ["WO-9"]


def test_a_record_nobody_holds_lists_the_registers_and_borrows_no_other(box):
    result = call(box(), "find_record", name="rooftop turnstile gearbox")
    assert result["status"] == tb.NOT_FOUND and "records" not in result
    assert "DoorHardware (2)" in result["registers_held"]


def test_a_value_is_looked_for_in_its_own_field_when_the_named_one_lacks_it(box):
    result = call(box(), "query_records", register="evacuation provisions",
                  where={"status": "defective"})  # fmt: skip
    assert result["matched"] == 1 and result["rows"][0]["id"] == "EV-1"
    assert "recorded in the field 'provisionState'" in result["note"]


def test_a_value_no_row_has_lists_the_fields_and_what_they_hold(box):
    result = call(box(), "query_records", register="EvacuationProvision",
                  where={"status": "purple"})  # fmt: skip
    assert result["status"] == tb.NOTHING_MATCHED and result["matched"] == 0
    assert result["fields"]["provisionState"] == ["defective", "ready"]


def test_rows_are_dated_by_their_own_date_and_not_the_documents(box):
    result = call(box(), "query_records", register="work orders", date_from="2026-10-01",
                  date_to="2026-10-05")  # fmt: skip
    assert [r["id"] for r in result["rows"]] == ["WO-9"]
    assert "effectiveDate" in result["note"]


def test_counts_are_made_here(box):
    result = call(box(), "query_records", register="maintenance jobs", count_by="status")
    assert result["counts"] == {"closed": 1, "open": 1} and result["matched"] == 2


@pytest.mark.parametrize(
    "where",
    [
        {"status": "open"},
        "status = open",
        "status: 'open'",
        "status is open",
        {"field": "status", "value": "open"},
        [{"field": "status", "value": "open"}],
    ],
)
def test_a_filter_is_read_in_any_form_a_model_writes_it(box, where):
    assert call(box(), "query_records", register="maintenance jobs", where=where)["matched"] == 1


@pytest.mark.parametrize("shown_as", ["id", "name"])
def test_what_a_row_is_shown_with_can_be_asked_for(box, shown_as):
    """Rows are shown with an id and a name, and a filter on either was "no such field"."""
    first = call(box(), "query_records", register="maintenance jobs")["rows"][0]
    value = first.get(shown_as) or first["id"]
    result = call(box(), "query_records", register="maintenance jobs", where={shown_as: value})
    assert (result["status"], result["matched"]) == (tb.OK, 1)
    assert result["rows"][0]["id"] == first["id"]


def test_a_filter_that_cannot_be_read_is_refused_and_not_dropped(box):
    """BUG-1787: every row of the register used to come back as matching it."""
    result = call(box(), "query_records", register="maintenance jobs", where="the open ones")
    assert result["status"] == tb.BAD_ARGUMENTS and "matched" not in result


def test_a_word_that_is_no_register_lists_them(box):
    result = call(box(), "query_records", register="xylophones")
    assert result["status"] == tb.NOTHING_MATCHED and len(result["registers_held"]) == 3


def test_a_register_without_the_thing_names_the_ones_that_have_it(box):
    """BUG-1923: a "none" from the wrong register was given as the answer."""
    where = {"kind": "refuge point", "status": "failed"}
    result = call(box(), "query_records", register="maintenance jobs", where=where)
    assert result["status"] == tb.NOTHING_MATCHED
    assert [r["register"] for r in result["other_registers_that_hold_it"]] == [
        "EvacuationProvision"
    ]
    assert "refuge point" in result["read_next"]
    # A state no row is in is the register's own answer, and a place is not a kind of thing.
    for own in ({"status": "failed"}, {"location": "refuge point"}):
        kept = call(box(), "query_records", register="maintenance jobs", where=own)
        assert "other_registers_that_hold_it" not in kept


def test_the_floor_of_a_room_is_a_floor(box):
    asked = {"quantity": "temperature", "order": "highest first"}
    by_room = call(box(), "rank_places", floor="the floor of room 7.31", **asked)
    assert by_room["status"] != tb.BAD_ARGUMENTS
    assert by_room == call(box(), "rank_places", floor="floor 7", **asked)


# --- places, the live log ----------------------------------------------------------------------


def test_places_are_listed_by_kind_and_floor(box):
    result = call(box(), "find_places", text="meeting rooms", floor="7")
    assert result["matched"] == 2 and {p["floor"] for p in result["places"]} == {7}
    one = call(box(), "find_places", text="Room 7.31")
    assert one["places"][0]["facts"]["roomCapacity"] == "4"
    assert "temperature" in one["places"][0]["measures"]
    assert call(box(), "find_places", text="sauna")["status"] == tb.NOT_FOUND


def test_places_with_a_sensor_are_listed_and_the_sensors_counted(graph):
    """BUG-1850: "which rooms have CO2 sensors?" looked for places CALLED CO2 sensor."""
    from rdflib import Graph

    g = Graph()
    typed = " ".join(f"b:{n} a brick:Sensor ." for n in ("t31", "t31b", "t32", "t33", "o31"))
    g.parse(data=TTL + typed, format="turtle")

    async def none():
        return []

    held = tb.Toolbox(sparql=runner(g), reader=Reader(), record_classes=none, namespace=NS,
                      building_id="bx", tz="Europe/London", now=lambda: NOW)  # fmt: skip
    got = call(held, "find_places", text="temperature sensors", floor="7")
    assert (got["matched"], got["sensors"]) == (3, 4)
    assert got["rooms_by_floor"] == {"floor 7": "all 3 rooms"}
    assert call(held, "find_places", text="temperature sensors")["sensors_per_floor"] == {
        "floor 7": 4
    }
    every = call(held, "find_places", text="How many sensors does the building have?")
    assert every["sensors"] == 5 and every["sensors_per_quantity"]["temperature"] == 4
    # A thing that happens to carry the word is still looked for by its name.
    assert call(held, "find_places", text="sensor laboratory")["status"] == tb.NOT_FOUND


@pytest.mark.parametrize(
    "question, turns, said",
    [
        ("Should I work there or in 7.32?", ["How warm is Room 7.31?", "It is 22 °C."],
         ["Room 7.31"]),
        ("is it free at two?", ["what about 7.33", "Room 7.33 is quiet.", "and 7.31?", "Warm."],
         ["Room 7.31", "Room 7.33"]),
        ("Should I work there?", ["Which are warm?", "Room 7.31, Room 7.32 and Room 7.33."], []),
        ("How warm is Room 7.32?", ["How warm is Room 7.31?", "It is 22 °C."], []),
    ],
)  # fmt: skip
def test_there_is_a_room_said_some_turns_ago(box, question, turns, said):
    """BUG-1853: with no lookup carried over, "there" was read as the building."""
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": t}
               for i, t in enumerate(turns)]  # fmt: skip
    told = asyncio.run(box().places_said_before(question, history))
    assert [n for n in ("Room 7.31", "Room 7.33") if n in told] == sorted(said)
    if said:
        assert told.index(said[0]) == min(told.index(n) for n in said)


class Log:
    def __init__(self, rows, ok=True):
        self.rows, self.ok, self.asked = rows, ok, {}

    def build_overlap_window(self, kind, start, end, subject_uuids=None, limit=1000):
        self.asked = {"kind": kind, "start": start, "end": end, "subjects": subject_uuids}
        return "SELECT 1"

    async def execute_query(self, sql):
        return SimpleNamespace(success=self.ok, data=self.rows)


def test_the_log_counts_what_began_in_the_period_and_keeps_the_backlog_apart(box):
    from orchestrator.services.datasource_registry import derive_point_uuid

    here = derive_point_uuid("bx", "evt_subject", "Room7.32")
    rows = [
        {"subject_uuid": here, "start_dt": DAY, "end_dt": None, "status": "open", "attrs": "{}"},
        {"subject_uuid": here, "start_dt": DAY - timedelta(days=9), "end_dt": None,
         "status": "open", "attrs": "{}"},
    ]  # fmt: skip
    log = Log(rows)
    result = call(box(events=log), "query_events", kind="work order", place="Room 7.32", **WINDOW)
    assert (result["started_in_the_period"], result["still_running_from_before"]) == (1, 1)
    assert result["by_status"] == {"open": 1} and result["rows"][0]["place"] == "Room 7.32"
    assert log.asked["kind"] == "workorder" and log.asked["subjects"] == [here]


def test_a_booking_that_began_earlier_takes_the_room(box):
    """ "Is it free at 2pm?" with a booking from 1 to 3 was answered with a hedge."""
    from orchestrator.services.datasource_registry import derive_point_uuid

    here = derive_point_uuid("bx", "evt_subject", "Room7.32")
    held = {"subject_uuid": here, "start_dt": DAY - timedelta(hours=1),
            "end_dt": DAY + timedelta(hours=1), "status": "confirmed", "attrs": "{}"}  # fmt: skip
    ask = {"kind": "booking", "place": "Room 7.32", **WINDOW}
    got = call(box(events=Log([held])), "query_events", **ask)
    assert got["status"] == tb.OK and got["free_for_the_whole_period"] is False
    assert got["running_when_the_period_began"][0]["end"] == "2026-08-11 10:00:00"
    assert (got["started_in_the_period"], got["still_running_from_before"]) == (0, 1)
    # Nothing booked in a period still to come is an answer; in one gone by, the log may have a gap.
    ahead = {"start": "2026-08-13T14:00", "end": "2026-08-13T15:00"}
    free = call(box(events=Log([])), "query_events", **{**ask, **ahead})
    assert free["status"] == tb.OK and free["free_for_the_whole_period"] is True
    assert call(box(events=Log([])), "query_events", **ask)["status"] == tb.NO_ROWS


def test_a_register_says_what_the_log_holds_beside_it(box):
    """BUG-1858: four open work orders were listed, and nothing said the log holds 241."""
    before = [{**r, "start_dt": NOW - timedelta(days=3)} for r in _logged(3)]
    ask = {"register": "WorkOrder", "where": {"status": "open"}}
    got = call(box(events=Log(before)), "query_records", **ask)
    assert got["matched"] == 1
    assert got["also_in_the_live_log"]["not_finished_now"] == 3
    assert got["also_in_the_live_log"]["by_status"] == {"open": 3}
    other = {"register": "WorkOrder", "where": {"primarySystem": "DR-1"}}
    assert "also_in_the_live_log" not in call(box(events=Log(before)), "query_records", **other)


def test_a_period_with_no_record_still_names_those_open_from_before(box):
    """BUG-1893: "what is wrong now?" was looked up as today's records, and nothing was wrong."""
    ask = {"register": "WorkOrder", "date_field": "effectiveDate"}
    got = call(box(), "query_records", date_from="2026-11-01", date_to="2026-11-01", **ask)
    assert got["matched"] == 0
    held = got["open_from_before_this_period"]
    assert held["matched"] == 1 and held["rows"][0]["id"] == "WO-9"  # and not the closed one
    # A record dated after the period is not from before it, and a period with records has them.
    early = call(box(), "query_records", date_from="2026-08-01", date_to="2026-08-02", **ask)
    assert early["matched"] == 0 and "open_from_before_this_period" not in early
    whole = call(box(), "query_records", date_from="2026-10-01", date_to="2026-10-31", **ask)
    assert whole["matched"] == 2 and "open_from_before_this_period" not in whole


@pytest.mark.parametrize(
    "said, kind",
    [
        ("out of service", "outage"),
        ("lift", "outage"),
        ("repairs", "work order"),
        ("booking", "booking"),
    ],
)
def test_a_kind_of_event_said_in_other_words_is_read(box, said, kind):
    """ "Out of service" was refused, and the answer said that no lift is."""
    got = call(box(events=Log(_logged(2))), "query_events", kind=said, **WINDOW)
    assert got["kind"] == kind
    refused = call(box(events=Log([])), "query_events", kind="fire drill", **WINDOW)
    assert refused["status"] == tb.BAD_ARGUMENTS


def test_the_word_none_in_an_argument_is_nothing(box):
    ask = {"register": "WorkOrder", "date_from": "2026-08-11", "date_to": "2026-08-11"}
    got = call(box(events=Log(_logged(3))), "query_records", sort_by="none", count_by="None", **ask)
    assert got["started_in_the_period"] == 3 and "read_from" in got


def test_what_is_out_of_service_now_is_one_line_for_each_asset(box):
    """BUG-1900: two open faults of the lift stood among fifteen, and no lift was said to be out."""

    def fault(days, asset, kind, why):
        attrs = json.dumps({"asset": asset, "asset_kind": kind, "reason": why})
        return {"subject_uuid": "x", "start_dt": NOW - timedelta(days=days), "end_dt": None,
                "status": "open", "attrs": attrs}  # fmt: skip

    log = [fault(40, "av_1", "av", "no signal"), fault(30, "Lift_A", "lift", "door fault"),
           fault(20, "av_2", "av", "no signal"), fault(10, "Lift_A", "lift", "controller fault"),
           fault(0, "wifi_7", "network", "congestion")]  # fmt: skip
    today = {"start": "2026-08-12T00:00", "end": "2026-08-12T23:59"}
    got = call(box(events=Log(log)), "query_events", kind="outage", **today)
    now = got["not_finished_now_whenever_it_began"]
    assert now["in_all"] == 5 and now["assets_by_kind"] == {"lift": 1, "network": 1, "av": 2}
    assert now["out_of_service"][0]["asset"] == "Lift_A"
    assert now["out_of_service"][0]["why"] == ["door fault", "controller fault"]
    assert "running_when_the_period_began" not in got  # the same rows, once more
    # Asked of a week gone by, "now" is not what is meant.
    past = call(box(events=Log(log)), "query_events", kind="outage", **WINDOW)
    assert "not_finished_now_whenever_it_began" not in past


@pytest.mark.parametrize(
    "asked, kept",
    [
        ({"asset": "Wi-Fi"}, ["wifi_floor2", "wifi_roof"]),
        ({"asset": "wifi floor 2"}, ["wifi_floor2"]),
        ({"asset": "lift"}, ["lift_a"]),
        ({"asset": "Lift_A"}, None),  # its whole name: nothing to say of how it was read
        ({"asset": "if"}, []),  # letters within a word are no part of a name
        ({"asset": "floor 20"}, []),
    ],
)
def test_a_logged_name_is_found_by_a_part_of_it(box, asked, kept):
    """BUG-2146: the outages of asset "wifi" were none, with two parts of the network down."""
    log = [
        {"subject_uuid": "x", "start_dt": NOW - timedelta(days=2), "end_dt": None, "status": "open",
         "attrs": json.dumps({"asset": asset, "asset_kind": "x"})}
        for asset in ("wifi_Floor2", "wifi_Roof", "Lift_A", "av_2")
    ]  # fmt: skip
    today = {"start": "2026-08-12T00:00", "end": "2026-08-12T23:59"}
    got = call(box(events=Log(log)), "query_events", kind="outage", where=asked, **today)
    assert (got.get("taken_as") or {}).get("asset", [] if kept == [] else None) == kept
    n = (got.get("not_finished_now_whenever_it_began") or {}).get("in_all", 0)
    assert n == (1 if kept is None else len(kept))


def test_the_arrivals_of_several_days_are_told_day_by_day(box):
    """641 of two days were told as the second day's."""
    log = [
        {"subject_uuid": "x", "start_dt": NOW - timedelta(days=back), "end_dt": None,
         "status": "done", "attrs": json.dumps({"count": n})}
        for back, n in ((0, 7), (1, 100), (2, 80), (3, 90), (4, 10), (4, 20))
    ]  # fmt: skip
    days = {"start": "2026-08-08", "end": "2026-08-12"}
    got = call(box(events=Log(log)), "query_events", kind="arrivals", **days)
    assert got["arrivals"] == 307 and got["today_so_far"] == 7  # Wed 12 Aug, not over
    assert got["on_each_day"] == {
        "Sat 08 Aug 2026": 30, "Sun 09 Aug 2026": 90, "Mon 10 Aug 2026": 80, "Tue 11 Aug 2026": 100,
    }  # fmt: skip
    assert (got["average_on_a_weekday"], got["average_at_the_weekend"]) == (90, 60)
    assert got["most_on_one_day"] == {"day": "Tue 11 Aug 2026", "how_many": 100}


def test_what_is_open_at_this_moment_is_an_answer_from_the_log(box):
    before = [{**r, "start_dt": NOW - timedelta(days=3)} for r in _logged(3)]
    now = {"start": "2026-08-12T10:00", "end": "2026-08-12T10:00"}
    got = call(box(events=Log(before)), "query_events", kind="work order", **now)
    assert got["status"] == tb.OK and "3 from before are not finished" in got["note"]
    # "How many this week?" is about the week and not about the backlog.
    week = call(box(events=Log(before)), "query_events", kind="work order", **WINDOW)
    assert week["status"] == tb.NO_ROWS and week["still_running_from_before"] == 3


def test_arrivals_are_added_up_and_an_empty_log_is_not_proof_of_none(box):
    rows = [{"subject_uuid": "x", "start_dt": DAY, "end_dt": DAY, "status": "done",
             "attrs": '{"count": 20}'}] * 2  # fmt: skip
    result = call(box(events=Log(rows)), "query_events", kind="arrivals", **WINDOW)
    assert result["arrivals"] == 40 and "rows" not in result
    empty = call(box(events=Log([])), "query_events", kind="booking", **WINDOW)
    assert empty["status"] == tb.NO_ROWS and "does not prove" in empty["note"]
    assert call(box(), "query_events", kind="booking", **WINDOW)["status"] == tb.NOTHING_MATCHED
    assert (
        call(box(events=Log([], ok=False)), "query_events", kind="booking", **WINDOW)["status"]
        == tb.FAILED
    )


@pytest.mark.parametrize(
    "said, kind",
    [
        ("booking", "booking"),
        ("Room bookings", "booking"),
        ("maintenance work orders", "work order"),
        ("WorkOrder", "work order"),
        ("work_order", "work order"),
        ("Outages", "outage"),
        ("timetabled session", ""),
        ("order", ""),
        ("bookings and work orders", ""),
    ],
)
def test_an_event_kind_is_read_in_the_words_it_was_given(said, kind):
    assert tb._event_kind(said) == kind


def _logged(n):
    return [
        {"subject_uuid": "x", "start_dt": DAY, "end_dt": None, "status": "open", "attrs": "{}"}
    ] * n


def test_a_register_that_is_also_logged_is_counted_from_the_log(box):
    """BUG-1799: the document lists a few work orders; the log holds every one."""
    asked = {"register": "Work order", "date_from": "2026-08-09", "date_to": "2026-08-15"}
    noise = {"count_by": "id", "sort_by": "date", "date_field": "date"}
    by_id = {"count_by": "recordId", "sort_by": "effectiveFrom", "date_field": "start"}
    for extra in ({}, noise, by_id):
        result = call(box(events=Log(_logged(3))), "query_records", **asked, **extra)
        assert (result["status"], result["started_in_the_period"]) == (tb.OK, 3)
        assert "live log" in result["read_from"] and "matched" not in result
    # A day given with its hours is that day: another time was added to it, it could not be
    # read, and ten work orders became none (BUG-1888).
    hours = {**asked, "date_from": "2026-08-09 00:00", "date_to": "2026-08-15 23:59"}
    assert call(box(events=Log(_logged(3))), "query_records", **hours)["status"] == tb.OK


def test_a_status_the_log_uses_is_counted_there_too(box):
    asked = {"register": "Work order", "date_from": "2026-08-09", "date_to": "2026-08-15"}
    rows = _logged(3) + [{**_logged(1)[0], "status": "done"}]
    result = call(box(events=Log(rows)), "query_records", **asked, where={"status": "Open"})
    assert result["with_the_status_asked"]["started_in_the_period"] == 3
    assert {r["status"] for r in result["rows"]} == {"open"}
    # BUG-1925: the open ones after a page of finished ones are listed too, and not only counted.
    long = [{**_logged(1)[0], "status": "done"}] * (tb.MAX_ROWS + 5) + _logged(7)
    result = call(box(events=Log(long)), "query_records", **asked, where={"status": "Open"})
    assert (result["rows_shown"], {r["status"] for r in result["rows"]}) == (7, {"open"})
    many = {"kind": "work order", "start": "2026-08-09", "end": "2026-08-15"}
    result = call(box(events=Log(_logged(129))), "query_events", **many)
    assert (result["rows_shown"], result["rows_not_shown"]) == (tb.SHORT_LIST, 129 - tb.SHORT_LIST)
    said = json.loads(tb.compact(result, 1500))
    assert said["rows_shown"] + said["rows_not_shown"] == 129


def test_a_long_list_is_shown_by_its_most_urgent_and_the_rest_counted(box):
    """BUG-1931: 36 rows were written out for 25 s, and "93 more" was called an invented figure."""
    from orchestrator.services.agent import second_attempt as sa

    asked = {"kind": "work order", "start": "2026-08-09", "end": "2026-08-15"}
    low = {**_logged(1)[0], "attrs": '{"priority": "low"}'}
    high = {**low, "attrs": '{"priority": "high"}'}
    result = call(box(events=Log([low] * 30 + [high] * 15)), "query_events", **asked)
    assert {r["priority"] for r in result["rows"]} == {"high"}
    assert "the most urgent 12" in result["rows_are"] and result["rows_in_all"] == 45
    steps = [{"tool": "query_events", "status": "ok", "arguments": asked, "result": result}]
    said = "There are 45 work orders; the 12 most urgent are listed, and 33 more are not."
    assert sa.bind(said, steps, "List the work orders")["unbound"] == []
    assert sa.bind("There are 93 more, not listed.", steps, "List the work orders")["unbound"]
    short = call(box(events=Log([low] * 20)), "query_events", **asked)
    assert short["rows_shown"] == 20 and "rows_not_shown" not in short


def test_the_most_urgent_unfinished_come_first_however_long_ago_they_began(box):
    def one(priority, status, day):
        start = DAY - timedelta(days=day)
        return {**_logged(1)[0], "start_dt": start, "status": status,
                "attrs": f'{{"priority": "{priority}"}}'}  # fmt: skip

    log = Log([one("low", "open", 0), one("high", "open", 3), one("high", "done", 9),
               one("urgent", "assigned", 1), one("high", "open", 8)])  # fmt: skip
    asked = {"kind": "work order", "start": "2026-08-11", "end": "2026-08-12"}
    got = call(box(events=log), "query_events", **asked)
    assert got["unfinished_by_priority"] == {"urgent": 1, "high": 2, "low": 1}
    first = got["most_urgent_unfinished"]
    assert [r["priority"] for r in first] == ["urgent", "high", "high", "low"]
    assert first[1]["start"] < first[2]["start"]
    assert "most_urgent_unfinished" not in call(
        box(events=Log(_logged(3))), "query_events", **asked
    )


def test_the_register_answers_when_the_log_holds_no_more_or_not_the_field(box):
    own = {"register": "WorkOrder", "date_from": "2026-10-01", "date_to": "2026-10-31"}
    kept = call(box(events=Log(_logged(1))), "query_records", **own)
    assert kept["matched"] == 2 and "read_from" not in kept
    empty = {"register": "WorkOrder", "date_from": "2026-08-09", "date_to": "2026-08-15"}
    for log, extra in (
        (_logged(3), {"count_by": "primarySystem"}),
        (_logged(3), {"date_field": "completedDate"}),
        (_logged(3), {"where": {"status": "awaiting parts"}}),
        ([], {}),
    ):
        result = call(box(events=Log(log)), "query_records", **empty, **extra)
        assert result["register"] == "WorkOrder" and "read_from" not in result


CLEANING = """
b:CT-1 a o:CleaningTask ; rdfs:label "Office cleaning" ; o:recordId "CT-1" ; o:nextDue "2026-07-01" .
b:CT-2 a o:CleaningTask ; rdfs:label "Window cleaning" ; o:recordId "CT-2" ; o:nextDue "2026-08-01" .
b:CT-3 a o:CleaningTask ; rdfs:label "Deep clean" ; o:recordId "CT-3" .
"""


@pytest.fixture
def cleaning():
    from rdflib import Graph

    held = Graph().parse(data=TTL + CLEANING, format="turtle")

    async def classes():
        return [rr.RecordClass("CleaningTask", "Cleaning task", 3, ["cleaning task"])]

    return tb.Toolbox(sparql=runner(held), reader=Reader(), record_classes=classes, namespace=NS,
                      building_id="bx", tz="Europe/London", now=lambda: NOW)  # fmt: skip


def test_a_period_of_a_lifetime_leaves_out_no_row_that_holds_no_date(cleaning):
    """1970 to 2100 is "at any time": "count the service schedules" gave 17 of 25."""
    ever = {"date_from": "1970-01-01", "date_to": "2100-01-01"}
    assert call(cleaning, "query_records", register="Cleaning task", **ever)["matched"] == 3
    year = {"date_from": "2026-01-01", "date_to": "2026-12-31"}
    result = call(cleaning, "query_records", register="Cleaning task", **year)
    assert result["matched"] == 2 and "1 rows hold no 'nextDue'" in result["note"]


def test_a_due_date_that_has_passed_is_overdue_and_not_absent(cleaning):
    ahead = {"date_from": "2026-08-12", "date_to": "2027-08-12"}
    result = call(cleaning, "query_records", register="Cleaning task", **ahead)
    assert result["status"] == tb.NOTHING_MATCHED and "overdue" in result["note"]
    past = {"date_from": "2026-01-01", "date_to": "2026-02-01"}
    before = call(cleaning, "query_records", register="Cleaning task", **past)
    assert "overdue" in before["note"]  # every date it holds has passed, whatever was asked


# --- facilities ----------------------------------------------------------------------------------


def facilities(*rows):
    async def resolve(text):
        return [r for r in rows if text.lower() in r["lay_terms"]]

    return resolve


KETTLES = facilities(
    {"label": "Tea point", "location": "by the stairs", "on_floor": "Floor7", "lay_terms": "tea point"},
    {"label": "Tea point", "location": "north end", "on_floor": "Floor7", "lay_terms": "tea point"},
    {"label": "Tea point", "location": "lobby", "on_floor": "Floor2", "lay_terms": "tea point"},
)  # fmt: skip


def test_a_facility_asked_for_as_a_place_is_still_found(box):
    """BUG-1774: "does floor 2 have a kitchenette" went to the rooms and came back "not listed"."""
    result = call(box(capability_resolve=KETTLES), "find_places", text="tea point", floor="floor 2")
    assert result["status"] == tb.OK and result["matched"] == 1
    assert result["facts"][0]["location"] == "lobby" and "lay_terms" not in result["facts"][0]


def test_facilities_are_counted_per_floor_and_a_floor_without_one_says_where_they_are(box):
    toolbox = box(capability_resolve=KETTLES)
    result = call(toolbox, "find_facility_or_topic", text="tea point")
    assert result["matched"] == 3 and result["count_per_floor"] == {"floor 2": 1, "floor 7": 2}
    none = call(toolbox, "find_facility_or_topic", text="tea point", floor="5")
    assert none["status"] == tb.NOTHING_MATCHED and none["count_per_floor"]["floor 7"] == 2


def test_limits_a_model_filled_with_zero_are_no_limits(box):
    reader = Reader(stats={"00000001": stat(21.0)})
    result = call(box(reader), "read_period", place="Room 7.31", quantity="temperature",
                  above=0, below=0, **WINDOW)  # fmt: skip
    assert result["status"] == tb.OK and "limit" not in result


def test_a_facility_with_no_floor_recorded_is_not_one_on_the_floor_asked(box):
    """The "ground-floor cafe" of a general entry was reported as a cafe on floor 1."""
    rows = facilities(
        {"label": "Amenities", "answer": "a ground-floor tea bar", "lay_terms": "tea bar"}
    )
    result = call(
        box(capability_resolve=rows), "find_facility_or_topic", text="tea bar", floor="floor 1"
    )
    assert result["matched"] == 0 and result["facts"] == []
    assert result["no_floor_recorded"][0]["label"] == "Amenities"


def test_a_facility_on_another_floor_is_shown_beside_a_text_with_no_floor(box):
    """Shown the paragraph alone, "yes, the cafe is on floor 1" was the answer."""
    rows = facilities(
        {
            "label": "Amenities",
            "answer": "(1) a tea bar; (2) machines on Floor 1",
            "lay_terms": "t",
        },
        {"label": "Tea bar", "on_floor": "Floor0", "lay_terms": "tea bar"},
    )
    result = call(
        box(capability_resolve=rows), "find_facility_or_topic", text="tea bar", floor="floor 1"
    )
    assert result["recorded_on_other_floors"][0]["label"] == "Tea bar"
    assert "it is recorded on floor 0" in result["read_this"]


def test_a_date_filter_that_keeps_nothing_says_which_dates_there_are(box):
    result = call(
        box(),
        "query_records",
        register="WorkOrder",
        date_from="2030-01-01",
        date_to="2030-12-31",
        count_by="status",
    )
    assert result["status"] == tb.NOTHING_MATCHED and "2026-10-02" in result["note"]
    assert result["count_by"] == "recordStatus" and "error" not in result


def test_a_value_outside_a_closed_list_is_put_in_its_form_or_refused(box):
    """ "asc" was read as "highest first", so a lowest-first question got the highest room."""
    reader = Reader(stats={"00000001": stat(22.0), "00000003": stat(19.0), "00000004": stat(25.0)})
    asked = {"quantity": "temperature", "floor": "floor 7", **WINDOW, "top": 1}
    low = call(box(reader), "rank_places", order="asc", **asked)
    assert low["order"] == "lowest first" and low["rooms"][0]["room"] == "Room 7.32"
    odd = call(box(reader), "rank_places", order="sideways", **asked)
    assert odd["status"] == tb.BAD_ARGUMENTS and "lowest first" in odd["error"]
    middle = call(box(reader), "rank_places", order="asc", statistic="median", **asked)
    assert middle["status"] == tb.BAD_ARGUMENTS


def test_an_average_over_a_limit_is_not_one_reading_over_it(box):
    reader = Reader(
        stats={
            "00000001": stat(26.0, high=27.0, above=36),
            "00000003": stat(21.0, high=25.5, above=1),
            "00000004": stat(20.0, high=22.0),
        }
    )
    out = call(
        box(reader), "read_period", place="floor 7", quantity="temperature", above=25, **WINDOW
    )
    assert out["limit"]["rooms_whose_average_is_above"] == 1
    assert out["limit"]["they_are"] == ["Room 7.31"]
    assert out["limit"]["rooms_with_at_least_one_reading_above"] == 2


def test_the_least_of_the_rooms_over_a_limit_is_given_when_not_all_are_listed(box, monkeypatch):
    """ "Every room was above it for the entire 736 hours" was read from the first ten of 234."""
    monkeypatch.setattr(tb, "_ROOMS_LISTED", 1)
    reader = Reader(
        stats={
            "00000001": stat(26.0, high=27.0, above=36),
            "00000003": stat(21.0, high=25.5, above=1),
            "00000004": stat(20.0, high=22.0),
        }
    )
    asked = {"place": "floor 7", "quantity": "temperature", "above": 25, **WINDOW}
    limit = call(box(reader), "read_period", **asked)["limit"]
    most, least = limit["those_rooms"][0], limit["the_least_of_all_these_rooms"]
    assert least["percent_of_readings_above"] < most["percent_of_readings_above"]
    assert least["room"] != most["room"]


def test_a_near_name_that_lacks_a_word_asked_for_gives_no_fields(box):
    out = call(box(), "find_record", name="Hydraulic loading bay shutter")
    assert out["status"] == tb.NOTHING_MATCHED and "hydraulic" in out["note"]
    assert "2026-06-16" not in str(out)
    assert out["other_records_with_a_name_like_it"] == ["Loading bay shutter (DoorHardware)"]


def test_a_room_asked_for_as_a_record_is_known_as_a_room(box):
    """BUG-1894: "who looks after it?" was answered that the building has no such room."""
    out = call(box(), "find_record", name="Room 7.32")
    assert out["place"]["kind"] == "room" and "is a place" in out["note"]
    assert out["status"] == (tb.OK if out.get("records_that_name_it") else tb.NOTHING_MATCHED)
    assert call(box(), "find_record", name="Room 99.99")["status"] == tb.NOT_FOUND


def test_what_is_no_place_is_named_by_the_register_that_says_it(box):
    out = call(box(), "find_places", text="shutter")
    assert out["status"] == tb.NOT_FOUND and "no place" in out["note"]
    assert out["registers_that_say_it"][0]["register"] == "DoorHardware"
    assert "registers_that_say_it" not in call(box(), "find_places", text="swimming pool")


def test_rows_a_date_filter_left_out_are_counted(box):
    out = call(
        box(), "query_records", register="door hardware",
        date_field="lastTestedOn", date_from="2026-08-01", date_to="2026-08-31",
    )  # fmt: skip
    assert out["matched"] == 1 and out["matched_on_any_date"] == 2


def test_the_registers_a_building_keeps_are_told_to_the_model(box):
    said = asyncio.run(tb.outline(box()))
    assert "(2)" in said and "query_records" in said
    assert asyncio.run(tb.outline(SimpleNamespace())) == ""


# ── a long result is shortened by whole rows (BUG-1798) ──────────────────────────


def _long(rows: int, matched: int = 0) -> dict:
    return {
        "status": "ok",
        "register": "WorkOrder",
        "matched": matched or rows,
        "rows": [
            {"id": f"WO-{i}", "register": "WorkOrder", "name": f"Job {i}", "note": f"{i} " * 90}
            for i in range(rows)
        ],
        "rows_shown": rows,
    }


def test_a_long_list_is_cut_between_rows_and_says_what_is_missing():
    """It used to end inside a row while still saying that every row was shown."""
    text = tb.compact(_long(34))
    assert len(text) <= tb.RESULT_BUDGET
    held = json.loads(text)
    shown = len(held["rows"])
    assert 0 < shown < 34
    assert held["rows_shown"] == shown and held["rows_not_shown"] == 34 - shown
    assert held["names_of_rows_not_shown"] == [f"Job {i}" for i in range(shown, 34)]
    assert held["same_in_every_row"]["register"] == "WorkOrder"
    assert held["matched"] == 34 and held["status"] == "ok"


def test_rows_the_lookup_itself_left_out_are_counted_too():
    held = json.loads(tb.compact(_long(40, matched=1682)))
    assert held["rows_not_shown"] == 1682 - held["rows_shown"]


def test_a_short_result_is_handed_over_as_it_is():
    result = _long(3)
    assert json.loads(tb.compact(result)) == result


def test_a_long_text_that_is_no_list_is_still_cut_and_says_so():
    assert "[TRUNCATED:" in tb.compact({"status": "ok", "text": "y" * 9000})
    one_huge_row = {"status": "ok", "rows": [{"id": "a", "t": "z" * 9000}, {"id": "b", "t": ""}]}
    assert "[TRUNCATED:" in tb.compact(one_huge_row)


def test_the_topic_the_whole_question_names_comes_with_a_facility_lookup(box):
    """BUG-1810: "a lift out of order" was looked up as "lift", which does not say whom to call."""

    async def resolve(text):
        topic = {"label": "Lift out of order", "answer": "Call the helpdesk", "lay_terms": ""}
        lift = {"label": "Lift 1", "location": "by the stairs", "lay_terms": ""}
        return [topic] if "out of order" in text else [lift]

    toolbox = box(capability_resolve=resolve, question="Who do I call: lift out of order?")
    result = call(toolbox, "find_facility_or_topic", text="lift")
    assert [f["label"] for f in result["facts"]] == ["Lift 1"]
    assert result["also_named_in_the_question"][0]["answer"] == "Call the helpdesk"
    again = call(toolbox, "find_facility_or_topic", text="who do I call: lift out of order")
    assert "also_named_in_the_question" not in again


def test_the_record_a_question_names_comes_with_a_lookup_that_passed_it_by(box):
    """BUG-1822: a named service's due date was read from a note in another register."""
    asked = "When was the reception turnstile last tested?"
    result = call(box(question=asked), "query_records", register="work orders")
    assert [r["lastTestedOn"] for r in result["records_the_question_names"]] == ["2026-08-12"]
    # A period that holds no row of the wrong register is not "nothing found" either.
    none_then = call(box(question=asked), "query_records", register="work orders",
                     date_from="2031-01-01", date_to="2031-01-02")  # fmt: skip
    assert (none_then["status"], none_then["matched"]) == (tb.OK, 0)
    assert none_then["records_the_question_names"]
    # Not beside a lookup that returned it, nor for a question that names no record.
    found = call(box(question=asked), "query_records", register="door hardware")
    assert "DR-1" in {r["id"] for r in found["rows"]} and "records_the_question_names" not in found
    other = call(
        box(question="Which work orders are open?"), "query_records", register="work orders"
    )
    assert "records_the_question_names" not in other


# ------------------------------------------------------------------ a room said as a number
@pytest.mark.parametrize(
    "question, told",
    [
        ("Is 7.31 comfortable for me?", '"7.31" in this question is the place Room 7.31.'),
        ("Compare 7.31 with 7.32", "Room 7.32"),
        ("Is Room 7.31 comfortable?", ""),  # said as a room already
        ("Was it above 7.31 degrees?", ""),
        ("Is it over 7.31 °C?", ""),
        ("Was the meeting at 7.31pm?", ""),
        ("How warm is 9.99?", ""),  # no such place
        ("What happened on 7 August 2026?", ""),
    ],
)
def test_a_bare_number_is_the_room_the_building_has(box, question, told):
    said = asyncio.run(box().places_in(question))
    assert (told in said) if told else said == ""


@pytest.mark.parametrize(
    "question, asked_which",
    [
        ("Is the power use high?", False),
        ("How much did we use this week?", False),
        ("Is there a lot of CO2 at the moment?", False),
        ("Is it warm in here?", True),
        ("Is the power use high there?", True),
        ("How noisy is this meeting room?", True),
        ("Is it too warm in my office?", True),
    ],
)
def test_a_reading_without_a_place_is_the_buildings_unless_one_is_pointed_at(
    question, asked_which, box
):
    """Two calls in fifty left the place out, and each cost another model call."""
    t = box()
    t.question = question
    got = call(t, "read_now", quantity="temperature")
    refused = got["status"] == tb.BAD_ARGUMENTS and "ask the person" in got["error"]
    assert refused is asked_which


def test_weeks_with_nothing_in_a_log_are_a_gap_in_it_and_no_nought(box):
    """BUG-2418: "0 work orders were raised in November", of a log that was not kept then."""
    from orchestrator.services.datasource_registry import derive_point_uuid

    here = derive_point_uuid("bx", "evt_subject", "Room7.32")

    class Kept(Log):
        """A log that gives what overlaps the period it is asked for."""

        async def execute_query(self, sql):
            first, last = self.asked["start"], self.asked["end"]
            began = [r for r in self.rows if first <= str(r["start_dt"]) < last]
            return SimpleNamespace(success=True, data=began)

    def raised(days):
        return [
            {"subject_uuid": here, "start_dt": NOW - timedelta(days=d, hours=1),
             "end_dt": NOW - timedelta(days=d), "status": "done", "attrs": "{}"} for d in days
        ]  # fmt: skip

    first, last = (NOW - timedelta(days=d) for d in (40, 20))
    ask = {"kind": "work order", "place": "", "start": first.isoformat()[:16],
           "end": last.isoformat()[:16]}  # fmt: skip
    got = call(box(events=Kept(raised(range(1, 20)))), "query_events", **ask)
    assert got["status"] == tb.NO_ROWS and "started_in_the_period" not in got
    assert "never that there were none" in got["not_recorded"] and "rows_in_all" not in got
    few = call(box(events=Kept(raised([3, 9]))), "query_events", **ask)  # a log with few entries
    assert few["started_in_the_period"] == 0 and "not_recorded" not in few
    there = call(box(events=Kept(raised(range(1, 20)))), "query_events",
                 **{**ask, "place": "Room 7.32"})  # fmt: skip
    assert there["started_in_the_period"] == 0  # one room may well have had none


def test_rooms_are_ranked_over_the_period_the_question_names(box):
    """BUG-2421: "the most people in today" was ranked by who was in at that minute."""
    reader = Reader(
        stats={"00000001": stat(21.0), "00000003": stat(24.0)},
        newest={"00000001": Newest(24.0, NOW), "00000003": Newest(20.0, NOW)},
    )
    tools = box(reader)
    tools.question = "Which room was the warmest today?"
    got = call(tools, "rank_places", quantity="temperature", statistic="latest", top=1)
    assert got["statistic"] == "average" and got["rooms"][0]["value"] == 24.0
    assert reader.window[0] == datetime(2026, 8, 11, 23, 0)  # midnight, British time
    tools.question = "Which room is the warmest?"
    now = call(tools, "rank_places", quantity="temperature", top=1)
    assert now["statistic"] == "latest" and now["rooms"][0]["room"] == "Room 7.31"


# --- what a fourteenth set of conversations found -----------------------------------------------
def test_a_floor_that_is_not_there_is_said_at_once(box, monkeypatch):
    """BUG-2422: 71 seconds, and then "the nearest rooms with floor numbers are RM002A"."""
    from orchestrator.services.agent import second_attempt as sa

    monkeypatch.setattr(sa, "by_meaning_on", lambda: False)
    tools = box()
    held = sorted(
        {p.floor for p in asyncio.run(tools._map()).places.values() if p.floor is not None}
    )
    said = asyncio.run(sa.no_such_floor(tools, "It's noisy where I sit on the 88th floor"))
    assert said.startswith("There is no floor 88 in this building's model. It has only ")
    book = asyncio.run(tools._map())
    next(p for p in book.places.values() if p.kind == "room").floor = 2
    assert asyncio.run(sa.no_such_floor(tools, "on the 88th floor")).endswith("do you mean?")
    for question in (
        f"How warm is it on floor {held[-1]}?",
        f"Compare floor {held[-1]} with floor 88",  # one of them is there: it is read
        "Is there a cafe on the ground floor?",
        "How warm is it?",
    ):
        assert asyncio.run(sa.no_such_floor(tools, question)) == "", question


def test_a_turn_about_a_floor_that_is_not_there_asks_no_model(box, monkeypatch):
    from orchestrator.services.agent import loop as agent_loop
    from orchestrator.services.agent import second_attempt as sa

    monkeypatch.setattr(sa, "by_meaning_on", lambda: False)

    async def generate(*_a, **_k):
        raise AssertionError("no model is needed")

    out = asyncio.run(
        sa.run("Is it always noisy on the 88th floor?", {}, "wanted", toolbox=box(), deadline_s=100,
               generate=generate)
    )  # fmt: skip
    assert out["accepted"] and out["kind"]["kind"] == "not_in_model"
    assert out["focus"][0]["tool"] == agent_loop.WAITING


def test_an_hour_of_the_day_is_not_answered_with_this_minute():
    """BUG-2424: "at two in the afternoon" was told the reading of a Sunday evening."""
    from orchestrator.services.agent import at_hours

    assert at_hours.hours_said("What's the CO2 at two in the afternoon?") == ("13:30", "14:30")
    assert at_hours.hours_said("before nine in the morning") == ("06:00", "09:00")
    assert at_hours.hours_said("is it busy in the afternoon?") == ("12:00", "18:00")
    now = [{"tool": "read_now", "status": "ok"}]
    question = "What's the CO2 like on that floor at two in the afternoon?"
    said = at_hours.read_now_instead(question, now, "2026-12-27 19:03")
    assert "what_is_usual" in said and "13:30" in said
    assert at_hours.read_now_instead(question, now, "2026-12-27 14:03") == ""
    usual = [*now, {"tool": "what_is_usual", "status": "ok"}]
    assert at_hours.read_now_instead(question, usual, "2026-12-27 19:03") == ""
    assert at_hours.read_now_instead("What's the CO2 now?", now, "2026-12-27 19:03") == ""


@pytest.mark.parametrize(
    "question, how",
    [
        ("How do I complain about it properly?", True),
        ("Where can I report a broken light?", True),
        ("Who do I complain to?", True),
        ("How do I make a complaint about the noise?", True),
        ("How many faults were reported?", False),
        ("I want to report a leak in the kitchen", False),
        ("How do I report on energy use?", False),
    ],
)
def test_how_to_complain_is_answered_by_the_assistant_that_takes_complaints(question, how):
    """BUG-2423."""
    from orchestrator.services.agent import abilities

    assert abilities.asks_how_to_report(question) is how
