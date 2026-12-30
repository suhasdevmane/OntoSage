# -*- coding: utf-8 -*-
"""The hours a building records in words, and what is said of a time outside them.

"Which rooms are free this afternoon?", asked on a Sunday, was answered with thirteen rooms of a
building whose record gives no hours for a Sunday.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import closures, opening
from orchestrator.services.agent import toolbox as tb
from tests.test_agent_closures import NS, TTL, box, call

pytestmark = pytest.mark.unit

WEEKDAYS = "Open 06:30-20:00 Monday to Friday, 09:00-13:00 Saturday."
#: Without the summer shutdown, which overrides any hours.
OPEN_TTL = TTL.replace("b:c1 a o:ClosurePeriod", "b:c1 a o:Notice")
STATED = OPEN_TTL + f'b:Tower o:openingHours "{WEEKDAYS}" .\n'
TOPIC = OPEN_TTL + (
    'b:T a o:KnowledgeTopic ; rdfs:label "Opening hours"@en ; '
    'o:answerText "Open 07:00-19:00 weekdays, closed weekends and public holidays." .\n'
)
SUNDAY = datetime(2026, 8, 16, 9, 0)  # UTC; 10:00 in the building


class Log:
    def build_overlap_window(self, *_a, **_k):
        return "SQL"

    async def execute_query(self, _sql):
        return SimpleNamespace(success=True, data=[])


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


@pytest.mark.parametrize(
    "text, monday, saturday, sunday",
    [
        (WEEKDAYS, "06:30 to 20:00", "09:00 to 13:00", ""),
        (
            "Open 07:00-19:00 weekdays, closed weekends and public holidays.",
            "07:00 to 19:00",
            "",
            "",
        ),
        ("Mon-Fri 07:00-22:00; Sat-Sun 08:00-18:00", "07:00 to 22:00", *["08:00 to 18:00"] * 2),
        ("Monday\u2013Friday 08:00\u201316:30", "08:00 to 16:30", "", ""),
        ("7am-6pm Mon-Fri, 8 a.m. to noon Saturday", "07:00 to 18:00", "08:00 to 12:00", ""),
        ("Open daily 8:00 am to 10:00 pm", *["08:00 to 22:00"] * 3),
        ("The building is open 24/7.", *["all day"] * 3),
        ("Mon-Sat 06:00 to midnight", "06:00 to midnight", "06:00 to midnight", ""),
    ],
)
def test_hours_are_read_from_the_words_managers_use(text, monday, saturday, sunday):
    week = opening.read(text)
    said = [" and ".join(opening.span_in_words(s) for s in week[d]) for d in (0, 5, 6)]
    assert said == [monday, saturday, sunday]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Ask the helpdesk",
        "24 hours with a card, 08:00-18:00 without",
        "Mon-Fri 22:00-06:00",  # past midnight
        "Sat 10-4",  # which half of the day is not said
        "Floor 2 Mon-Fri 08:00-18:00",
        "Closed weekends",
    ],
)
def test_words_that_are_not_surely_understood_give_no_hours(text):
    assert opening.read(text) is None


@pytest.mark.parametrize(
    "start, end, said",
    [
        ("2026-08-16T12:00", "2026-08-16T18:00", "have none for Sunday 2026-08-16; it next opens on"
         " Monday 2026-08-17 at 06:30"),
        ("2026-08-15T12:00", "2026-08-15T18:00", "for a part of this only: 12:00 to 13:00"),
        ("2026-08-14T21:00", "2026-08-14T22:00", "outside the building's recorded opening hours for"
         " Friday, 06:30 to 20:00; it next opens on Saturday 2026-08-15 at 09:00"),
        ("2026-08-14T12:00", "2026-08-14T18:00", ""),
        ("2026-08-14T00:00", "2026-08-15T00:00", ""),  # a whole day it is open on
        ("2026-08-10T00:00", "2026-08-17T00:00", ""),  # a week
    ],
)  # fmt: skip
def test_what_the_hours_leave_out_of_a_period(start, end, said):
    hours = opening.Hours(WEEKDAYS, opening.read(WEEKDAYS))
    got = opening.shut_in(hours, *(datetime.fromisoformat(t) for t in (start, end)))
    assert (said in got) if said else got == ""


@pytest.mark.parametrize("ttl", [STATED, TOPIC])
def test_rooms_free_on_a_day_the_building_is_shut_come_with_its_hours(ttl):
    shut = box(ttl=ttl, now=SUNDAY, events=Log())
    asked = {"free_from": "2026-08-16T14:00", "free_to": "2026-08-16T16:00"}
    got = call(shut, "find_rooms", **asked)
    assert "none for Sunday" in got["opening_hours_then"] and got["matched"] == 1
    day = {"start": "2026-08-17T14:00", "end": "2026-08-17T16:00"}
    assert "opening_hours_then" not in call(shut, "query_events", kind="booking", **day)


def test_a_closure_goes_before_the_hours_it_overrides():
    during = TTL + f'b:Tower o:openingHours "{WEEKDAYS}" .\n'
    at = box(ttl=during, now=SUNDAY, events=Log())
    asked = {"free_from": "2026-08-16T14:00", "free_to": "2026-08-16T16:00"}
    got = call(at, "find_rooms", **asked)
    assert got["closed_in_this_period"] and "opening_hours_then" not in got
    assert "Recorded opening hours" not in asyncio.run(closures.said(at))


def test_the_usual_hours_are_still_told_to_who_asks_for_them_in_a_closure():
    """ "When does the building open on Monday?", in the Christmas closure: "not recorded"."""
    during = TTL + f'b:Tower o:openingHours "{WEEKDAYS}" .\n'
    at = box(ttl=during, now=datetime(2026, 8, 12, 9, 0))  # the shutdown lasts until the 17th

    def told(question):
        return asyncio.run(closures.said(at, question=question))

    on = told("When does the building open on Wednesday 2026-08-19?")
    assert "Wednesday 2026-08-19: open 06:30 to 20:00." in on and "outside that closure" in on
    assert "(today)" not in told("When are you open?") and WEEKDAYS in told("When are you open?")
    # The day it ends on is told with the closure, from the hour at which it ends.
    monday = told("When does the building open on Monday?")
    assert "Monday 2026-08-17 is then open 07:00 to 20:00" in monday
    assert "Monday 2026-08-17: open" not in monday
    assert "Recorded opening hours" not in told("Which rooms are free this afternoon?")


@pytest.mark.parametrize("text", ["opening hours", "Opening times", "hours", "building open"])
def test_the_hours_kept_on_the_building_are_found_as_a_topic(text):
    got = call(box(ttl=STATED), "find_facility_or_topic", text=text)
    assert (got["status"], got["facts"][0]["answer"]) == (tb.OK, WEEKDAYS)


def test_a_fact_of_the_building_is_found_by_its_own_words_only():
    ttl = OPEN_TTL + 'b:Tower o:yearBuilt "1974" ; o:openingHours "Mon-Fri 08:00-18:00" .\n'
    got = call(box(ttl=ttl), "find_facility_or_topic", text="year the building was built")
    assert got["status"] == tb.NOTHING_MATCHED or got["facts"][0]["answer"] == "1974"
    got = call(box(ttl=ttl), "find_facility_or_topic", text="year built")
    assert [f["answer"] for f in got["facts"]] == ["1974"]
    assert call(box(ttl=ttl), "find_facility_or_topic", text="sauna")["status"] != tb.OK
    assert call(box(ttl=ttl), "find_facility_or_topic", text="open space")["status"] != tb.OK


def test_the_model_is_told_whether_the_hours_have_it_open_now():
    note = asyncio.run(closures.said(box(ttl=STATED, now=SUNDAY)))
    assert "Monday to Friday 06:30 to 20:00; Saturday 09:00 to 13:00; Sunday closed" in note
    assert "Sunday 2026-08-16 (today): not open at all; it next opens on Monday" in note
    friday = asyncio.run(closures.said(box(ttl=STATED, now=datetime(2026, 8, 14, 9, 0))))
    assert "Friday 2026-08-14 (today): open 06:30 to 20:00; at 10:00 it is open." in friday


@pytest.mark.parametrize(
    "question, said",
    [
        (
            "Is it open on Tuesday evening at 9pm?",
            ["Tuesday 2026-08-18: open 06:30 to 20:00; at 21:00 it is CLOSED; it next opens on "
             "Wednesday 2026-08-19 at 06:30."],
        ),
        ("Which rooms are free tomorrow afternoon?", ["Monday 2026-08-17: open 06:30 to 20:00."]),
        ("Can I come in at 14:00?", ["Sunday 2026-08-16 (today): not open at all; it next opens on "
                                     "Monday 2026-08-17 at 06:30."]),
        ("Is it open on 2026-08-22 at 12:30?",
         ["Saturday 2026-08-22: open 09:00 to 13:00; at 12:30 it is open."]),
    ],
)  # fmt: skip
def test_the_hours_are_those_of_the_time_asked_about(question, said):
    """ "What about Tuesday evening at 9pm?" was told that it is closed on Sunday."""
    hours = opening.Hours(WEEKDAYS, opening.read(WEEKDAYS))
    assert opening.at_the_time_asked(hours, question, datetime(2026, 8, 16, 10, 0)) == said


def test_somebody_sent_to_a_place_on_such_a_day_is_told_once():
    steps = [{"tool": "find_places", "status": tb.OK, "arguments": {}, "result": {}}]
    asked, answer = "Where can I sit and work?", "The study area on floor 2."
    at = box(ttl=STATED, now=SUNDAY)
    said = asyncio.run(closures.last_word(at, asked, answer, steps))
    assert said == (
        "The building's recorded opening hours have none for Sunday; it next opens on Monday "
        "2026-08-17 at 06:30."
    )
    told = f"{answer} The opening hours are Monday to Saturday."
    assert asyncio.run(closures.last_word(at, asked, told, steps)) == ""
    saturday = "Can I come in and work there on Saturday at noon?"
    assert asyncio.run(closures.last_word(at, saturday, answer, steps)) == ""
    later = [{**steps[0], "arguments": {"free_from": "2026-08-18T09:00"}}]
    assert asyncio.run(closures.last_word(at, asked, answer, later)) == ""
    evening = box(ttl=STATED, now=datetime(2026, 8, 14, 21, 0))
    assert asyncio.run(closures.last_word(evening, asked, answer, steps)) == ""


def test_two_records_that_differ_settle_nothing():
    both = STATED + 'b:Tower o:openingHours "Mon-Sun 08:00-18:00" .\n'
    assert asyncio.run(opening.of_the_building(box(ttl=both))).week is None
    assert NS and asyncio.run(opening.of_the_building(object())).week is None
