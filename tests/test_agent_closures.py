# -*- coding: utf-8 -*-
"""What holds now, what is over and what is still to come, and the closures that override hours.

BUG-1958: on a day the building's own register calls closed, "is the building open today?" was
answered with the hours of a normal Friday, a study room was offered for the afternoon, and
closures that ended a month before were listed as the ones in force. Every row held its two
dates. Nobody had compared them with the day.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from orchestrator.services import record_registry as rr
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import closures
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt
from orchestrator.services.agent import toolbox as tb
from tests.building_files import runner
from tests.test_agent_toolbox import Policy, Reader

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
NOW = datetime(2026, 8, 12, 9, 0)  # UTC; 10:00 in the building
TTL = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix o: <http://ontosage.org/capabilities#> . @prefix h: <http://ontosage.org/hbco#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
b:Tower a brick:Building ; rdfs:label "The Tower" .
b:L7 a brick:Floor ; rdfs:label "Level 7" ; brick:isPartOf b:Tower .
b:Room7.31 a brick:Conference_Room ; rdfs:label "Room 7.31" ; brick:isPartOf b:L7 ; h:roomCapacity 8 .
b:c1 a o:ClosurePeriod ; rdfs:label "Summer shutdown" ; o:appliesTo b:Tower ;
  o:closureReason "summer shutdown; staff cards only" ;
  o:startedAt "2026-08-11T17:00:00"^^xsd:dateTime ; o:endedAt "2026-08-17T07:00:00"^^xsd:dateTime .
b:c2 a o:ClosurePeriod ; rdfs:label "Level 7 deep clean" ; o:appliesTo b:L7 ;
  o:closureReason "deep clean" ;
  o:startedAt "2026-07-01T08:00:00"^^xsd:dateTime ; o:endedAt "2026-07-01T17:00:00"^^xsd:dateTime .
b:c3 a o:ClosurePeriod ; rdfs:label "Level 7 rewiring" ; o:appliesTo b:L7 ;
  o:closureReason "rewiring" ;
  o:startedAt "2026-08-30T08:00:00"^^xsd:dateTime ; o:endedAt "2026-08-30T17:00:00"^^xsd:dateTime .
b:p1 a o:Permit ; rdfs:label "Hot works" ; o:recordId "P1" ; o:effectiveFrom "2026-08-01" ; o:effectiveTo "2026-08-12" .
b:p2 a o:Permit ; rdfs:label "Roof access" ; o:recordId "P2" ; o:effectiveFrom "2026-07-01" ; o:effectiveTo "2026-08-11" .
b:p3 a o:Permit ; rdfs:label "Confined space" ; o:recordId "P3" ; o:effectiveFrom "2026-09-01" .
"""


@pytest.fixture(autouse=True)
def fresh_copies():
    cat.invalidate()
    reg.invalidate()
    yield
    cat.invalidate()
    reg.invalidate()


def box(question="", ttl=TTL, now=NOW, **kw):
    from rdflib import Graph

    graph = Graph()
    graph.parse(data=ttl, format="turtle")

    async def classes():
        return [
            rr.RecordClass(n, label, 3, rr._terms_for(n, label, ""))
            for n, label in (("ClosurePeriod", "Closure period"), ("Permit", "Permit"))
        ]

    return tb.Toolbox(
        sparql=runner(graph),
        reader=Reader(),
        record_classes=classes,
        namespace=NS,
        building_id="bx",
        tz="Europe/London",
        now=lambda: now,
        question=question,
        **kw,
    )


def call(toolbox, tool, **arguments):
    return asyncio.run(toolbox.call(tool, arguments))


def test_a_register_of_periods_says_which_hold_now():
    held = call(box(), "query_records", register="Closure period")["which_hold_now"]
    assert [r["name"] for r in held["in_force_now"]["rows"]] == ["Summer shutdown"]
    assert [r["name"] for r in held["still_to_come"]["rows"]] == ["Level 7 rewiring"]
    assert held["already_over"] == 1


def test_a_last_day_is_a_whole_day_and_a_row_with_no_end_is_not_judged():
    held = call(box(), "query_records", register="Permit")["which_hold_now"]
    assert [r["name"] for r in held["in_force_now"]["rows"]] == ["Hot works"]
    assert held["still_to_come"]["matched"] == 0 and held["already_over"] == 1


def test_what_began_before_a_period_and_runs_into_it_is_given_beside_an_empty_count():
    """Nothing begins today, and the building is closed today."""
    got = call(box("Which closures are there today?"), "query_records", register="Closure period",
               date_from="2026-08-12", date_to="2026-08-12", date_field="startedAt")  # fmt: skip
    assert got["matched"] == 0  # the count asked for is not changed
    assert [r["name"] for r in got["began_before_this_period_and_run_into_it"]] == [
        "Summer shutdown"
    ]


def test_a_question_about_a_period_gone_by_is_not_told_what_holds_now():
    got = call(box("closures in July"), "query_records", register="Closure period",
               date_from="2026-07-01", date_to="2026-07-31")  # fmt: skip
    assert got["matched"] == 1 and "which_hold_now" not in got


def test_a_miss_on_a_field_the_register_has_not_still_says_what_holds_now():
    got = call(box(), "query_records", register="Closure period", where={"status": "closed"})
    assert got["status"] == tb.NOTHING_MATCHED
    assert got["which_hold_now"]["in_force_now"]["matched"] == 1


def test_counting_by_a_field_there_is_not_returns_the_rows_and_says_so():
    """BUG-1959: refused with sample values of each field, the samples became the answer."""
    got = call(box(), "query_records", register="Closure period", count_by="space")
    assert got["status"] == tb.OK and got["matched"] == 3 and "counts" not in got
    assert "no field 'space'" in got["not_counted"] and "appliesTo" in got["not_counted"]


def test_a_register_with_one_date_has_no_periods():
    rows = [reg.Record("b#1", "Check", "Lift test", {"dueDate": "2026-08-01"})]
    assert reg.Registers.ends_of(rows) is None
    assert reg.Registers().in_force(rows, "2026-08-12 10:00") == {}


@pytest.mark.parametrize(
    "fields, ends",
    [
        ({"startedAt": "2026-01-01", "endedAt": "2026-01-02"}, ("startedAt", "endedAt")),
        ({"validFrom": "2026-01-01", "validUntil": "2026-01-02"}, ("validFrom", "validUntil")),
        ({"startDate": "2026-01-01", "expiryDate": "2026-01-02"}, ("startDate", "expiryDate")),
        ({"effectiveFrom": "2026-01-01", "completedDate": "2026-01-02"}, None),
        ({"startsAt": "09:00", "endsAt": "10:00"}, None),
    ],
)
def test_the_two_ends_are_known_by_their_names_and_hold_dates(fields, ends):
    assert reg.Registers.ends_of([reg.Record("b#1", "R", "x", fields)]) == ends


# --- the closures, wherever they change an answer -----------------------------------------------


def test_the_closure_in_force_and_the_next_one_are_said_before_the_question():
    said = asyncio.run(closures.said(box()))
    now, later = [line for line in said.split("\n") if line.startswith("- ")]
    assert now.startswith("- CLOSED NOW: the whole building, from 2026-08-11 17:00")
    assert "still to come: Level 7" in later and "deep clean" not in said


def test_a_building_with_no_closure_recorded_is_told_nothing():
    without = "\n".join(line for line in TTL.split("\n") if "@prefix" in line or "b:L7 a" in line)
    assert asyncio.run(closures.said(box(ttl=without))) == ""
    assert asyncio.run(closures.said(box(now=datetime(2027, 3, 1, 9, 0)))) == ""


def test_the_model_reads_the_closure_and_may_repeat_its_dates():
    """A microwave was found and the answer refused: it gave the dates of the closure."""
    seen = []

    async def model(messages, tools, force_answer=False, **_):
        seen.append(messages)
        if len(seen) == 1:
            made = {"name": "find_places", "arguments": '{"text": "Room 7.31"}'}
            return {"content": "", "tool_calls": [{"id": "c1", "function": made}]}
        said = "Room 7.31 is on Level 7. The building is closed until 2026-08-17 07:00."
        return {"content": said, "tool_calls": []}

    got = asyncio.run(
        second_attempt.run(
            "Can I come in to Room 7.31?", {}, toolbox=box(), generate=model, deadline_s=300,
            now_local="2026-08-12 10:00",
        )  # fmt: skip
    )
    asked = [m["content"] for m in seen[0] if m["role"] == "user"][0]
    assert "CLOSED NOW: the whole building" in asked and asked.index("CLOSED") < asked.index("Que")
    assert got["accepted"], got.get("reason")


def test_what_changed_since_a_day_is_read_from_every_dated_record():
    got = call(box(), "what_changed", since="2026-08-10")
    assert [c["why"] for c in got["closures_that_began"]] == ["summer shutdown; staff cards only"]
    assert [(r["what"], r.get("effectiveTo")) for r in got["records_dated_in_this_period"]] == [
        ("Hot works", "2026-08-12"), ("Roof access", "2026-08-11"),
    ]  # fmt: skip
    assert got["counts"] == {"closures_that_began": 1, "records_dated_in_this_period": 2}
    ended = call(box(now=datetime(2026, 8, 18, 9, 0)), "what_changed", since="2026-08-15")
    assert ended["counts"] == {"closures_that_ended": 1}
    none = call(box(now=datetime(2027, 3, 1, 9, 0)), "what_changed", since="2027-02-20")
    assert none["status"] == tb.NOTHING_MATCHED and "not compared" in none["note"]


@pytest.mark.parametrize(
    "text, bears",
    [
        ("Is the building open today?", True),
        ("Can I come in and use a study room this afternoon?", True),
        ("What should I know about the building right now?", True),
        ("are there any access restrictions I should know about?", True),
        ("Is there restricted access anywhere today?", True),
        ("Why is it so empty today?", True),
        ("I need a room for 30 on Thursday", True),
        ("Where can I sit and work today?", True),
        ("Where can we eat our lunch?", True),
        ("Where can I find the wifi password?", False),
        ("What time do I have to be out of here tonight?", True),
        ("Which rooms were empty but heated yesterday?", False),
        ("Is there a microwave I can use?", False),
        ("Who do I tell that the toilet on floor 7 is blocked?", False),
        ("Is there an accessible toilet on every floor?", False),
        ("What needs doing this week?", False),
        ("Can I prop the store door open for ten minutes?", False),
        ("Why do we have an open-plan office?", False),
        ("What faults are open on floor 3?", False),
        ("Which work orders are still open?", False),
        ("Is the cafe open?", True),
        ("What time do the doors open?", True),
        ("What are your hours over Christmas?", True),
        ("Can I get access at the weekend?", True),
        ("Could we have a look round?", True),
        ("Can we automate an annual sustainability performance review?", False),
        ("Can we reduce the heating bill?", False),
        ("Is anything going on today?", True),
        # Each of these was answered with the dates of the closure first (BUG-2162).
        ("Which rooms spend the most hours above 1,000 ppm of CO2?", False),
        ("How much is a new access card?", False),
        ("Who is in the access permission register?", False),
        ("What's going on with the air handling unit on floor 7?", False),
        ("Is that happening on other floors?", False),
        ("Which contracts are coming to an end?", False),
        ("Can you open the vents in Room 7.31?", False),
    ],
)
def test_the_model_is_told_of_a_closure_only_when_it_changes_the_answer(text, bears):
    """BUG-1970: told of it always, it opened the answer about the helpdesk with the closure."""
    assert closures.change_the_answer(text) is bears


def test_a_short_follow_up_goes_on_from_the_question_before():
    before = [
        {"role": "user", "content": "Is it open today?"},
        {"role": "assistant", "content": "x"},
    ]
    assert closures.change_the_answer("And on Monday?", before)
    assert not closures.change_the_answer("And on Monday?")


def test_somebody_sent_to_a_closed_building_is_told_in_one_last_sentence():
    looked = [{"tool": "find_facility_or_topic", "status": "ok"}]

    def word(question, answer="In the kitchen on Level 7.", steps=looked, **kw):
        return asyncio.run(closures.last_word(box(**kw), question, answer, steps))

    assert word("Where can I print?") == (
        "The building is closed until 17 August 2026, 07:00 (summer shutdown; staff cards only)."
    )
    assert word("Where can I print?", answer="It is closed.") == ""
    assert word("Which floor is the printer on?") == ""
    assert word("The fire alarm is going off, what do I do?") == ""
    assert word("How warm is my room?", steps=[{"tool": "read_now", "status": "ok"}]) == ""
    assert word("Where can I print?", now=datetime(2026, 8, 20, 9, 0)) == ""


def test_a_toolbox_that_cannot_read_its_registers_costs_no_answer():
    async def broken(_q):
        raise RuntimeError("graph unreachable")

    down = tb.Toolbox(sparql=broken, namespace=NS, now=lambda: NOW)
    assert asyncio.run(closures.said(down)) == ""
    assert asyncio.run(closures.said(object())) == ""


def test_a_room_free_of_bookings_in_a_closure_comes_with_the_closure(monkeypatch):
    class Log:
        def build_overlap_window(self, *_a, **_k):
            return "SQL"

        async def execute_query(self, _sql):
            from types import SimpleNamespace

            return SimpleNamespace(success=True, data=[])

    box_ = box(events=Log(), policy=Policy())
    got = call(box_, "find_rooms", free_from="2026-08-12T14:00", free_to="2026-08-12T16:00")
    assert got["closed_in_this_period"][0]["closed"] == "the whole building"
    assert got["matched"] == 1  # which rooms are free of bookings is not changed
    after = call(box_, "find_rooms", free_from="2026-08-20T14:00", free_to="2026-08-20T16:00")
    assert "closed_in_this_period" not in after
    day = dict(kind="booking", start="2026-08-12", end="2026-08-12")
    logged = call(box_, "query_events", **day)
    assert logged["closed_in_this_period"][0]["closed"] == "the whole building"


@pytest.mark.parametrize(
    "start, end, found",
    [
        ("2026-08-11 16:00", "2026-08-11 16:59", 0),  # ends as it begins
        ("2026-08-11 16:00", "2026-08-11 18:00", 1),
        ("2026-08-17 07:00", "2026-08-17 09:00", 0),  # begins as it ends
        ("2026-08-12 10:00", "2026-08-12 10:00", 1),  # a moment
    ],
)
def test_a_closure_touches_a_period_by_its_hours(start, end, found):
    assert len(asyncio.run(closures.between(box(), start, end))) == found


def _warranties():
    book = reg.Registers()
    book.rows["Warranty"] = [
        reg.Record(
            f"b#{i}",
            "Warranty",
            i,
            {"effectiveFrom": "2024-01-01", "effectiveTo": to, "recordStatus": state,
             "coveredScope": scope},
        )
        for i, to, state, scope in (
            ("W-1", "2026-09-30", "active", "Air handler 1"),
            ("W-2", "2029-12-13", "active", "Solar panels"),
            ("W-3", "2024-09-30", "expired", "Lift"),
            ("W-4", "2026-03-14", "void", "Generator"),
        )
    ]  # fmt: skip
    return book


def test_a_register_in_a_few_lines_compares_its_last_days_with_today():
    """Two units out of warranty for three months were listed as covered: their rows said so."""
    glance = _warranties().at_a_glance("Warranty", now="2026-12-27 08:00")
    held = glance["which_hold_now"]
    assert [(r["id"], r["what"]) for r in held["in_force_now"]["rows"]] == [("W-2", "Solar panels")]
    assert held["over_and_still_marked_as_on"] == [
        {
            "id": "W-1",
            "what": "Air handler 1",
            "ended": "2026-09-30",
            "status_says": "active",
        }
    ]
    assert held["already_over"] == 3
    assert "not_finished" not in glance


def test_a_log_whose_open_rows_have_no_end_keeps_its_list_of_unfinished_ones():
    book = _warranties()
    del book.rows["Warranty"][1].fields["effectiveTo"]
    glance = book.at_a_glance("Warranty", now="2026-12-27 08:00")
    assert "which_hold_now" not in glance and "not_finished" in glance


@pytest.mark.parametrize(
    "question, bears",
    [
        ("How many lifts are available right now?", False),
        ("how many lift are available right now", False),
        ("Do you know if the repairman is available this afternoon?", False),
        ("Is there a meeting room available this afternoon?", True),
        ("Is the elevator available?", False),
        ("Which rooms are available now?", True),
        ("Is there a study room available this afternoon?", True),
    ],
)
def test_a_holiday_does_not_take_the_lifts_out_of_service(question, bears):
    assert closures.change_the_answer(question) is bears
