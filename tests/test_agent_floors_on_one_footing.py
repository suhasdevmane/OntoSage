# -*- coding: utf-8 -*-
"""Floors set beside each other are read alike (BUG-2352).

One floor has a sensor of the floor itself and every other has only its rooms'. "Which floor had the
worst air?" set the highest of a floor's rooms beside that one sensor, and the floor whose every room
was the worst came last.
"""

import asyncio
from datetime import datetime

import pytest

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import toolbox as tb
from tests.building_files import runner
from tests.test_agent_first_questions_of_a_new_building import Reader

pytestmark = pytest.mark.unit

NS = "http://example.net/quay#"
NOW = datetime(2026, 12, 23, 16, 0)
HEAD = f"""@prefix q: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
q:Quay a brick:Building ; rdfs:label "Quay House" .
q:F1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf q:Quay .
q:F2 a brick:Floor ; rdfs:label "Floor 2" ; brick:isPartOf q:Quay .
"""


def _sensor(at, series):
    return (
        f'q:{series} a brick:CO2_Level_Sensor, brick:CO2_Sensor ; rdfs:label "{series}" ; '
        f"brick:isPointOf q:{at} ; ref:hasExternalReference q:r{series} .\n"
        f'q:r{series} ref:hasTimeseriesId "{series}" ; ref:storedAt q:readings .\n'
    )


def _room(name, floor):
    return f'q:{name} a brick:Room ; rdfs:label "Room {name[1:]}" ; brick:isPartOf q:{floor} .\n'


ROOMS = "".join(_room(n, f) for n, f in (("R101", "F1"), ("R102", "F1"), ("R201", "F2"), ("R202", "F2")))  # fmt: skip
MEANS = {"A101": 700.0, "A102": 1100.0, "A201": 1080.0, "A202": 1180.0, "AF2": 900.0}


@pytest.fixture
def ask():
    from rdflib import Graph

    cat.invalidate()

    def make(sensors, question="Which floor had the worst air?"):
        graph = Graph().parse(data=HEAD + ROOMS + sensors, format="turtle")

        async def nothing(_q):
            return []

        return tb.Toolbox(
            sparql=runner(graph), reader=Reader(MEANS), concept_resolve=nothing, namespace=NS,
            building_id="quay", tz="UTC", now=lambda: NOW, question=question,
        )  # fmt: skip

    yield make
    cat.invalidate()


IN_ROOMS = "".join(_sensor(f"R{n}", f"A{n}") for n in (101, 102, 201, 202))
DAY = {"start": "2026-12-22T00:00", "end": "2026-12-22T23:59"}


def _floors(tools, statistic):
    given = {"quantity": "CO2", "of": "floors", "order": "highest first", "statistic": statistic}
    got = asyncio.run(tools.call("rank_places", {**given, **DAY}))
    assert got["status"] == "ok"
    return got


@pytest.mark.parametrize("statistic, first", [("highest", 1180.0), ("average", 1130.0)])
def test_a_floor_with_its_own_sensor_is_read_as_its_rooms_beside_the_others(ask, statistic, first):
    got = _floors(ask(IN_ROOMS + _sensor("F2", "AF2")), statistic)
    assert [(f["floor"], f["value"]) for f in got["floors"]][0] == ("Floor 2", first)
    assert all("one sensor each" in f["read_from"] for f in got["floors"])


def test_floors_that_all_have_their_own_sensor_keep_it(ask):
    got = _floors(ask(IN_ROOMS + _sensor("F2", "AF2") + _sensor("F1", "A101")), "average")
    assert not any("one sensor each" in f["read_from"] for f in got["floors"])


def test_the_highest_of_a_floor_is_not_called_its_average(ask):
    got = _floors(ask(IN_ROOMS), "highest")
    assert "single reading" in got["each_value_is"]
    assert "each_value_is" not in _floors(ask(IN_ROOMS), "average")


def test_two_floors_that_are_compared_are_read_alike(ask):
    tools = ask(IN_ROOMS + _sensor("F2", "AF2"), "Is floor 2 worse than floor 1?")
    sides = [{"place": f, **DAY} for f in ("floor 1", "floor 2")]
    got = asyncio.run(tools.call("compare", {"quantity": "CO2", "sides": sides}))
    assert [s.get("average") for s in got["sides"]] == [900.0, 1130.0]
    assert all("one sensor each" in s["read_as"] for s in got["sides"])


# --- a room that is not there -------------------------------------------------------------------
_NOT_THERE = [
    {
        "tool": "what_is_usual",
        "status": "not_found",
        "arguments": {"place": "room 3.24", "quantity": "temperature"},
        "result": {"rooms_with_the_nearest_numbers": ["Room 3.22", "Room 3.26"]},
    }
]


@pytest.mark.parametrize(
    "answer, sent_back",
    [
        ("The documents do not contain a usual temperature record for room 3.24.", True),
        ("I don't have a temperature reading for room 3.24.", True),
        ("There is no Room 3.24 in the building model. Did you mean 3.22?", False),
        ("I couldn't find a room 3.24 here. The nearest are 3.22 and 3.26.", False),
        ("Room 3.24 does not exist in this building.", False),
    ],
)
def test_a_room_that_is_not_there_is_said_not_to_be(answer, sent_back):
    from orchestrator.services.agent import second_attempt as sa

    assert bool(sa.no_such_place_unsaid(_NOT_THERE, answer)) is sent_back
    read = {"tool": "read_now", "status": "ok", "arguments": {"place": "Room 3.22"}, "result": {}}
    assert not sa.no_such_place_unsaid([*_NOT_THERE, read], answer)


def test_rooms_offered_in_its_place_were_not_read():
    """ "The records contain no temperature readings for those rooms either" was said of three rooms
    that each have a sensor, and nobody had looked (BUG-2355)."""
    from orchestrator.services.agent import second_attempt as sa

    said = "The nearest are Room 3.22 and Room 3.26, but there are no readings for those rooms."
    assert sa.absence_not_looked_for(_NOT_THERE, said) == "3.22"


def test_the_refusal_of_a_room_that_is_not_there_is_not_judged_off_topic():
    import inspect

    from orchestrator.workflow import _orchestrator as orch

    source = inspect.getsource(orch._relevance_gated)
    assert source.index('"referent_refusal_result"') < source.index("gate.relevance_verdict(")


# --- hours of something else ---------------------------------------------------------------------
_HOURS = [
    {
        "tool": "find_facility_or_topic",
        "status": "ok",
        "arguments": {"text": "Working Hours"},
        "result": {
            "facts": [
                {"label": "Working Hours", "answer": "Open 07:00 to 22:00 on weekdays."},
                {"label": "Catering", "answer": "The ground-floor café is open 08:00 to 16:30."},
            ]
        },
    }
]


@pytest.mark.parametrize(
    "question, answer, sent_back",
    [
        ("What time do they stop taking deliveries?",
         "Deliveries are accepted until closing time, 22:00 on weekdays.", True),
        ("What time do they stop taking deliveries?",
         "No hours are recorded for deliveries. The building itself closes at 22:00.", False),
        ("When does the café close?", "The café closes at 16:30.", False),
        ("When does the library close?", "The library closes at 10 pm.", True),
        ("What time does the building close on Monday?", "It closes at 22:00.", False),
        ("When can students get in?", "From 07:00.", False),
        ("How many deliveries came?", "Four, the last at 22:00.", False),
    ],
)  # fmt: skip
def test_the_buildings_hours_are_not_those_of_everything_in_it(question, answer, sent_back):
    from orchestrator.services.agent import second_attempt as sa

    assert bool(sa.hours_of_something_else(question, answer, _HOURS)) is sent_back


# --- the most people in a room ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "said, asks",
    [
        ("Which rooms had the most people in them yesterday?", True),
        ("Which room has the most people right now?", True),
        ("Which labs saw the largest number of students last week?", True),
        ("Which rooms were busiest last week?", False),
        ("Which rooms hold the most people?", False),
    ],
)
def test_the_most_people_is_how_many_were_there_together(said, asks):
    """BUG-2359: "the rooms with the most people had 3.18", an average of a day and a night."""
    assert bool(tb._HAD_THE_MOST_PEOPLE_RE.search(said)) is asks


# --- the people of several rooms, beside what is usual --------------------------------------------
def test_the_people_of_a_building_are_added_up_before_they_are_compared():
    """BUG-2404: "an average of 1.23 people in the building this week" was one room's average."""
    from rdflib import Graph

    cat.invalidate()
    counters = "".join(
        f'q:P{n} a brick:Occupancy_Count_Sensor ; rdfs:label "People {n}" ; brick:isPointOf q:R{n} ; '
        f'ref:hasExternalReference q:rP{n} .\nq:rP{n} ref:hasTimeseriesId "P{n}" ; ref:storedAt q:readings .\n'
        for n in (101, 102, 201, 202)
    )
    graph = Graph().parse(data=HEAD + ROOMS + counters, format="turtle")

    async def nothing(_q):
        return []

    tools = tb.Toolbox(
        sparql=runner(graph), reader=Reader({f"P{n}": 3.0 for n in (101, 102, 201, 202)}),
        concept_resolve=nothing, namespace=NS, building_id="quay", tz="UTC", now=lambda: NOW,
        question="How does this week compare with a normal week?",
    )  # fmt: skip
    got = asyncio.run(
        tools.call(
            "compare_with_usual",
            {"place": "the building", "quantity": "people", "start": "2026-12-21T00:00",
             "end": "2026-12-23T16:00"},
        )
    )  # fmt: skip
    cat.invalidate()
    assert got["average"] == 12.0 and got["usual_average"] == 12.0, got
    assert "4 rooms added up" in got["the_figures_are"]


def test_air_quality_read_by_co2_sensors_alone_has_the_range_of_co2(ask, monkeypatch):
    """BUG-2411: "no limit is recorded, so we cannot say whether that value is acceptable"."""
    of_the_air = IN_ROOMS.replace(
        "a brick:CO2_Level", "a brick:Air_Quality_Sensor, brick:CO2_Level"
    )
    tools = ask(of_the_air, "Is the air ok?")
    asked = {"place": "the building", "quantity": "air quality", **DAY}
    got = asyncio.run(tools.call("read_period", asked))
    assert got["status"] == "ok" and got["recommended_range"]["to"] == 1000.0, got


def test_one_metered_floor_is_not_the_whole_building(ask):
    """BUG-2415: a server room's power sensor was given as the electricity of the building."""
    power = (
        'q:E1 a brick:Electric_Power_Sensor ; rdfs:label "Server Room Power (kW)" ; '
        "brick:isPointOf q:F1 ; ref:hasExternalReference q:rE1 .\n"
        'q:rE1 ref:hasTimeseriesId "E1" ; ref:storedAt q:readings .\n'
    )
    tools = ask(power, "How much electricity did we use yesterday?")
    got = asyncio.run(
        tools.call("read_period", {"place": "the building", "quantity": "electricity", **DAY})
    )
    assert got["status"] == "ok", got
    assert "nothing measures it on 1 other" in got["only_metered_on"], got
    assert "Only Floor 1 has a sensor" in got["_goes_with"]["text"]
