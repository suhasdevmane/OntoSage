# -*- coding: utf-8 -*-
"""What a second dozen of conversations asked and did not get (31 December 2026): the quietest
working day, who came on a day, the share of the solar panels, an hour told after a question,
something added to a summary, a register for one subject, and an answer that began with a holiday
nobody had asked about."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from orchestrator.services.agent import arrivals_air_alerts, closures
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import in_full, one_use, open_days, opening

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 30, 23, 50)


def _said(*asked: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for a in asked:
        out += [{"role": "user", "content": a}, {"role": "assistant", "content": "An answer."}]
    return out


# ------------------------------------------------------------- days the building was open
ROWS = [
    {"when": "Fri 2026-12-18", "average": 3.0},
    {"when": "Sat 2026-12-19", "average": 0.5},
    {"when": "Mon 2026-12-21", "average": 2.5},
    {"when": "Tue 2026-12-22", "average": 3.6},
    {"when": "Wed 2026-12-23", "average": 0.0},
]
WEEK = [[(420, 1320)]] * 5 + [[], []]


@pytest.fixture()
def closed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def between(_tools: Any, _start: str, _end: str) -> List[Dict[str, Any]]:
        return [{"from": "2026-12-23 00:00", "to": "2027-01-04 07:00", "_whole": True}]

    async def hours(_tools: Any) -> SimpleNamespace:
        return SimpleNamespace(week=WEEK, text="")

    monkeypatch.setattr(closures, "between", between)
    monkeypatch.setattr(opening, "of_the_building", hours)


def test_the_quietest_working_day_is_one_the_building_was_open(closed: None) -> None:
    asked = "What was the quietest working day in December?"
    kept, left = asyncio.run(open_days.only(None, asked, ROWS))
    assert [r["when"][:3] for r in kept] == ["Fri", "Mon", "Tue"]
    assert left["closed_on"] == ["2026-12-19", "2026-12-23"]


def test_a_saturday_it_opens_is_a_quiet_day_and_no_working_day(
    closed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hours(_tools: Any) -> SimpleNamespace:
        return SimpleNamespace(week=[[(420, 1320)]] * 6 + [[]], text="")

    monkeypatch.setattr(opening, "of_the_building", hours)
    kept, left = asyncio.run(open_days.only(None, "What was our quietest day?", ROWS))
    assert len(kept) == 4 and left["closed_on"] == ["2026-12-23"] and "weekends" not in left
    kept, left = asyncio.run(open_days.only(None, "What was our quietest working day?", ROWS))
    assert len(kept) == 3 and left["weekends"] == ["2026-12-19"]


@pytest.mark.parametrize(
    "question",
    ["What was our busiest day in December?", "What was the quietest working day in December?"],
)
def test_the_busiest_and_the_quietest_day_are_both_of_the_people_in(question: str) -> None:
    ((tool, given),) = open_days.lookups(question, "", NOW)
    assert (tool, given["quantity"], given["every"]) == ("read_over_time", "people", "day")
    assert given["start"][:10] == "2026-12-01" and given["place"] == "the building"


@pytest.mark.parametrize(
    "question",
    [
        "What was the quietest day for noise in December?",
        "Which was the busiest day for bookings in December?",
        "What is usually the busiest day of the week?",
        "What was our busiest day?",
        "What was the temperature in December?",
    ],
)
def test_a_day_of_something_else_or_of_no_period_is_left_to_the_model(question: str) -> None:
    assert open_days.lookups(question, "", NOW) == []


def test_a_question_on_no_kind_of_day_is_left_as_it_was(closed: None) -> None:
    asked = "Show me the temperature of December"
    assert asyncio.run(open_days.only(None, asked, ROWS)) == (ROWS, {})


# ---------------------------------------------------------------------------- who came
@pytest.mark.parametrize(
    "question, day",
    [
        ("How many people came on Tuesday 2026-12-22?", "2026-12-22"),
        ("How many people came on Tuesday 22 December 2026?", "2026-12-22"),
        ("How many visitors arrived yesterday?", "2026-12-29"),
    ],
)
def test_who_came_on_a_day_is_read_from_the_arrivals(question: str, day: str) -> None:
    ((tool, given),) = arrivals_air_alerts.lookups(question, NOW)
    assert tool == "query_events" and given["kind"] == "arrivals"
    assert given["start"][:10] == given["end"][:10] == day


@pytest.mark.parametrize(
    "question",
    [
        "How many people came to Room 2.15 on 2026-12-22?",
        "How many people are in the building today?",
        "How many people came between 2026-12-01 and 2026-12-22?",
    ],
)
def test_one_room_those_inside_and_a_longer_period_are_other_questions(question: str) -> None:
    assert arrivals_air_alerts.lookups(question, NOW) == []


def test_how_many_were_in_is_not_how_many_came() -> None:
    given, got = {"quantity": "occupancy"}, {"status": "ok", "quantity": "occupancy"}
    asked = "How many people came on the busiest day in December?"
    assert "arrivals" in arrivals_air_alerts.beside_presence(asked, given, got)["not_who_came"]
    assert not arrivals_air_alerts.beside_presence("How many people were in?", given, got)
    assert not arrivals_air_alerts.beside_presence(asked, {"quantity": "co2"}, {})


# ------------------------------------------------------------------- follow-ups that add
def test_an_hour_told_after_a_question_belongs_to_it() -> None:
    before = _said("I'm locked out of my office, who can help?")
    got = in_full.joined("It's half past nine at night.", before)
    assert got == "I'm locked out of my office, who can help? It's half past nine at night."


@pytest.mark.parametrize(
    "said", ["It's too cold in here.", "It's the lift.", "It's broken again.", "Is it Monday?"]
)
def test_other_statements_are_not_joined(said: str) -> None:
    assert in_full.joined(said, _said("Who can help me?")) == ""


def test_what_is_added_to_a_summary_is_said_with_it() -> None:
    before = _said("Summarise last week's energy for my manager.", "Make it shorter.")
    got = in_full.joined("Add how it compares with a normal week.", before)
    assert got.startswith("Summarise last week's energy for my manager, and say how it compares")


def test_something_to_add_that_is_no_text_is_not_joined() -> None:
    before = _said("Which rooms are free?")
    assert in_full.joined("Add the one on the third floor.", before) == ""
    assert in_full.joined("Add a reminder for Monday.", _said("Write a summary of today.")) == ""


ROOMS = (
    "These rooms hold ten people:\n\n- **Room 7.13** \u2014 Seminar Room (18 seats)\n"
    "- Room 7.14 \u2014 Seminar Room (18 seats)\n- Room 5.01: 16 seats\n\nAll can be booked."
)


@pytest.mark.parametrize(
    "question, full",
    [
        ("Does the first one have a screen?", "Does Room 7.13 have a screen?"),
        ("And the last of those?", "And Room 5.01?"),
        ("Is the second one free on Monday?", "Is Room 7.14 free on Monday?"),
        ("Is the fourth one free?", ""),
        ("Is it nearer than the first one?", ""),
        ("Is the first floor warm?", ""),
    ],
)
def test_the_first_one_is_the_first_of_the_list(question: str, full: str) -> None:
    before = [{"role": "user", "content": "?"}, {"role": "assistant", "content": ROOMS}]
    assert in_full.of_the_list(question, before) == full


def test_without_a_list_the_first_one_is_left_to_be_read() -> None:
    before = [{"role": "user", "content": "?"}, {"role": "assistant", "content": "Two are free."}]
    assert in_full.of_the_list("Does the first one have a screen?", before) == ""


# ------------------------------------------------------------------------------- a share
def test_the_share_of_the_solar_panels_is_read_from_their_meters() -> None:
    ((tool, given),) = one_use.lookups("How much of our electricity is from the solar panels?", NOW)
    assert tool == "read_period" and given["quantity"] == "solar generation"
    assert (given["start"], given["end"]) == ("2026-12-16", "2026-12-29")


@pytest.mark.parametrize(
    "question",
    [
        "How much electricity do the solar panels make?",
        "How much of our water goes to the toilets?",
        "What share of the rooms has solar shading?",
    ],
)
def test_no_share_of_the_electricity_is_asked(question: str) -> None:
    assert one_use.lookups(question, NOW) == []


def _whole(total: float, **more: Any) -> SimpleNamespace:
    async def read_period(**_given: Any) -> Dict[str, Any]:
        return {"status": "ok", "total": total, "total_unit": "kWh", **more}

    asked = "How much of our electricity is from the solar panels?"
    return SimpleNamespace(question=asked, in_full="", read_period=read_period)


def test_the_share_is_worked_out_and_not_left_to_the_model() -> None:
    given = {"start": "2026-12-16", "end": "2026-12-29"}
    sums = [(60.0, "kWh", 1.0), (40.0, "kWh", 1.0)]
    got = asyncio.run(one_use._share(_whole(20000.0), given, sums))
    assert got["as_a_share_of_it"] == "0.5%"
    apart = asyncio.run(one_use._share(_whole(20000.0, total_covers="60% of it"), given, sums))
    assert "as_a_share_of_it" not in apart and apart["share_not_given"]


# ------------------------------------------------------------------ a register for a subject
def test_a_register_for_one_subject_is_looked_through_for_it() -> None:
    known = fa.lookups_known("What is on the risk register for fire?", [])
    assert known[0] == ("query_records", {"register": "risk", "text": "fire"})


@pytest.mark.parametrize(
    "question", ["What is on the risk register for this building?", "What is on the risk register?"]
)
def test_the_whole_register_is_read_as_before(question: str) -> None:
    assert not any(given.get("text") for _tool, given in fa.lookups_known(question, []))


# ------------------------------------------------------------- a holiday nobody asked about
BIKES = (
    "The building is currently closed from 2026\u201112\u201123 00:00 to 2027\u201101\u201104 07:00, "
    "so you cannot use any internal facilities until the closure ends.\n\nUnder normal "
    "circumstances, there are two covered racks outside, at the rear and on the west side."
)


def test_the_week_before_the_closure_is_a_time_and_asks_of_no_door() -> None:
    asked = "Which floor used more than in the week before the closure?"
    assert not closures.said_last(asked, BIKES).startswith("The building is")


def test_the_closure_is_said_last_when_nobody_asked_whether_it_is_open() -> None:
    got = closures.said_last("Where do I park my bike?", BIKES)
    assert got.startswith("Under normal circumstances")
    assert got.endswith("\n\nThe building is closed until 4 January 2027, 07:00.")
    assert "cannot use" not in got


@pytest.mark.parametrize(
    "question",
    ["Is the building open?", "Which rooms are free now?", "Can I come in and park my bike?"],
)
def test_the_closure_stays_first_where_it_is_the_answer(question: str) -> None:
    assert closures.said_last(question, BIKES) == BIKES


@pytest.mark.parametrize(
    "answer",
    [
        "The building is closed until 2027-01-04 07:00.",
        "The building is closed until 2027-01-04 07:00. Therefore no room of any size can be "
        "used by anybody at all before that day.",
        "Two racks are outside. The building is closed until 2027-01-04 07:00.",
    ],
)
def test_an_answer_that_is_the_closure_or_leans_on_it_is_left(answer: str) -> None:
    assert closures.said_last("Where do I park my bike?", answer) == answer
