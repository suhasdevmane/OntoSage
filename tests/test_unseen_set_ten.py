# -*- coding: utf-8 -*-
"""What an unseen set of thirty-one turns got wrong, each held here by its cause."""

import asyncio
from datetime import date, datetime, timedelta

import pytest

from orchestrator.services.agent import abilities, free_times
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import question_notes as qn
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest
from tests.test_agent_find_rooms import AT_TWO, _booked, find, graph, rooms  # noqa: F401
from tests.test_agent_find_rooms import Log

pytestmark = pytest.mark.unit

SUNDAY = datetime(2026, 12, 27, 14, 0)


# --- so many of one day ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "question, now, want",
    [
        (
            "Compare the water use of the last two weekends",
            SUNDAY,
            "the most recent, 2026-12-19 and 2026-12-20; the one before that, 2026-12-12 and "
            "2026-12-13 (this one, from 2026-12-26",
        ),
        (
            "Compare the water use of the last two weekends",
            datetime(2026, 12, 23, 9),
            "the most recent, 2026-12-19 and 2026-12-20; the one before that, 2026-12-12 and "
            "2026-12-13.",
        ),
        (
            "the past 3 Mondays",
            datetime(2026, 12, 23, 9),
            "2026-12-21; the one before that, 2026-12-14; the one before that, 2026-12-07",
        ),
    ],
)
def test_the_last_few_of_a_day_have_dates(question, now, want):
    assert want in qn.dates_named(question, now)


def test_one_weekend_is_still_read_as_one():
    said = qn.dates_named("How warm was it last weekend?", SUNDAY)
    assert "this weekend is 2026-12-26 and 2026-12-27" in said


# --- the hour, and not the floor -------------------------------------------------------------
def test_when_is_a_time_of_day_and_which_room_is_not():
    assert qn.asks_which_hour("When does the building use the least power?")
    assert not qn.asks_which_hour("When is it the quietest, and in which room?")
    assert not qn.asks_which_hour("Which floor uses the least power?")


# --- a free time in a week -------------------------------------------------------------------
def test_a_day_has_the_gaps_between_what_is_booked():
    day = datetime(2026, 8, 12)
    at = lambda h, m=0: day.replace(hour=h, minute=m)  # noqa: E731
    got = free_times.gaps(
        [(at(9), at(11)), (at(10), at(12)), (at(12, 30), at(17, 30))], at(0), at(23)
    )
    assert got == [(at(8), at(9))]  # the half hours are too short to name
    assert free_times.in_words(got) == {"Wednesday 2026-08-12": "08:00 to 09:00"}
    assert free_times.in_words([]) == {"none": free_times.in_words([])["none"]}


def test_a_week_asks_when_and_an_hour_asks_whether():
    start = datetime(2026, 8, 10)
    assert free_times.asks_when("fit a class anywhere next week?", start, start + timedelta(days=7))
    assert not free_times.asks_when("free all week?", start, start + timedelta(days=7))
    assert not free_times.asks_when("free at two?", start, start + timedelta(hours=1))


def test_a_room_booked_on_one_day_is_free_at_other_times_that_week(find):  # noqa: F811
    week = {"free_from": "2026-08-12T08:00", "free_to": "2026-08-14T18:00"}
    got = find(kind="meeting room", floor="7", events=Log([_booked("7.01")]), **week)
    row = next(r for r in got["rooms"] if r["room"] == "Room 7.01")
    assert row["free"]["Wednesday 2026-08-12"] == "08:00 to 14:00, 15:00 to 18:00"
    assert "closures taken out" in str(got["needs"])
    through = find(
        kind="meeting room",
        floor="7",
        events=Log([_booked("7.01")]),
        question="free all week?",
        **week,
    )
    assert "Room 7.01" not in rooms(through)
    assert "Room 7.01" not in rooms(
        find(kind="meeting room", floor="7", events=Log([_booked("7.01")]), **AT_TWO)
    )


# --- what there is less of than should be kept -----------------------------------------------
def test_what_is_low_is_said_by_the_amounts_and_not_by_the_state():
    def row(i, name, held, least, state):
        kept = {"quantityOnHand": held, "minimumLevel": least, "recordStatus": state}
        return reg.Record(
            iri=f"http://x#{i}",
            register="StockItem",
            label=name,
            fields={**kept, "stockKind": "spare"},
        )

    got = reg.Registers.below_their_minimum(
        [row("S1", "Belts", "0", "2", "on_order"), row("S2", "Filters", "9", "4", "in_stock")]
    )
    assert [r["name"] for r in got["below_the_least_to_keep"]] == ["Belts"]
    assert got["below_the_least_to_keep"][0]["stockKind"] == "spare"
    assert reg.Registers.below_their_minimum([row("S2", "Filters", "9", "4", "in_stock")]) == {}


@pytest.mark.parametrize(
    "said",
    ["What spare parts are running low?", "Are we low on supplies?", "What do we need to reorder?"],
)
def test_the_stock_is_read_for_what_runs_low(said):
    assert fa.lookups_known(said, []) == [("query_records", {"register": "Stock item"})]


@pytest.mark.parametrize("said", ["Is anything late from last month?", "What's running late?"])
def test_late_is_overdue(said):
    assert fa.lookups_known(said, [])[0][0] == "what_is_due"


# --- an order to change a record -------------------------------------------------------------
@pytest.mark.parametrize(
    "said, is_it",
    [
        ("Assign the first one to the plumber", True),
        ("Can you close WO-0412 please?", True),
        ("Mark it as done", True),
        ("Cancel that inspection", True),
        ("Close the window", False),
        ("Close the blinds in 2.13", False),
        ("Which jobs were assigned to the plumber?", False),
        ("Cancel my alert", False),
        ("Complete list of the rooms on floor 2", False),
    ],
)
def test_who_orders_a_change_of_a_record(said, is_it):
    assert abilities.orders_a_change_of_a_record(said) is is_it


def test_such_an_order_is_answered_and_files_no_report(monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FIRST_ENABLED", True)
    said = "Assign the first one to the plumber"
    assert fa.wanted("maintenance", "maintenance", said, {})[0]
    assert fa.lookups_known(said, []) == [("what_can_be_done", {})]


# --- worse than now --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "low, high, lower, higher",
    [(40.45, 58.43, "yes, down to 40.45 %", "yes, up to 58.43 %"), (47.41, 47.41, "no", "no")],
)
def test_whether_it_has_been_worse_is_read_and_not_reasoned(low, high, lower, higher):
    class Reader:
        async def newest(self, points, _start, _end):
            return {points[0].uuid: Newest(47.41, datetime(2026, 5, 13, 14))}, {}

    from types import SimpleNamespace

    box = tb.Toolbox(sparql=None, reader=Reader(), namespace="http://x#", tz="UTC")
    read = SimpleNamespace(
        detail={"lowest": low, "highest": high}, point=SimpleNamespace(uuid="u"), unit="%"
    )
    got = asyncio.run(box._beside_now(read))
    assert got["has_been_lower_than_the_newest_in_this_period"] == lower
    assert got["has_been_higher_than_the_newest_in_this_period"] == higher


# --- a second look, asked live ---------------------------------------------------------------
@pytest.mark.parametrize(
    "question, want",
    [
        (
            "Could we fit a class of 40 anywhere in the week after New Year?",
            "'week after New Year' is 2027-01-04 to 2027-01-10",
        ),
        ("Is it open the week before Christmas?", "is 2026-12-14 to 2026-12-20"),
        ("Can I work here on New Year's Day?", "is Friday 2027-01-01"),
        ("Did anyone come in on Christmas Eve?", "is Thursday 2026-12-24"),
    ],
)
def test_a_named_day_has_its_date(question, want):
    assert want in " ".join(qn.feasts_named(question, SUNDAY))


def test_no_named_day_no_date():
    assert qn.feasts_named("Is anything due in the new building?", SUNDAY) == []


DRY = [{"role": "user", "content": "Why is it so dry in 5.08?"}]
READ = {"tool": "compare_with_usual", "arguments": {"place": "5.08", "quantity": "humidity"}}


def test_worse_lies_the_way_the_person_said():
    asked = "Has it been worse than this before?"
    assert "lower humidity" in fa.why_so.what_worse_means(asked, DRY)
    assert fa.why_so.what_worse_means("Has it been worse?", [DRY[0] | {"content": "hi"}]) == ""
    [(tool, given)] = fa.lookups_known(asked, [READ])
    assert tool == "read_period" and given["place"] == "5.08" and "above" not in given


def weekend(start, end):
    given = {"place": "the building", "quantity": "water flow", "start": start, "end": end}
    return {"tool": "read_period", "arguments": given}


def test_two_periods_read_one_by_one_are_explained_together():
    both = [weekend("2026-12-12", "2026-12-13"), weekend("2026-12-19", "2026-12-20")]
    [(tool, given)] = fa.lookups_known("What could explain the difference?", both)
    assert tool == "what_else_changed"
    assert (given["start"], given["compare_start"]) == ("2026-12-19", "2026-12-12")
    within = [weekend("2026-12-12", "2026-12-20"), weekend("2026-12-12", "2026-12-13")]
    assert fa.reasons.of_the_last_two(within) is None


@pytest.mark.parametrize(
    "said, room",
    [
        ("What does Room 0.01 have in it?", "Room 0.01"),
        ("What's in 5.08?", "5.08"),
        ("What is in room 2.13", "room 2.13"),
    ],
)
def test_what_is_in_a_room_is_read_from_the_room(said, room):
    assert fa.lookups_known(said, []) == [("find_places", {"text": room})]


def test_what_a_room_reads_is_another_question():
    assert fa.lookups_known("What is the temperature in 5.08?", []) == []


def test_the_same_at_weekends_reads_both_kinds_of_day():
    usual = {"tool": "what_is_usual", "arguments": {"quantity": "electricity", "days": "weekdays"}}
    got = fa.lookups_known("Is it the same at weekends?", [usual])
    assert [a["days"] for _t, a in got] == ["weekends", "weekdays"]
    assert got[0][1]["place"] == "the building"


def test_anything_late_does_not_lean_on_the_turn_before():
    from orchestrator.services.agent import in_full

    assert not in_full.leans("Is anything late from last month?", DRY)
    assert in_full.leans("Is anything late there?", DRY)


# --- and a third -----------------------------------------------------------------------------
def test_an_order_on_a_record_begins_with_what_is_not_done():
    said = "Assign the first one to the plumber"
    got = abilities.said_that_nothing_changed(said, "The job in Room 0.19 is still open.")
    assert got.startswith("I can read the building's records but not change them")
    own = "I can't assign jobs from here."
    assert abilities.said_that_nothing_changed(said, own) == own
    assert abilities.said_that_nothing_changed("Which job is first?", "WO-1.") == "WO-1."


def test_an_order_repeats_what_it_is_about():
    log = {"tool": "query_events", "arguments": {"kind": "work order"}}
    got = fa.lookups_known("Assign the first one to the plumber", [log])
    assert got == [("query_events", {"kind": "work order"})]


def test_dates_gone_by_are_said_to_be_when_the_answer_keeps_them():
    from orchestrator.services.agent import second_attempt as sa

    kept = "The bins will be emptied on 2020-09-19 and 2020-09-22."
    assert "These dates have passed" in sa.with_the_dates_gone_by(kept)
    fine = "They were emptied on 2020-09-19."
    assert sa.with_the_dates_gone_by(fine) == fine


def test_the_week_a_question_names_is_read_for_free_rooms(find):  # noqa: F811
    asked = "Is there a meeting room free next week?"
    got = find(question=asked, kind="meeting room", floor="7", events=Log())
    assert got["free_is_read_for"].startswith("2026-08-17 to 2026-08-23")
    assert "free_is_read_for" not in find(question="Which meeting room is big?", seats=4)


@pytest.mark.parametrize("said", ["Which bins are fullest?", "Are any bins overflowing?"])
def test_the_bins_are_read_from_their_sensors(said):
    assert fa.lookups_known(said, [])[0][1]["quantity"] == "waste fill"


def test_why_they_have_not_been_done_repeats_the_lookup():
    log = {"tool": "query_events", "arguments": {"kind": "work order"}}
    assert fa.lookups_known("Why haven't they been done?", [log]) == [
        ("query_events", {"kind": "work order"})
    ]


@pytest.mark.parametrize(
    "said",
    [
        "Room 0.01 (capacity 50) is free on Thursday 2027-01-07 and Friday 2027-01-08.",
        "Room 0.01 is free on 7 and 8 January 2027.",
        "Room 0.01 is free Mon 4, Thu 7 and Fri 8 January.",
        "Room 0.01 is free on 4, 7 and 8 January 2027, from 08:00 to 18:00.",
    ],
)
def test_a_day_that_a_result_lists_by_is_a_day_it_gives(said):
    """The rooms and their free days were right, and the answer was refused for the days."""
    free = {f"{day} 2027-01-0{n}": "08:00 to 18:00" for day, n in _FREE_DAYS}
    steps = [
        {
            "tool": "find_rooms",
            "arguments": {"free_from": "2027-01-04T00:00", "free_to": "2027-01-10T23:59"},
            "result": {"status": "ok", "rooms": [{"room": "Room 0.01", "holds": 50, "free": free}]},
        }
    ]
    question = "Could we fit a class of 40 anywhere in the week after New Year?"
    assert second_attempt.bind(said, steps, question)["unbound"] == []
    wrong = "Room 0.01 (capacity 50) is free on Wednesday 2027-01-06."
    assert second_attempt.bind(wrong, steps, question)["unbound"]


_FREE_DAYS = (("Monday", 4), ("Thursday", 7), ("Friday", 8))


@pytest.mark.parametrize(
    "said, gone",
    [
        ("The oldest is from 2026-07-31. The next oldest is from 2026-08-03.", False),
        ("Room 0.19 has the one of 2026-07-31; next to it, Room 0.20 has 2026-08-03.", False),
        ("The next service is on 2026-08-03.", True),
        ("The next test is due on 2026-08-03.", True),
    ],
)
def test_the_next_oldest_is_no_date_to_come(said, gone):
    """A list of the longest open jobs was sent back for giving its dates as still to come."""
    told = qn.next_is_gone(said, ["2026-07-31", "2026-08-03"], "2026-12-27")
    assert bool(told) is gone


def test_the_dot_of_a_room_number_ends_no_sentence():
    assert qn.asks_what_is_usual("Is Room 7.31 cold at night?")
    assert qn.asks_which_hour("When is Room 7.31 the busiest?")
    assert not qn.asks_which_hour("When is it open. The busiest rooms are listed")


# --- three answers of the benchmark that were wrong once ---------------------------------------
def test_a_day_is_not_compared_with_a_time_of_day():
    """The room had a session that day at 13:00, and was said to have none."""
    rows = [
        reg.Record("T-1", "Session", "One", {"startsAt": "13:00", "heldOn": "2026-11-12"}),
        reg.Record("T-2", "Session", "Two", {"startsAt": "09:00", "heldOn": "2026-11-13"}),
    ]
    book = object.__new__(reg.Registers)
    got = book.rows_where(
        rows, "startsAt", {"$gte": "2026-11-12T00:00", "$lte": "2026-11-12T23:59"}
    )
    assert [r.iri for r in got.rows] == ["T-1"] and "holds times of day only" in got.note
    dated = [reg.Record("J-1", "Job", "One", {"startsAt": "2026-11-12T13:00"})]
    assert book.rows_where(dated, "startsAt", {"$gte": "2026-11-12"}).rows == dated


def _schedule(*read_after):
    first = {
        "tool": "query_records",
        "status": "ok",
        "result": {
            "status": "ok",
            "register": "ServiceSchedule",
            "matched": 0,
            "other_registers_that_hold_it": [{"register": "PatrolCheckpoint", "rows": 1}],
        },
    }
    return [first, *read_after]


def test_none_in_one_register_is_not_none_when_another_holds_it():
    none = "There is no entry in the service schedule that applies to the comms room."
    told = second_attempt.none_here_and_held_there(none, _schedule())
    assert "PatrolCheckpoint" in told and "ServiceSchedule" in told
    read = {
        "tool": "query_records",
        "status": "ok",
        "result": {"status": "ok", "register": "PatrolCheckpoint", "matched": 1},
    }
    assert not second_attempt.none_here_and_held_there(none, _schedule(read))
    given = "The comms room is next due on 2027-01-04."
    assert not second_attempt.none_here_and_held_there(given, _schedule())


def test_only_a_question_of_what_comes_is_sent_back_for_dates_gone_by():
    """Sent back for its dates, a list of two tasks came back without the tasks."""
    said = "CLN-1 is one of them; its next due date is 2026-09-04. CLN-2 is the other."
    rows = [{"id": "CLN-1", "nextDue": "2026-09-04"}, {"id": "CLN-2", "nextDue": "2026-09-04"}]
    steps = [
        {
            "tool": "query_records",
            "status": "ok",
            "arguments": {},
            "result": {"status": "ok", "register": "Task", "matched": 2, "rows": rows},
        }
    ]
    of_kind = "List the cleaning tasks whose frequency is 'event-driven'"
    assert not second_attempt.objection_to(said, steps, of_kind)
    assert "have passed" in second_attempt.objection_to(said, steps, "When are they next cleaned?")
    assert "this date has passed" in second_attempt.with_the_dates_gone_by(said)


def test_a_record_of_checks_is_no_verdict_in_law():
    for asked in (
        "Is this building compliant with every regulation that applies to it?",
        "Do we comply with fire safety legislation?",
        "Is the building legally compliant?",
    ):
        assert "no record here certifies it" in qn.cautions(asked)
    assert "certifies" not in qn.cautions("Is Room 7.31 within the CO2 limit?")


def test_the_hour_of_the_least_power_is_read_by_the_hour():
    known = fa.lookups_known("When does the building use the least power?", [])
    assert known == [
        ("what_is_usual", {"quantity": "electricity", "days": "every day", "place": "the building"})
    ]
    assert fa.lookups_known("When did the building use the least power last week?", []) != known


@pytest.mark.parametrize(
    "said, right",
    [
        ("lowest on Saturday 13 December 2026.", "lowest on Sunday 13 December 2026."),
        ("on Friday, 2026-12-25 it was", "on Friday, 2026-12-25 it was"),
        ("on Monday 2026\u201112\u201122", "on Tuesday 2026\u201112\u201122"),
        ("Monday to Friday, 07:00 to 21:00", "Monday to Friday, 07:00 to 21:00"),
    ],
)
def test_a_date_has_its_own_weekday(said, right):
    assert second_attempt.with_the_right_weekday(said) == right


def test_the_verdict_in_law_is_left_out_and_what_is_overdue_stays():
    asked = "Is this building compliant with every regulation that applies to it?"
    said = (
        "No. The building is not fully compliant with every regulation.\n\nThe Hazard control "
        "register has two overdue rows:\n- FC-301, due 2026-08-12\n- the outlets on level 5\n\n"
        "These must be put right to bring the building into full regulatory compliance."
    )
    got = second_attempt.without_a_verdict_in_law(asked, said)
    assert got.startswith("No record here certifies") and "FC-301" in got
    assert "not fully compliant" not in got and "into full" not in got
    assert second_attempt.without_a_verdict_in_law("Is 7.31 within the limit?", said) == said


def test_the_week_after_a_day_is_not_the_week_from_today():
    """On 30 December it let 6 January pass as a day the person had asked for."""
    from orchestrator.services.agent import days_ahead

    today = date(2026, 12, 30)
    assert days_ahead.asked("Is a room free in the week after New Year?", today) is None
    assert days_ahead.asked("What is booked in the week of 12 January?", today) is None
    assert days_ahead.asked("What is due within a week?", today) == 7
    assert days_ahead.asked("What is due in the next two weeks?", today) == 14
