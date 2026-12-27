# -*- coding: utf-8 -*-
""" "Why is it so dry in 5.08?" is answered from two lookups, the premise first."""

import asyncio
from datetime import datetime

import pytest

from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import reasons, why_so
from tests.test_a_reason_is_looked_up_and_not_thought_of import ONE, OTHER, Tools

pytestmark = pytest.mark.unit

NOW = datetime(2026, 5, 13, 15, 20)  # a Wednesday


@pytest.mark.parametrize(
    "question, quantity, place",
    [
        ("Why is it so dry in 5.08?", "humidity", "5.08"),
        ("Why does it feel stuffy in room 2.13?", "CO2", "room 2.13"),
        ("Why is the main kitchen so hot?", "temperature", "main kitchen"),
        ("Why is it always so cold on the second floor?", "temperature", "second floor"),
        ("Why is the reading room so noisy?", "noise", "reading room"),
        ("Why is our electricity use so high?", "electricity", "the building"),
        ("Why did the CO2 go up in room 5.01 yesterday?", "CO2", "room 5.01"),
        ("Why has the temperature dropped in the east wing?", "temperature", "east wing"),
        ("What is making the lobby so warm?", "temperature", "lobby"),
        ("Why is the building so warm today?", "temperature", "the building"),
        ("How come suite 101 is so dark?", "illuminance", "suite 101"),
    ],
)
def test_the_words_give_the_quantity_and_the_place(question, quantity, place):
    assert why_so.said_of(question)[0] == quantity
    said = why_so.place_of(question).lower()
    assert said.replace("the ", "", 1) == place.replace("the ", "", 1)


@pytest.mark.parametrize(
    "question",
    [
        "Why is the lift out of use?",
        "Why was our electricity use higher on Wednesday than on Monday?",
        "Why is room 4.02 warmer than room 4.62?",
        "Is it dry in 5.08?",
        "Why is it so cold?",
        "Why do you need my room number?",
    ],
)
def test_other_questions_have_no_such_lookups(question):
    assert why_so.lookups(question, NOW) == []


@pytest.mark.parametrize(
    "question, when",
    [
        ("Why is it so dry in 5.08?", {}),
        ("Why is 5.08 so dry today?", {"start": "2026-05-13 00:00", "end": "2026-05-13 15:20"}),
        (
            "Why was it so warm in 5.08 yesterday afternoon?",
            {"start": "2026-05-12 12:00", "end": "2026-05-12 18:00"},
        ),
        (
            "Why was 5.08 so warm this morning?",
            {"start": "2026-05-13 06:00", "end": "2026-05-13 12:00"},
        ),
    ],
)
def test_the_period_is_the_one_that_is_named(question, when):
    first, second = why_so.lookups(question, NOW)
    assert first[0] == "compare_with_usual" and second[0] == "what_else_changed"
    assert {k: v for k, v in first[1].items() if k in ("start", "end")} == when


def test_what_is_always_so_is_read_over_many_days():
    got = why_so.lookups("Why is room 3.17 so cold in the mornings?", NOW)
    assert [name for name, _ in got] == ["what_is_usual", "what_is_usual"]
    assert got[0][1]["from_time"] == "06:00" and "from_time" not in got[1][1]


def test_the_loop_is_given_them():
    names = [name for name, _ in fa.lookups_known("Why is it so dry in 5.08?", [])]
    assert names == ["compare_with_usual", "what_else_changed"]


def look(quantity, **figures):
    span = (ONE["start"], ONE["end"], OTHER["start"], OTHER["end"])
    return asyncio.run(reasons.look(Tools(**figures), "Room 3.08", quantity, *span))


def test_a_cold_day_does_not_make_a_room_warmer():
    # One reader serves the room and the outside here, so the reading is a quantity of its own.
    got = look("co2", co2=(900.0, 600.0), temperature=(8.0, 14.0), people=(9.0, 3.0))
    assert got["the_reading"]["it_is"] == "higher"
    assert [r["what"] for r in got["differs"]] == ["people"]
    assert [r["what"] for r in got["cannot_be_the_reason"]] == ["outside temperature"]
    assert "do not give it as a reason" in got["note"]


def test_fewer_people_are_no_reason_for_more_co2():
    got = look("co2", co2=(900.0, 600.0), people=(3.0, 9.0))
    assert "differs" not in got and got["cannot_be_the_reason"][0]["what"] == "people"
    assert "do not give the reason" in got["note"]


def test_a_reading_that_is_as_usual_has_nothing_to_explain():
    got = look("co2", co2=(601.0, 600.0), people=(9.0, 3.0))
    assert "no change here" in got["the_reading"]["it_is"]
    assert "differs" not in got and "name no reason" in got["note"]


def test_the_sign_is_only_used_where_it_is_known():
    assert reasons._bears_on("electricity", "outside temperature", 1, -5.0)
    assert not reasons._bears_on("temperature", "outside temperature", 1, -5.0)
    assert reasons._bears_on("lift journeys", "people", 1, -5.0)


@pytest.fixture()
def on(monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FIRST_ENABLED", True)


@pytest.mark.parametrize(
    "question, asked",
    [
        ("Why is it so dry in 5.08?", True),
        ("Why is room 4.02 warmer than room 4.62?", True),
        ("Why does the air handler on floor 7 keep tripping?", False),
    ],
)
def test_the_loop_is_asked_before_the_diagnosis_lane(on, question, asked):
    assert fa.wanted("diagnosis", "diagnosis", question, {})[0] is asked
