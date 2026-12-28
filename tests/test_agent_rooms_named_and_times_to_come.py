# -*- coding: utf-8 -*-
"""What ten conversations on a second synthetic building showed (S3 of the plan of 24 December)."""

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import (
    closures,
    complete,
    loop,
    question_notes,
    second_attempt,
    suitable,
)
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import watch
from orchestrator.services.agent.first_attempt import lookups_known

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "asked, near",
    [
        ("205", ["RM204", "RM206"]),
        ("Room 105", ["RM104A"]),
        ("RM205", ["RM204", "RM206"]),
        ("7.05", []),  # that way of numbering is not this building's
        ("the atrium", []),
    ],
)
def test_a_room_that_is_not_there_comes_with_its_neighbours_however_they_are_written(asked, near):
    assert tb._numbered_near(asked, ["RM204", "RM206", "RM104A", "Plant room"]) == near


def test_a_room_that_does_not_exist_is_not_sent_back_to_be_read():
    steps = [
        {
            "tool": "find_places",
            "status": "not_found",
            "result": {"rooms_with_the_nearest_numbers": ["RM104"]},
        }
    ]
    answer = "There is no room 105, so its temperature is not recorded."
    assert second_attempt.measured_and_not_read(answer, steps, {"temperature": 286}) == ""
    assert second_attempt.measured_and_not_read(answer, [], {"temperature": 286})


@pytest.mark.parametrize(
    "question, start, end, moved",
    [
        (
            "I'm coming on Tuesday with a group, is there a room?",
            "2026-12-22T10:00",
            "2026-12-22T12:00",
            ("2026-12-29 10:00", "2026-12-29 12:00"),
        ),
        ("Is a room free on Tuesday?", "2026-12-29 10:00", "", ("2026-12-29 10:00", "")),
        ("Which rooms were free last Tuesday?", "2026-12-22 10:00", "", ("2026-12-22 10:00", "")),
        ("A room on Tuesday?", "2026-12-22", "2026-12-22", ("2026-12-29", "2026-12-29")),
        # The day that was named, whatever day the date is of.
        ("Is a room free on Friday?", "2026-12-22 10:00", "", ("2027-01-01 10:00", "")),
        ("A room for 20 on Tuesday?", "2026-12-31 09:00", "", ("2026-12-29 09:00", "")),
        ("Is a room free on Tuesday or Friday?", "2026-12-31 09:00", "", ("2026-12-31 09:00", "")),
        ("A room on Tuesday 5 January?", "2027-01-05 09:00", "", ("2027-01-05 09:00", "")),
        ("Free from Tuesday until 2 January?", "2026-12-31 09:00", "", ("2026-12-31 09:00", "")),
        ("Is a room free on Tuesday?", "", "", ("", "")),
    ],
)
def test_a_room_for_tuesday_is_for_the_tuesday_to_come(question, start, end, moved):
    box = SimpleNamespace(
        in_full="",
        question=question,
        _now=lambda: datetime(2026, 12, 27, 9, 30),
        _to_local=lambda at: at.strftime("%Y-%m-%d %H:%M:%S"),
    )
    assert tb.Toolbox._the_day_to_come(box, start, end)[:2] == moved


def test_the_one_door_that_is_open_is_named():
    said = {"unless": "214", "text": "It is RM214."}
    steps = [{"tool": "read_now", "status": "ok", "result": {"_goes_with": said}}]
    assert complete.still_to_be_said("Yes, one door is open.", steps) == "It is RM214."
    assert complete.still_to_be_said("Yes, the door of RM214 is open.", steps) == ""


@pytest.mark.parametrize(
    "question, order",
    [
        ("Tell me when room 203 goes above 26 degrees", True),
        ("I want to know when CO2 exceeds 1000 ppm in 2.14", True),
        ("Text me if the server room gets above 27", True),
        ("Tell me if room 2.14 is above 25 degrees", False),
        ("Tell me when the lift was last serviced", False),
        ("Tell me when the humidity goes up during the day", False),
    ],
)
def test_an_order_to_be_told_sets_an_alert_and_a_question_does_not(question, order):
    assert bool(watch._SETS_ONE_RE.search(question)) is order


@pytest.mark.parametrize(
    "question, contact",
    [
        ("Which rooms have nobody in them but the window open?", "window contact"),
        ("Any open windows in empty rooms?", "window contact"),
        ("Are doors open in unoccupied rooms?", "door contact"),
        ("Which windows are open?", ""),
        ("Which rooms are empty?", ""),
    ],
)
def test_an_open_window_and_nobody_there_are_two_readings_of_each_room(question, contact):
    assert question_notes.open_and_empty(question) == contact
    if contact:
        (tool, given) = lookups_known(question, [])[0]
        assert tool == "find_rooms" and given["readings"][1]["quantity"] == contact


@pytest.mark.parametrize(
    "question, read",
    [
        ("any problems with the air on the top floor", {"place": "top floor", "quantity": "co2"}),
        (
            "Is there anything wrong with the temperature in Room 2.14?",
            {"place": "Room 2.14", "quantity": "temperature"},
        ),
        ("Any issues with the noise?", {"place": "the building", "quantity": "noise"}),
    ],
)
def test_trouble_with_what_is_measured_begins_with_the_readings(question, read):
    assert lookups_known(question, [])[0] == ("read_now", read)


def test_meeting_a_limit_is_not_meeting_somebody():
    assert not closures._GOES_THERE_RE.search("Are we meeting our legal limits for air quality?")
    assert closures._GOES_THERE_RE.search("We're meeting in the atrium, is it open?")


@pytest.mark.parametrize(
    "given, asked_for",
    [
        ({"place": "the top floor"}, {"place": "floor 3"}),
        ({"place": "Top Floor", "quantity": "co2"}, {"place": "floor 3", "quantity": "co2"}),
        ({"text": "rooms on the highest level"}, {"text": "rooms on floor 3"}),
        ({"place": "floor 2", "n": 4}, {"place": "floor 2", "n": 4}),
    ],
)
def test_the_top_floor_is_the_highest_one_there_is(given, asked_for):
    async def held():
        return SimpleNamespace(floors=lambda: [SimpleNamespace(floor=n) for n in (0, 3, 1, None)])

    box = SimpleNamespace(_map=held)
    assert asyncio.run(tb.Toolbox._with_the_top_floor_numbered(box, given)) == asked_for


@pytest.mark.parametrize(
    "answer, added",
    [
        ("RM210 is free all day and can accommodate 20 people.", True),
        ("RM210 is free, but how many people it holds is not recorded.", False),
        ("RM210 is free. I cannot confirm that it seats 20.", False),
    ],
)
def test_a_room_whose_size_is_not_known_is_not_offered_as_big_enough(answer, added):
    room = cat.Place(iri="b:RM210", kind="room", label="RM210", floor=2)
    free = suitable.Need("free from 10:00", "free", met={"b:RM210": True})
    holds = suitable.Need("room for 20 or more", "holds")
    needs = [free, holds]
    result = suitable.result_of(
        suitable.combine([room], needs), needs, 1, 0, "", (tb.OK, tb.NOTHING_MATCHED)
    )
    steps = [{"tool": "find_rooms", "status": "ok", "result": result}]
    assert bool(complete.still_to_be_said(answer, steps)) is added


def test_no_room_of_that_size_on_record_is_an_answer_and_names_the_free_ones():
    rooms = [cat.Place(iri=f"b:RM{n}", kind="room", label=f"RM{n}", floor=2) for n in range(1, 8)]
    free = suitable.Need("free from 10:00 to 12:00", "free", met={r.iri: True for r in rooms})
    needs = [free, suitable.Need("room for 20 or more", "holds")]
    result = suitable.result_of(
        suitable.combine(rooms, needs), needs, 7, 0, "", (tb.OK, tb.NOTHING_MATCHED)
    )
    steps = [{"tool": "find_rooms", "status": tb.OK, "result": result}]
    said = "The records do not contain any information about a room that can hold 20 people."
    assert loop.established(steps, said)["found"]
    more = complete.still_to_be_said(said, steps)
    assert more == (
        "7 rooms are otherwise suitable (free from 10:00 to 12:00), among them RM1, RM2, RM3, "
        "RM4, RM5."
    )
    assert complete.still_to_be_said("RM3 is free, but its capacity is not recorded.", steps) == ""


@pytest.mark.parametrize(
    "message, stops",
    [
        ("Delete it please", True),
        ("ok, cancel that one", True),
        ("stop the alert now", True),
        ("Delete it and set one for 28", False),
        ("Stop the lift", False),
    ],
)
def test_the_only_alert_is_deleted_by_a_short_word_for_it(message, stops):
    assert bool(watch._STOP_IT_RE.match(message)) is stops


@pytest.mark.parametrize(
    "said, put_right",
    [
        ("43 rooms are free on 2026\u201112\u201122.", "43 rooms are free on 2026-12-29."),
        ("Free on Tuesday 22 December 2026.", "Free on Tuesday 29 December 2026."),
        ("Free on December 22nd, 2026 all day.", "Free on December 29, 2026 all day."),
        ("Free on 22 Dec, all day.", "Free on 29 December, all day."),
        ("Free on 23 December.", "Free on 23 December."),
    ],
)
def test_the_day_that_was_read_is_the_day_that_is_told(said, put_right):
    steps = [{"tool": "find_rooms", "result": {"_day_moved": ["2026-12-22", "2026-12-29"]}}]
    assert second_attempt.with_the_day_that_was_read(said, steps) == put_right
    assert second_attempt.with_the_day_that_was_read(said, [{"tool": "x", "result": {}}]) == said


def test_a_tool_at_the_start_of_a_sentence_is_named_once():
    said = second_attempt.in_plain_words("The find_rooms lookup found 43 free rooms.", [])
    assert said == "The building's records found 43 free rooms."
