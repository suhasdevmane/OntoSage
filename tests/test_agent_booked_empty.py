# -*- coding: utf-8 -*-
"""Rooms that are booked now and stand empty: the bookings beside the people counted."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from orchestrator.services.agent import booked_empty, first_attempt
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest
from orchestrator.services.datasource_registry import derive_point_uuid
from tests.building_files import runner
from tests.test_agent_find_rooms import Log
from tests.test_agent_toolbox import Reader

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
NOW = datetime(2026, 8, 12, 9, 30)  # UTC, a Wednesday; 10:30 in the building
PEOPLE = {"0000000a": 0.0, "0000000b": 6.0}
ASKED = "are there any spaces reserved but not currently in use?"


def _turtle() -> str:
    out = [
        f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
brick:Conference_Room rdfs:subClassOf brick:Location .
b:L7 a brick:Floor ; rdfs:label "Level 7" ."""
    ]
    for name in ("7.01", "7.02", "7.03", "7.04"):
        out.append(
            f'b:Room{name} a brick:Conference_Room ; rdfs:label "Room {name}" ; '
            "brick:isPartOf b:L7 ."
        )
    for name, series in (("7.01", "0000000a"), ("7.02", "0000000b")):
        out.append(
            f'b:p{series} a brick:Occupancy_Count_Sensor ; rdfs:label "Room {name} people" ; '
            f"brick:hasLocation b:Room{name} ; ref:hasExternalReference b:r{series} . "
            f'b:r{series} ref:hasTimeseriesId "{series}" ; ref:storedAt b:main_store .'
        )
    return "\n".join(out)


def _booking(room: str, status: str = "confirmed", hours: float = 2.0) -> Dict[str, Any]:
    begun = NOW - timedelta(hours=1)
    return {
        "event_type": "booking",
        "subject_uuid": derive_point_uuid("bx", "evt_subject", f"Room{room}"),
        "start_dt": begun,
        "end_dt": begun + timedelta(hours=hours),
        "status": status,
        "attrs": "{}",
    }


class LogOfPeriods(Log):
    """A log that gives back what runs in the period it is asked for, as the store does."""

    async def execute_query(self, sql):
        _kind, start, end = self.asked
        found = [r for r in self.rows if str(r["start_dt"]) <= end and str(r["end_dt"]) > start]
        return SimpleNamespace(success=self.ok, data=found)


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


@pytest.fixture(scope="module")
def graph():
    import rdflib

    g = rdflib.Graph()
    g.parse(data=_turtle(), format="turtle")
    return g


def _ask(graph, question: str, rows, **given) -> Dict[str, Any]:
    box = tb.Toolbox(
        sparql=runner(graph),
        reader=Reader(newest={u: Newest(v, NOW) for u, v in PEOPLE.items()}),
        namespace=NS,
        building_id="bx",
        tz="Europe/London",
        now=lambda: NOW,
        events=LogOfPeriods(rows),
        question=question,
    )
    call = {"kind": "booking", "start": "2026-08-12 10:30", "end": "2026-08-12 10:30", **given}
    return asyncio.run(box.call("query_events", call))


def test_a_booked_room_with_nobody_in_it_is_named(graph) -> None:
    """The bookings of the day alone were read, and the answer was that there are none."""
    got = _ask(graph, ASKED, [_booking("7.01"), _booking("7.02"), _booking("7.03")])
    now = got["booked_now"]
    assert now["rooms_booked_or_timetabled"] == 3
    assert (now["of_these_nobody_is_in"], now["of_these_somebody_is_in"]) == (1, 1)
    assert now["of_these_no_people_count_is_known"] == 1
    assert [r["room"] for r in now["booked_and_empty"]] == ["Room 7.01"]
    assert "10:30" not in now["booked_and_empty"][0]["taken"]


def test_the_rooms_come_before_the_closure(graph) -> None:
    """82 rooms were booked and 81 empty, and the answer was that the building is closed."""
    got = _ask(graph, ASKED, [_booking("7.01"), _booking("7.02"), _booking("7.03")])
    assert (
        list(got)[1:3] == ["read_first", "booked_now"] and got["read_first"] == booked_empty.FIRST
    )
    steps = [{"tool": "query_events", "result": got}]
    said = booked_empty.left_out("The building is closed until 4 January.", steps)
    assert "3 rooms are booked" in said and "counted in 1 of them" in said
    assert not booked_empty.left_out("3 rooms are booked now; 1 of them stands empty.", steps)
    assert booked_empty.left_out("It opens at 10.15 on 11 January.", steps)
    assert not booked_empty.left_out("It is closed.", [{"tool": "query_events", "result": {}}])


WHY = "Why is it that 27 rooms are booked or timetabled, and 26 of those have no people present?"


def test_why_booked_rooms_are_empty_is_not_answered_from_the_booking(graph) -> None:
    """ "It is booked, so the room is in use" was told of a room with nobody in it."""
    assert booked_empty.asks_why(WHY) and not booked_empty.asked(WHY)
    assert not booked_empty.asks_why("Why is room 2.01 booked?")
    assert booked_empty.lookups(WHY, "the building", NOW)[0][0] == "query_events"
    assert "nobody may be called present" in booked_empty.context(WHY)
    got = _ask(graph, WHY, [_booking("7.01"), _booking("7.02")])
    assert got["booked_now"]["of_these_nobody_is_in"] == 1


def test_booked_and_empty_upstairs_is_of_the_upper_floors(graph) -> None:
    """Asked of upstairs, the answer gave the numbers of the whole building and floor 1."""
    upstairs = "Are there any spaces reserved but not in use upstairs?"
    assert booked_empty.asked(upstairs)
    got = _ask(graph, upstairs, [_booking("7.01")])
    # The one floor of this building is its ground floor, so nothing is left out.
    assert got["booked_now"]["rooms_booked_or_timetabled"] == 1

    async def above(_tools):
        return [8]

    import unittest.mock as mock

    with mock.patch.object(tb.upstairs, "floors", above):
        assert "booked_now" not in _ask(graph, upstairs, [_booking("7.01")])


def test_what_is_booked_for_later_in_the_hour_is_not_booked_now(graph) -> None:
    """ "10 rooms are booked at the moment", of five, and five more booked for eight at seven."""
    later = _booking("7.03")
    later["start_dt"] = NOW + timedelta(minutes=40)
    later["end_dt"] = NOW + timedelta(minutes=70)
    got = _ask(graph, ASKED, [_booking("7.01"), later])["booked_now"]
    assert got["rooms_booked_or_timetabled"] == 1
    assert [r["room"] for r in got["booked_and_empty"]] == ["Room 7.01"]


def test_no_booking_now_is_an_answer_too(graph) -> None:
    got = _ask(graph, ASKED, [])
    assert got["status"] == tb.OK and got["booked_now"]["rooms_booked_or_timetabled"] == 0


def test_other_questions_of_bookings_get_no_such_list(graph) -> None:
    assert "booked_now" not in _ask(graph, "how many bookings are there now?", [_booking("7.01")])


def test_a_booking_that_runs_is_not_told_as_done(graph) -> None:
    """150 rooms booked until the evening were told as finished at three in the afternoon."""
    rows = [
        _booking("7.01", "done"),
        _booking("7.02", "done", hours=0.5),
        _booking("7.03", "cancelled"),
    ]
    got = _ask(
        graph,
        "what is booked today?",
        rows,
        start="2026-08-12 00:00",
        end="2026-08-12 23:59",
    )
    assert got["by_status"] == {"running now": 1, "done": 1, "cancelled": 1}


def test_a_booking_that_has_not_begun_is_not_told_as_running(graph) -> None:
    later = _booking("7.01", "done")
    later["start_dt"] = NOW + timedelta(hours=1)
    later["end_dt"] = NOW + timedelta(hours=2)
    day = {"start": "2026-08-12 00:00", "end": "2026-08-12 23:59"}
    assert _ask(graph, "what is booked today?", [later], **day)["by_status"] == {"to come": 1}


@pytest.mark.parametrize(
    "question, is_it",
    [
        (ASKED, True),
        ("Which rooms are booked but empty?", True),
        ("Are any meeting rooms booked and nobody is in them?", True),
        ("any ghost bookings right now?", True),
        ("are there empty rooms that are reserved", True),
        ("Which rooms are empty and not booked?", False),
        ("Which rooms are free now?", False),
        ("How often were booked rooms left empty last month?", False),
        ("What happens if I book a room and nobody turns up?", False),
        ("Is the lecture theatre booked today?", False),
    ],
)
def test_what_asks_for_booked_and_empty_rooms(question: str, is_it: bool) -> None:
    assert booked_empty.asked(question) is is_it
    known = first_attempt.lookups_known(question, [])
    found = [a for tool, a in known if tool == "query_events" and a.get("start") == a.get("end")]
    assert bool(found) is is_it
    assert bool(booked_empty.context(question)) is is_it
