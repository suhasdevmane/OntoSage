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


# --- "too hot", with no figure given ------------------------------------------------------------
def _warm(at, series, unit):
    return (
        f'q:{series} a brick:Zone_Air_Temperature_Sensor ; rdfs:label "{series}" ; '
        f"brick:isPointOf q:{at} ; brick:hasUnit <http://qudt.org/vocab/unit/{unit}> ; "
        f"ref:hasExternalReference q:r{series} .\n"
        f'q:r{series} ref:hasTimeseriesId "{series}" ; ref:storedAt q:readings .\n'
    )


@pytest.mark.parametrize(
    "unit, readings, limit", [("DEG_C", (22.0, 27.5), 26.0), ("DEG_F", (71.0, 81.0), 78.8)]
)
def test_the_recommended_end_is_the_limit_in_the_unit_read_here(ask, unit, readings, limit):
    MEANS.update(dict(zip(("T101", "T102"), readings)))
    tools = ask(_warm("R101", "T101", unit) + _warm("R102", "T102", unit), "Which were too hot?")
    given = {"place": "the building", "quantity": "temperature", "above": "recommended", **DAY}
    got = asyncio.run(tools.call("read_period", given))
    assert got["status"] == "ok"
    assert got["limit"]["above"] == limit
    assert got["limit"]["rooms_whose_average_is_above"] == 1
    assert "102" in got["limit"]["they_are"][0]


def test_a_quantity_with_no_range_is_read_without_a_limit(ask, monkeypatch):
    from orchestrator.services.agent import judgement

    monkeypatch.setattr(judgement, "recommended", lambda *_a: None)
    given = {"place": "the building", "quantity": "CO2", "above": "recommended", **DAY}
    got = asyncio.run(ask(IN_ROOMS).call("read_period", given))
    assert got["status"] == "ok" and "limit" not in got


@pytest.mark.parametrize(
    "question, wanted",
    [
        ("Which rooms were too hot last week?", ("the building", "temperature", "above")),
        ("Were any rooms too cold yesterday?", ("the building", "temperature", "below")),
        ("Which rooms on floor 3 were too stuffy last week?", ("floor 3", "CO2", "above")),
        ("How many rooms were too dry last month?", ("the building", "humidity", "below")),
        ("Which rooms are too hot?", None),
        ("Which rooms were hotter than 25 degrees last week?", None),
        ("Which rooms were too hot last week, above 24 °C?", None),
        ("Was it too hot in Room 101 last week?", None),
        ("Which rooms were too noisy last week?", None),
    ],
)
def test_rooms_that_were_too_something_are_read_against_the_range(question, wanted):
    from orchestrator.services.agent import first_attempt

    got = first_attempt._rooms_past_the_range(question)
    if wanted is None:
        assert got == []
        return
    ((tool, given),) = got
    assert tool == "read_period" and given[wanted[2]] == "recommended"
    assert (given["place"], given["quantity"]) == wanted[:2]
    assert given["start"] < given["end"]


def test_two_searches_after_a_reading_do_not_take_its_place():
    from orchestrator.services.agent import loop

    def step(tool, **given):
        return {"tool": tool, "arguments": given, "status": "ok", "result": {}}

    reading = step("read_period", place="the building", quantity="temperature")
    texts = [step("find_facility_or_topic", text="hot"), step("search_documents", query="hot")]
    assert [s["tool"] for s in loop.focus([reading, *texts])] == ["read_period", "search_documents"]
    assert [s["tool"] for s in loop.focus(texts)] == ["find_facility_or_topic", "search_documents"]
    two = [step("query_records", register="permits"), reading]
    assert [s["tool"] for s in loop.focus(two)] == ["query_records", "read_period"]


@pytest.mark.parametrize(
    "question, said",
    [
        ("How many hours was the worst one over?", True),
        ("And how many hours were they above it?", True),
        ("How many hours was it like that?", True),
        ("How many hours is the building open?", False),
        ("How many hours did the lift run last week?", False),
    ],
)
def test_how_many_hours_over_is_how_long(question, said):
    from orchestrator.services.agent import first_attempt

    earlier = [{"tool": "read_period", "arguments": {"quantity": "CO2", "above": "recommended"}}]
    assert first_attempt._asks_how_long(question, earlier) is said


@pytest.mark.parametrize(
    "question, over",
    [
        ("Which rooms on floor 2 were too stuffy last week?", 2),
        ("Were any rooms on floor 2 too stuffy last week?", 2),
        ("Was floor 2 too stuffy last week?", None),
    ],
)
def test_rooms_that_are_asked_about_are_read_and_not_the_floors_own_sensor(ask, question, over):
    tools = ask(IN_ROOMS + _sensor("F2", "AF2"), question)
    given = {"place": "floor 2", "quantity": "CO2", "above": "recommended", **DAY}
    got = asyncio.run(tools.call("read_period", given))
    assert got["status"] == "ok"
    if over is None:
        assert got["average"] == 900.0
    else:
        assert got["limit"]["rooms_whose_average_is_above"] == over


def test_a_floor_is_read_itself_where_no_room_measures_it(ask):
    tools = ask(_sensor("F2", "AF2"), "Which rooms on floor 2 were too stuffy last week?")
    got = asyncio.run(tools.call("read_period", {"place": "floor 2", "quantity": "CO2", **DAY}))
    assert got["status"] == "ok" and got["average"] == 900.0


# --- machines, and what few of them measure ------------------------------------------------------
MACHINES = (
    'q:HP1 a brick:Heat_Pump ; rdfs:label "Heat Pump 1 — Plant" ; brick:isPartOf q:F1 .\n'
    'q:T9 a brick:Air_Temperature_Sensor ; rdfs:label "Heat Pump 1 leaving air temperature" ; '
    "brick:isPointOf q:HP1 ; ref:hasExternalReference q:rT9 .\n"
    'q:rT9 ref:hasTimeseriesId "T9" ; ref:storedAt q:readings .\n'
    'q:CP1 a brick:Pump ; rdfs:label "Chilled Water Pump 1" ; brick:isPartOf q:F1 .\n'
    'q:HW1 a brick:Pump ; rdfs:label "Hot Water Circulation Pump 1" ; brick:isPartOf q:F1 .\n'
    'q:V1 a brick:Vibration_Sensor ; rdfs:label "Lift Vibration Sensor, Floor 1" ; '
    "brick:isPointOf q:F1 ; ref:hasExternalReference q:rV1 .\n"
    'q:rV1 ref:hasTimeseriesId "V1" ; ref:storedAt q:readings .\n'
)


@pytest.mark.parametrize("said", ["chilled water pump 1", "hot water pump 1"])
def test_a_machine_is_the_one_of_that_name_and_no_other_with_its_number(ask, said):
    """The alarms of "Heat Pump 1" were given as those of a pump that has no readings."""
    got = asyncio.run(ask(MACHINES, f"How is {said}?").call("find_places", {"text": said}))
    names = [p["name"] for p in got["places"]]
    assert len(names) == 1 and "Heat Pump" not in names[0], got
    assert set(said.split()) <= set(names[0].lower().split())


def test_what_one_sensor_reads_is_said_to_be_that_and_is_among_what_is_measured(ask):
    """ "No vibration sensor in the building", of one whose lift had just been read."""
    tools = ask(MACHINES, "Is anything vibrating?")
    got = asyncio.run(
        tools.call("read_period", {"place": "the building", "quantity": "vibration", **DAY})
    )
    assert got["the_only_sensors_of_it"] == ["Lift Vibration Sensor, Floor 1"], got
    assert "'Lift Vibration Sensor, Floor 1'" in got["_goes_with"]["text"]
    listed = asyncio.run(tools.call("what_is_measured", {"about": "vibration"}))
    assert listed["status"] == "ok" and listed["quantities"][0]["sensors"] == 1, listed
