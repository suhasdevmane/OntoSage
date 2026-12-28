# -*- coding: utf-8 -*-
"""Shapes of question that two buildings were asked for the first time on 27 December 2026.

BUG-2383 to BUG-2391. Every place, thing and figure below is invented.
"""

from __future__ import annotations

import asyncio
import os

import pytest

os.environ.setdefault("STRICT_SECRETS", "false")

from orchestrator.services.agent import at_hours  # noqa: E402
from orchestrator.services.agent import changed, complete  # noqa: E402
from orchestrator.services.agent import first_attempt as fa  # noqa: E402
from orchestrator.services.agent import in_full, out_of_use  # noqa: E402
from orchestrator.services.agent import registers as reg  # noqa: E402
from orchestrator.services.agent import second_attempt as sa  # noqa: E402
from orchestrator.services.agent import toolbox as tb  # noqa: E402
from tests.test_agent_toolbox import Reader, box, call, graph  # noqa: E402,F401

pytestmark = pytest.mark.unit

DUE = [{"tool": "what_is_due", "arguments": {"days_ahead": 7}}]


def _tools(question, earlier=(), full=""):
    return [t for t, _ in fa.lookups_known(question, list(earlier), full)]


# ---------------------------------------------------------------- hours of the day
@pytest.mark.parametrize(
    "text, hours",
    [
        ("Which floor is warmest before nine?", ("06:00", "09:00")),
        ("which room is quietest after 5pm", ("17:00", "20:00")),
        ("which floor is busiest at noon", ("11:30", "12:30")),
        ("which floor is stuffiest in the afternoon", ("12:00", "18:00")),
        ("how many are there about 3?", ("14:30", "15:30")),
        ("which floor has more than 5 people", None),
        ("which room is above 26 degrees", None),
    ],
)
def test_the_hours_a_question_names(text, hours):
    assert at_hours.hours_said(text) == hours


def test_an_hour_with_no_day_is_of_an_ordinary_day_on_every_floor():
    ((tool, asked),) = fa.lookups_known("Which floor is warmest before nine?", [])
    assert tool == "what_is_usual"
    assert asked["of"] == "floors" and asked["days"] == "weekdays"
    assert (asked["from_time"], asked["to_time"]) == ("06:00", "09:00")
    assert "lowest" not in asked
    ((_, quiet),) = at_hours.which_then("Which room is quietest after five?")
    assert quiet["lowest"] is True and quiet["of"] == "rooms"


@pytest.mark.parametrize(
    "question",
    [
        "Which floor was warmest before nine yesterday?",
        "Which floor is warmest now?",
        "Which floor is warmest?",
    ],
)
def test_a_day_that_is_named_is_read_and_not_the_usual(question):
    assert at_hours.which_then(question) == []


# ---------------------------------------------------------------- my office, this building
def test_half_of_my_office_is_about_the_building():
    known = fa.lookups_known(
        "My office is freezing in the mornings, is that normal for this building?", []
    )
    assert [t for t, _ in known] == ["what_is_usual", "what_is_usual"]
    assert known[0][1]["place"] == "the building" and known[1][1]["of"] == "floors"
    assert {a["quantity"] for _, a in known} == {"temperature"}


@pytest.mark.parametrize(
    "question",
    [
        "My office is freezing in the mornings",  # nothing is asked of the building
        "Is my office normal for this building?",  # and nothing is felt
        "My office is freezing in the mornings, turn the heating up like in the whole building",
    ],
)
def test_without_the_building_the_room_is_asked_for(question):
    assert not fa._is_it_so_here(question)


# ---------------------------------------------------------------- what first, what is worse
@pytest.mark.parametrize(
    "question, earlier",
    [
        ("Morning. Anything I should look at first today?", ()),
        ("What would you fix first and why?", [{"tool": "what_changed", "arguments": {}}]),
        ("Any problems I need to deal with this morning?", ()),
    ],
)
def test_what_comes_first_rests_on_what_is_due_and_what_is_wrong(question, earlier):
    assert _tools(question, earlier) == ["what_is_due", "what_is_wrong_now"]


def test_the_first_of_those_goes_on_from_the_list_before():
    assert fa.lookups_known("Which of those would you fix first?", DUE) == [
        ("what_is_due", {"days_ahead": 7})
    ]


def test_getting_worse_is_read_from_the_logs_and_the_dates_too():
    assert _tools("What's getting worse?")[:2] == ["what_changed", "what_is_due"]
    assert _tools("Is anything getting worse in the building?")[:1] == ["what_changed"]
    # One quantity is that quantity's own question.
    assert "what_is_due" not in _tools("Is the air getting worse?")


def test_performance_with_no_period_is_of_the_week_that_is_over():
    known = fa.lookups_known("Give me the building's performance in three sentences", [])
    asked = [a["quantity"] for t, a in known if t == "compare_with_usual"]
    assert asked == ["electricity", "water", "CO2", "temperature"]
    begins, ends = known[0][1]["start"], known[0][1]["end"]
    assert begins.endswith("00:00") and ends.endswith("23:59") and begins < ends
    assert not fa._how_it_went("What is the building's energy performance certificate?")
    assert not fa._how_it_went("When is the building performance review?")


# ---------------------------------------------------------------- the oldest open, a register
def test_the_oldest_open_job_is_one_that_is_open():
    known = fa.lookups_known(
        "How long has the oldest one been open?",
        DUE,
        "How long has the oldest work order been open?",
    )
    # The late checks as well: "the furthest past its date" was given wrong from another lookup.
    assert [t for t, _ in known] == ["what_is_due", "query_events"]
    asked = known[-1][1]
    assert asked["kind"] == "work order"
    assert asked["start"] == asked["end"]
    assert not fa._the_longest_open(
        "How long has the oldest one been open?", "How long has the oldest alarm been open?"
    )


def test_a_register_asked_for_by_name_is_read_whole():
    assert fa.lookups_known("What's on the risk register for this building?", []) == [
        ("query_records", {"register": "risk register"})
    ]
    assert not fa._ON_THE_REGISTER_RE.search("Where do I register?")


def test_a_row_named_by_its_number_is_shown_with_its_subject():
    book = reg.Registers()
    what = ("Work on the roof", "Lifting of crates", "Wet floors", "Trailing cables")
    book.rows["Risk"] = [
        reg.Record(
            f"x#{n}",
            "Risk",
            f"K-{n}",
            {"recordId": f"K-{n}", "coveredScope": w, "effectiveFrom": f"2026-0{n + 1}-01"},
        )
        for n, w in enumerate(what)
    ]
    newest = book.at_a_glance("Risk")["newest"]
    assert [r["what"] for r in newest] == list(reversed(what))


def test_rooms_to_leave_out_today():
    assert _tools("Any rooms I should skip today?")[0] == "what_is_wrong_now"
    assert not fa._ROOMS_TO_LEAVE_RE.search("Which rooms should I avoid if I have asthma?")


# ---------------------------------------------------------------- follow-ups
def test_the_biggest_one_is_not_chosen_by_the_model():
    before = [
        {"role": "user", "content": "Which contracts end this year?"},
        {"role": "assistant", "content": "K-11 for lifts and K-12 for windows."},
    ]
    said = "Who's the supplier for the biggest contract, K-12?"
    assert in_full.usable("Who's the supplier for the biggest one?", said, before) == ""
    assert in_full.usable("Who's the supplier for the second one?", said, before) == said
    assert fa.lookups_known("Who's the supplier for the biggest one?", DUE) == [
        ("what_is_due", {"days_ahead": 7})
    ]


def test_what_is_due_is_not_narrowed_to_the_turn_before(monkeypatch):
    before = [
        {"role": "user", "content": "Which cleaning tasks are late?"},
        {"role": "assistant", "content": "Two are."},
    ]
    monkeypatch.setattr(in_full, "on", lambda: True)

    async def _never(_prompt):
        raise AssertionError("it was asked")

    assert asyncio.run(in_full.read("And what's due this week?", before, _never)) == ""


# ---------------------------------------------------------------- what an answer may not say
OUT = {
    "tool": "find_facility_or_topic",
    "result": {
        "status": "ok",
        "marked_out_of_service": [
            {
                "label": "Accessible toilet",
                "location": "Room 2.90",
                "on_the_floor_asked_about": True,
            }
        ],
    },
}


def test_a_toilet_out_of_service_is_not_given_as_one_to_use():
    said = out_of_use.given_though_out_of_use(
        "Yes, there are accessible toilets on floor 2.", [OUT]
    )
    assert "marked out of service" in said and "Room 2.90" in said
    fine = "The accessible toilet on floor 2 is out of service; the nearest is on floor 1."
    assert not out_of_use.given_though_out_of_use(fine, [OUT])
    assert not out_of_use.given_though_out_of_use("The café is on floor 0.", [OUT])


def test_one_out_of_service_elsewhere_is_no_reason_to_send_it_back():
    other = {"result": {"marked_out_of_service": [{"label": "Toilet", "location": "Room 5.1"}]}}
    assert not out_of_use.given_though_out_of_use("There are toilets on floor 2.", [other])


def test_an_outage_that_no_lookup_shows_is_refused():
    found = {"result": {"assets_marked_out_of_service": [{"what": "Drinking water point 2"}]}}
    said = "Fix the water point first. The lift outage and the study area can wait."
    assert "lift is out of use" in out_of_use.an_outage_nobody_recorded(said, [found])
    held = {"result": {"equipment_with_an_outage_not_closed": [{"what": "Passenger lift 1"}]}}
    assert not out_of_use.an_outage_nobody_recorded(said, [found, held])
    assert not out_of_use.an_outage_nobody_recorded("There is no lift outage recorded.", [found])


def test_the_warmest_with_a_warmer_one_beside_it():
    said = "Floor 1 is the warmest at 22.48 °C, with floor 0 slightly cooler, averaging 22.67 °C."
    assert "22.67" in sa.wrong_way_round(said)
    right = "Floor 1 is the warmest at 22.88 °C, with floor 0 slightly cooler, averaging 22.67 °C."
    assert not sa.wrong_way_round(right)
    low = "The quietest is Room 5.1 at 31 dB; Room 5.2 is a little louder, at 30 dB."
    assert sa.wrong_way_round(low)
    assert not sa.wrong_way_round("It is warmest at 3 pm, and cooler by 6 pm.")


def test_a_meter_that_stopped_is_not_told_as_no_meter():
    step = {
        "tool": "read_period",
        "status": "no_rows_in_window",
        "result": {"sensor": "Main meter", "last_reading_before_it": "2026-08-05 15:52:00"},
    }
    said = "There is no electricity-usage data recorded for the building."
    assert "2026-08-05" in sa.a_stopped_series_told_as_none(said, [step])
    told = "No electricity readings are held for last week: the meter last read on 5 August 2026."
    assert not sa.a_stopped_series_told_as_none(told, [step])
    assert not sa.a_stopped_series_told_as_none(said, [])


# ---------------------------------------------------------------- from how many rooms
def _of(rooms, value, unread=0):
    detail = {"read_as": f"{rooms} rooms, one sensor each", "rooms_without_a_reading": unread}
    return tb._Read(tb.OK, "The building", "temperature", "°C", value, detail)


def test_a_figure_of_three_rooms_of_many_says_so():
    said = tb.few_rooms_speak(_of(3, 20.7, 129))
    assert said["read_from"] == "3 rooms of 132 with a sensor for it" and said["say_this_too"]
    assert tb.few_rooms_speak(_of(120, 20.7, 12)) == {}


def test_a_week_read_in_other_rooms_is_not_compared_with(box, monkeypatch):  # noqa: F811
    tools = box(Reader())
    read = [_of(132, 22.0)] + [_of(3, 20.7, 129)] * 60

    async def _measure(place, quantity, window, statistic="average"):
        return read.pop(0)

    monkeypatch.setattr(tools, "_measure", _measure)
    day = {"start": "2026-08-10 00:00", "end": "2026-08-10 23:59"}
    got = call(tools, "compare_with_usual", place="the building", quantity="temperature", **day)
    assert got["status"] == tb.NO_ROWS
    assert not got.get("is_it_usual") and "fewer than half" in got["not_compared_with"]


def test_floors_said_as_a_range_name_the_last_of_them():
    for said in ("floors 0 through 3", "floors 0 to 3", "Floors 0\u20133"):
        assert {"0", "3"} <= sa._floors_in(f"132 rooms on {said} have a sensor."), said


def test_what_has_lapsed_is_what_is_past_its_date():
    assert _tools("Which safety inspections have lapsed?") == ["what_is_due"]
    ((_, asked),) = fa.lookups_known("Which fire safety checks have lapsed?", [])
    assert "fire" in asked["about"]
    assert "what_is_due" not in _tools("Which contracts have expired?")


def test_the_ones_that_have_not_lapsed_are_not_missing():
    rows = [{"id": f"c{n}", "name": f"Check number {n}", "dueDate": "2026-01-01"} for n in range(5)]
    step = {
        "tool": "query_records",
        "status": "ok",
        "arguments": {"where": {"recordStatus": "open"}},
        "result": {"rows": rows, "matched": 5},
    }
    said = "Check number 0, Check number 1, Check number 2 and Check number 3."
    assert not complete.rows_left_out("Which inspections have lapsed?", said, [step])
    assert "Check number 4" in complete.rows_left_out("Which inspections are open?", said, [step])


def test_the_end_of_the_next_three_months_is_counted_from_today():
    from datetime import date

    held = sa._ends_of_so_many(
        "Which contracts run out in the next three months?", date(2026, 11, 30)
    )
    assert "2027-02-28" in held
    assert "2026-11-23" in sa._ends_of_so_many("over the last seven days", date(2026, 11, 30))
    assert not sa._ends_of_so_many("Which contracts run out?", date(2026, 11, 30))


def test_the_oldest_of_a_mixed_list_is_the_oldest_job_and_the_latest_check():
    mixed = [*DUE, {"tool": "what_is_wrong_now", "arguments": {}}]
    assert _tools("How long has the oldest one been open?", mixed) == [
        "what_is_due",
        "query_events",
    ]
    alarm = "How long has the oldest alarm been open?"
    assert "query_events" not in _tools("How long has the oldest one been open?", mixed, alarm)


def test_what_it_is_meant_to_be_is_its_range_and_its_set_point():
    earlier = [{"tool": "what_is_usual", "arguments": {"place": "Room 7.31", "quantity": "co2"}}]
    known = fa.lookups_known("What temperature is it meant to be?", earlier)
    assert known[0] == ("read_now", {"place": "Room 7.31", "quantity": "temperature"})
    assert known[1][0] == "search_documents"
    assert _tools("What temperature should the lab be?")[0] == "read_now"
    assert not fa._MEANT_TO_BE_RE.search("What temperature is it in the lab?")


def test_few_rooms_are_said_beside_the_figure():
    held = tb.few_rooms_speak(_of(3, 20.73, 129), 20.73)
    step = {"tool": "what_is_usual", "result": {"usual": 20.73, **held}}
    said = complete.still_to_be_said("It is usually 20.7 °C in the morning.", [step])
    assert "3 of the 132 rooms" in said
    assert not complete.still_to_be_said("From 3 of its rooms, it is usually 20.7 °C.", [step])


def test_a_gap_in_the_logs_is_not_told_as_nothing_raised():
    class Tools:
        async def query_events(self, kind, start, end):
            Tools.asked = (start, end)
            return {"started_in_the_period": 0}

    got = asyncio.run(changed._the_time_before(Tools(), "2026-05-29 00:00", "2026-06-26 00:00"))
    assert Tools.asked == ("2026-05-01 00:00", "2026-05-28 23:59")
    assert "cannot be told" in got["not_recorded"] and "work_orders_raised" not in got


def test_the_floor_used_most_on_a_day_is_ranked_by_all_its_people():
    ((tool, asked),) = fa.lookups_known("Which floor was used most yesterday?", [])
    assert tool == "rank_places" and asked["of"] == "floors" and asked["statistic"] == "average"
    assert asked["start"][:10] == asked["end"][:10] and asked["order"] == "highest first"
    ((_, few),) = fa._which_floor_was_used("Which floor was the emptiest yesterday?")
    assert few["order"] == "lowest first"


@pytest.mark.parametrize(
    "question",
    [
        "Is that lift working at the moment?",
        "Is the lift from the ground floor to the second floor working at the moment?",
    ],
)
def test_whether_a_lift_works_is_in_the_records_of_what_is_wrong(question):
    assert _tools(question)[0] == "what_is_wrong_now"


def test_each_floor_after_a_count_of_sensors_is_read_for_its_own_day():
    earlier = [{"tool": "what_is_measured", "arguments": {"about": "temperature"}}]
    ((tool, asked),) = fa.lookups_known("Give me yesterday's average for each floor", earlier)
    assert tool == "rank_places" and asked["quantity"] == "temperature" and asked["of"] == "floors"
    assert asked["start"][:10] == asked["end"][:10] and asked["order"] == "highest first"
    ((_, before),) = fa.lookups_known("Would it be better on another floor?", earlier)
    assert before["order"] == "lowest first" and "start" not in before


def test_a_fault_in_a_known_shape_leaves_the_model_to_choose(monkeypatch):
    def _breaks(*_args):
        raise KeyError("arguments")

    monkeypatch.setattr(fa, "lookups_known", _breaks)
    assert fa.known_or_none("Which floor is warmest?", []) == []


def test_how_to_get_a_room_is_asked_of_this_building():
    question = "How do I get a room for a meeting?"
    known = fa.lookups_known(question, [])
    assert known[0] == ("find_facility_or_topic", {"text": "get room"})
    attempt = {
        "accepted": True,
        "text": "The records do not say.",
        "steps": [],
        "kind": {"kind": "not_in_model"},
    }
    kept = fa._only_from_the_building(question, attempt, "general_guidance")
    assert kept["accepted"]
    assert not fa._GET_ONE_HERE_RE.search("How do I get to the lab?")
    assert not fa._GET_ONE_HERE_RE.search("How do I get rid of the smell in the room?")


def test_where_something_is_wants_a_place():
    from orchestrator.services.agent import question_notes

    assert "where it is" in question_notes.cautions("Where are the fire exits?")
    assert "where it is" not in question_notes.cautions("Where can I eat?")


# ---------------------------------------------------------------- how far ahead
@pytest.mark.parametrize(
    "question, days",
    [
        ("Which risk assessments need doing before February?", 35),
        ("What is due by the end of January?", 35),
        ("What inspections fall due in March?", 94),
        ("What needs doing before 14 January?", 18),
        ("Which checks are due in the next three weeks?", 21),
        ("What is due in the next couple of months?", 62),
        ("What needs doing this week?", 7),
        ("What is due next month?", 35),
        ("What needs doing this month?", 4),
        ("What needs doing before December?", 338),
        ("What needs doing?", None),
    ],
)
def test_how_far_ahead_a_question_looks(question, days):
    from datetime import date

    from orchestrator.services.agent import days_ahead

    assert days_ahead.asked(question, date(2026, 12, 27)) == days


@pytest.mark.parametrize(
    "question, about",
    [
        ("Which risk assessments need doing before February?", "risk assessments"),
        ("Which fire extinguishers need servicing?", "fire extinguishers"),
        ("Which risk assessments are due before March?", "risk assessments"),
        ("What lift inspections fall due next month?", "lift"),
    ],
)
def test_work_that_needs_doing_is_compared_by_its_dates(question, about):
    ((tool, asked),) = fa.lookups_known(question, [])
    assert tool == "what_is_due" and about in asked["about"]


@pytest.mark.parametrize(
    "question", ["Which rooms need testing for CO2?", "Which rooms are due to be painted?"]
)
def test_rooms_that_need_something_are_no_register(question):
    assert "what_is_due" not in _tools(question)


# ---------------------------------------------------------------- is it healthy
@pytest.mark.parametrize(
    "question",
    [
        "In one line, is the building healthy?",
        "Is the building in good shape?",
        "Is this building running well?",
        "What worries you most?",
        "What should I ask the facilities team about?",
    ],
)
def test_whether_a_building_is_well_is_an_overview(question):
    assert ("what_is_wrong_now", {}) in fa.lookups_known(question, [])


@pytest.mark.parametrize(
    "question",
    ["Is the building open tomorrow?", "Is the building well insulated?", "Is it healthy in here?"],
)
def test_other_questions_of_the_building_are_none(question):
    assert not fa._wants_an_overview(question)


def test_the_health_of_a_building_names_no_kind_of_thing():
    from orchestrator.services.agent import wrong_now

    assert not wrong_now.names_a_kind("health")
    assert not wrong_now.names_a_kind("overall condition")
    assert wrong_now.names_a_kind("lift")


# ---------------------------------------------------------------- what runs at night
@pytest.mark.parametrize(
    "question, asks",
    [
        ("What's running at night?", True),
        ("Is anything left on overnight?", True),
        ("What equipment stays on out of hours?", True),
        ("What was running last night?", False),
        ("What events are running this week?", False),
        ("Is the lift running at night?", False),
    ],
)
def test_what_runs_at_night_is_told_by_what_is_used_then(question, asks):
    known = fa._what_runs_at_night(question)
    assert bool(known) is asks
    if asks:
        assert {a.get("quantity", "electricity") for _, a in known} == {"electricity"}
        assert known[0][1]["from_time"] == "22:00"


# ---------------------------------------------------------------- a sensor that has stopped
def test_a_supply_that_only_a_power_sensor_measures_is_measured(box, monkeypatch):
    """BUG-2403: "the building does not record electricity usage anywhere", with one that had."""
    from orchestrator.services.agent import measured

    asked, look = [], measured.look

    async def _look(tools, about="", place=""):
        asked.append(about)
        return await look(tools, about, place)

    monkeypatch.setattr(measured, "look", _look)
    call(box(), "what_is_measured", about="electricity")
    call(box(), "what_is_measured", about="pressure")
    assert asked == ["electricity", "electric power", "pressure"]


def test_when_every_sensor_of_a_kind_stopped_is_said():
    from datetime import datetime, timedelta

    from orchestrator.services.agent import measured

    now = datetime(2026, 12, 27, 12, 0)

    class _Reads:
        def __init__(self, last):
            self.last = last

        async def beside(self, point, _start, _end):
            return self.last[point], None

    class _Tools:
        def __init__(self, last):
            self._reader = _Reads(last)

        def _now(self):
            return now

        def _to_local(self, at):
            return at.strftime("%Y-%m-%d %H:%M:%S")

    gone = _Tools({"a": datetime(2026, 8, 5, 9, 0), "b": datetime(2026, 8, 4, 9, 0)})
    assert asyncio.run(measured._silent_since(gone, ["a", "b"])) == "2026-08-05 09:00"
    one = _Tools({"a": datetime(2026, 8, 5, 9, 0), "b": now - timedelta(minutes=5)})
    assert asyncio.run(measured._silent_since(one, ["a", "b"])) == ""


# ---------------------------------------------------------------- which of them
BEFORE = [
    {"role": "user", "content": "Show me every contract that has expired"},
    {"role": "assistant", "content": "One has: **KT-109** Window cleaning, ended 2026-05-31."},
]


def test_which_of_them_is_not_answered_with_others():
    from orchestrator.services.agent import of_them

    question = "Which of them are still marked active?"
    said = of_them.objection(question, "Active: KT\u2011101 Chillers, KT-112 Alarms.", BEFORE)
    assert "KT109" in said and "KT101" in said
    assert of_them.objection(question, "None: KT\u2011109 is marked expired.", BEFORE) == ""
    assert of_them.objection("Which contracts are active?", "KT-101.", BEFORE) == ""
    cut = [{"role": "assistant", "content": "KT-109, KT-110 and 5 more."}]
    assert of_them.objection(question, "KT-101 is.", cut) == ""
    other = [{"role": "assistant", "content": "Two rooms: RM101 and RM102."}]
    assert of_them.objection(question, "Both are under contract KT-101.", other) == ""


@pytest.mark.parametrize(
    "question, asks",
    [
        ("And somewhere to sit and eat?", True),
        ("Where can I get a coffee?", True),
        ("Where can I have my lunch?", True),
        ("Is there anywhere to buy food?", True),
        ("Where can I get some water?", False),
        ("What time is lunch?", False),
    ],
)
def test_somewhere_to_eat_is_every_place_that_is_recorded(question, asks):
    known = fa.lookups_known(question, [])
    assert bool(known and "vending" in str(known[0][1])) is asks


def test_work_still_to_come_is_named_beside_what_is_late():
    rows = [{"what": "Slips on wet floors", "id": "KR-25", "due": "2027-01-19"}]
    steps = [
        {
            "tool": "what_is_due",
            "arguments": {"about": "risk assessments", "days_ahead": 35},
            "status": "ok",
            "result": {"status": "ok", "due_soon": rows},
        }
    ]
    question = "Which risk assessments need doing before February?"
    said = complete.coming_left_out(question, "Two are overdue: KR-31 and KR-22.", steps)
    assert "Slips on wet floors (due 2027-01-19)" in said
    assert complete.coming_left_out(question, "KR-31, KR-22 and KR-25.", steps) == ""
    late = "Which risk assessments are overdue?"
    assert complete.coming_left_out(late, "KR-31 and KR-22.", steps) == ""


def test_the_day_a_question_looks_ahead_to_may_be_said(monkeypatch):
    from datetime import datetime

    from orchestrator.services import requested_interval as ri

    monkeypatch.setattr(ri, "building_local_now", lambda *_a: datetime(2026, 12, 27, 12, 0))
    ends = sa._ends_of_the_period("Which risk assessments need doing before February?")
    assert {"2027-01-31", "2027-02-01"} <= ends


# ---------------------------------------------------------------- a store that has ended
def test_what_is_usual_is_read_from_the_last_days_that_were_stored():
    """BUG-2410: "not recorded", of a meter that had a year of readings until it stopped."""
    from datetime import datetime

    from orchestrator.services.agent import usual
    from tests import test_agent_first_questions_of_a_new_building as new

    ended = datetime(2026, 8, 5, 9, 0)

    class _Stopped(new.Reader):
        async def stats(self, points, start, end, above=None):
            if start >= ended:
                return {}, {}
            return await super().stats(points, start, end, above)

        async def beside(self, point, start, end):
            return ended, None

    from rdflib import Graph

    from orchestrator.services.agent import catalogue as cat
    from tests.building_files import runner

    async def nothing(_q):
        return []

    cat.invalidate()
    tools = tb.Toolbox(
        sparql=runner(Graph().parse(data=new.TTL, format="turtle")),
        reader=_Stopped({"S1": 21.0}),
        concept_resolve=nothing,
        namespace=new.NS,
        building_id="usual_ended",
        tz="UTC",
        now=lambda: new.NOW,
        question="How many people are usually in the cafe?",
    )
    got = call(tools, "what_is_usual", quantity="people", place="cafe", days="weekdays")
    cat.invalidate()
    assert got["status"] == "ok", got
    assert got["nothing_stored_since"].startswith("2026-08-05")
    assert all(d < "2026-08-05" for d in got["days"])
    import re

    assert re.search(got["_goes_with"]["unless"], "until 5 August 2026")
    assert re.search(usual._day_in_words("2026-05-14"), "since May 14")


# ---------------------------------------------------------------- verdicts with nothing behind them
def _step(tool, status="ok", result=None, **arguments):
    return {"tool": tool, "arguments": arguments, "status": status, "result": result or {}}


def test_no_verdict_is_given_on_what_has_no_reading():
    """BUG-2413: "electricity readings are within the recommended range", of a silent meter."""
    steps = [
        _step("compare_with_usual", "no_rows_in_window", quantity="electricity"),
        _step("compare_with_usual", quantity="CO2"),
    ]
    said = complete.judged_without_a_reading(
        "CO2 is lower than usual and electricity readings are within the recommended range.", steps
    )
    assert "electricity" in said and "no verdict" in said
    fine = "CO2 is lower than usual, and electricity has no readings for the period."
    assert complete.judged_without_a_reading(fine, steps) == ""


def test_no_rise_is_told_beside_weeks_that_were_not_recorded():
    gap = {"in_as_long_a_time_before": {"not_recorded": "the logs hold nothing for that time"}}
    steps = [_step("what_changed", result=gap)]
    said = complete.judged_without_a_reading(
        "90 work orders were raised, a sharp increase over the four weeks before.", steps
    )
    assert "cannot be told" in said
    plainly = "90 work orders were raised; the weeks before were not recorded."
    assert complete.judged_without_a_reading(plainly, steps) == ""


def test_the_longest_overdue_is_the_one_of_the_earliest_date():
    """BUG-2414."""
    late = [
        {"what": "Test of appliances", "due": "2026-05-16"},
        {"what": "Doors", "due": "2026-07-23"},
    ]
    risks = [{"what": "Hot water", "due": "2026-10-04"}]
    result = {
        "the_longest_overdue_of_all": {**late[0], "register": "Compliance check"},
        "registers": [
            {"register": "Compliance check", "longest_overdue": late},
            {"register": "Risk assessment", "longest_overdue": risks},
        ],
    }
    steps = [_step("what_is_due", result=result, days_ahead=7)]
    wrong = "The most overdue compliance check is Doors, which was due on 2026-07-23."
    assert "Test of appliances, due 2026-05-16" in complete.not_the_longest_overdue(wrong, steps)
    right = "The most overdue is the test of appliances (2026-05-16)."
    assert complete.not_the_longest_overdue(right, steps) == ""
    own = "The longest overdue risk assessment is Hot water (2026-10-04)."
    assert complete.not_the_longest_overdue(own, steps) == ""


def test_the_year_of_a_month_that_is_known_is_no_new_figure():
    days = {"2027-02-01", "2026-12-27"}
    assert sa._the_year_of_a_month("2027", "Three are due before February 2027.", days)
    assert not sa._the_year_of_a_month("2027", "Three are due before March 2027.", days)
    assert not sa._the_year_of_a_month("2027", "It holds 2027 people.", days)


def test_a_rise_is_found_in_a_word_written_with_a_hyphen():
    """The model writes "work\u2011orders": read as another word, the rise was let through."""
    gap = {"in_as_long_a_time_before": {"not_recorded": "the logs hold nothing for that time"}}
    steps = [_step("what_changed", result=gap)]
    said = complete.judged_without_a_reading(
        "There is a sharp rise in work\u2011orders: 90 in four weeks, against none recorded before.",
        steps,
    )
    assert "cannot be told" in said


def test_what_is_used_at_night_is_told_when_it_was_read():
    """BUG-2416: "what's running at night?" was told of the cleaning rounds."""
    from orchestrator.services.agent import question_notes

    assert question_notes.asks_what_runs_at_night("What's running at night?")
    assert not question_notes.asks_what_runs_at_night("Who cleans at night?")
    night = {"average_rate": "3.41 kW", "nothing_stored_since": "2026-08-05 15:52"}
    steps = [_step("what_is_usual", result=night, quantity="electricity")]
    said = complete.night_use_left_out("Cleaning tasks CR01 and CR02 are done at night.", steps)
    assert "3.41 kW" in said and "2026-08-05" in said
    told = "About 3.41\u202fkW was used at night in the last days recorded, up to 5 August."
    assert complete.night_use_left_out(told, steps) == ""
    assert complete.night_use_left_out("The records do not show it.", []) == ""


def test_a_late_check_is_not_called_up_to_date():
    """BUG-2417: "the fire-alarm tests are within their intervals", of one due in August."""
    line = {
        "register": "Compliance check",
        "longest_overdue": [{"what": "Portable appliance testing (PAT)", "due": "2026-05-16"}],
        "overdue_as_well": ["Fire alarm weekly call-point test (due 2026-08-23)"],
    }
    steps = [_step("what_is_due", result={"registers": [line]})]
    said = complete.late_and_called_in_order(
        "The only alarms are the routine fire\u2011alarm tests, still within their scheduled intervals.",
        steps,
    )
    assert "2026-08-23" in said
    for fine in (
        "The weekly fire extinguisher test is up to date.",
        "The fire alarm test is not up to date.",
        "The fire alarm test was due on 2026-08-23.",
    ):
        assert complete.late_and_called_in_order(fine, steps) == "", fine


def test_a_check_whose_next_day_has_gone_is_not_called_in_time():
    """BUG-2430: "the July test falls within the required interval", the next one due in August."""
    row = {
        "id": "weekly_test", "name": "Fire alarm weekly call-point test",
        "dueDate": "2026-08-23T02:31:24", "recordStatus": "open",
    }  # fmt: skip
    said = (
        "Yes. The last fire\u2011alarm call\u2011point test was completed on 2026-07-25. The next "
        "is due on 2026-08-23. Therefore the 2026-07-25 test falls within the required interval."
    )

    def judged(answer, **changed):
        steps = [_step("query_records", result={"rows": [{**row, **changed}]})]
        return complete.late_and_called_in_order(answer, steps)

    assert "due on 2026-08-23" in judged(said)
    assert judged(said, recordStatus="completed") == ""
    assert judged(said, dueDate="2099-08-23") == ""
    late = "The fire alarm call-point test is overdue. All others are on schedule."
    assert judged(late) == ""
    # Looked up for this one subject, it is what the answer speaks of.
    line = {"longest_overdue": [{"what": row["name"], "due": "2026-08-23"}]}
    about = [_step("what_is_due", result={"registers": [line]}, about="fire alarm")]
    assert "due on 2026-08-23" in complete.late_and_called_in_order(said, about)


def test_a_round_starts_where_people_were():
    """BUG-2437: "where do I start tonight?" was told of the bookings of the next day."""
    tools = _tools("Where do I start tonight?")
    assert tools == ["what_is_due", "what_is_wrong_now", "rank_places"]
    assert _tools("Where do I start?") == ["what_is_due", "what_is_wrong_now"]
    assert "what_is_due" not in _tools("Where do I start with booking a room?")
    asked = dict(fa.lookups_known("Where do we start this evening?", []))["rank_places"]
    assert asked["quantity"] == "people" and asked["start"].endswith("00:00")


def test_a_trade_that_is_named_answers_which_trade():
    """ "Electrical and plumbing, 7 each" was sent back as naming none of the work orders."""
    rows = [{"place": "RM220", "trade": "plumbing"}, {"place": "RM101", "trade": "electrical"}]
    steps = [_step("query_events", result={"rows": rows})]
    said = "Electrical and plumbing are the busiest, with 7 work orders each."
    assert complete.only_how_many("Which trade is busiest?", said, steps) == ""
    assert complete.only_how_many("Which rooms had one?", "7 work orders were raised.", steps)


@pytest.mark.parametrize(
    "asked, about",
    [
        (
            "Is the fire alarm test on 2026-07-25 at 22:31 within the required interval?",
            "fire alarm",
        ),
        ("Are the emergency lighting checks up to date?", "emergency lighting"),
        ("Is the last lift inspection overdue?", "lift"),
        ("Is the fire alarm test noisy?", ""),
        ("Is that within the time it should be?", ""),
    ],
)
def test_whether_a_test_is_in_time_is_read_from_its_due_day(asked, about):
    got = fa._is_it_in_time("Is that within the time it should be?", asked)
    assert (got[0][1]["about"] if got else "") == about


@pytest.mark.parametrize(
    "said, left",
    [
        (
            "The quietest offices, all below 50 dB(A), are RM101 and RM104.",
            "The quietest offices are RM101 and RM104.",
        ),
        (
            "You could move to an office with noise levels below **50\u202fdB**: RM101 or RM104.",
            "You could move to an office: RM101 or RM104.",
        ),
        ("RM101 is quiet (under 50 dB). RM104 is as well.", "RM101 is quiet. RM104 is as well."),
        ("The noise in RM101 is below 50 dB.", ""),
        ("RM101 reads 50 dB.", ""),
    ],
)
def test_a_limit_nobody_set_goes_and_the_answer_stays(said, left):
    """BUG-2433: an answer that named the right rooms was thrown away for "below 50 dB"."""
    assert sa.without_a_limit_of_its_own(said, ["50"]) == left


@pytest.mark.parametrize(
    "said, unbound",
    [
        ("Floor 2\u202f425.95\u202fppm, floor 1\u202f420.94\u202fppm.", 0),
        ("Floor **2**\u202f425.95\u202fppm.", 0),
        ("RM101\u202f425.95 ppm.", 0),
        ("RM101\u202f999.95 ppm.", 1),
        ("The building used 45\u202f288\u202fkWh.", 0),
        ("The building used 45\u202f289\u202fkWh.", 1),
        ("The building used 1\u202f045\u202f288\u202fkWh.", 1),
    ],
)
def test_a_floors_number_and_its_reading_are_two_figures(said, unbound):
    """BUG-2434: "floor 2 425.95 ppm" was read as 2,425.95 ppm and refused."""
    floors = [{"floor": "floor 2", "value": 425.95}, {"floor": "floor 1", "value": 420.94}]
    steps = [_step("rank_places", result={"floors": floors, "used_kwh": 45288})]
    got = sa.bind(said, steps, "Compare the first and second floors")
    assert got["checked"] and got["unbound_figures"] == unbound, got["unbound"]


def test_nobody_is_named_first_aider_by_reasoning():
    """BUG-2431: "the first aiders are therefore the staff on duty at reception"."""
    said = (
        "There is no rota recorded for first aid. First aid is available at reception. The first "
        "aiders are therefore the staff on duty at reception."
    )
    left = complete.without_a_who_nobody_recorded("Who are the first aiders?", said)
    assert left.endswith("available at reception.") and "therefore" not in left
    assert complete.without_a_who_nobody_recorded("Where is first aid?", said) == said
    named = "The first aider is J. Example, and so the person to call is J. Example."
    assert complete.without_a_who_nobody_recorded("Who is the first aider?", named) == named


def test_what_else_is_late_is_not_asked_of_the_subject_before():
    """BUG-2427: looked up for fire alone, "there are two overdue items in the register"."""
    before = [{"tool": "query_records", "arguments": {"register": "Compliance check"}}]
    assert fa.lookups_known("What else is late?", before) == [("what_is_due", {"days_ahead": 7})]


def test_weekends_are_set_beside_working_days():
    """BUG-2428: a Saturday, a Sunday and a Friday were looked up one by one."""
    before = [
        {"tool": "read_period", "arguments": {"place": "the building", "quantity": "electricity"}}
    ]
    for asked in (
        "Is the weekend lower than a working day?",
        "Do we use less at weekends than on weekdays?",
    ):
        got = fa.lookups_known(asked, before)
        assert [(t, a["days"]) for t, a in got] == [
            ("what_is_usual", "weekends"), ("what_is_usual", "weekdays"),
        ]  # fmt: skip
        assert {a["quantity"] for _, a in got} == {"electricity"}
    assert not fa._weekends_beside_working_days(
        "Was last weekend lower than a working day?", before
    )
    assert not fa._weekends_beside_working_days("Is the weekend lower than a working day?", [])


@pytest.mark.parametrize(
    "asked, is_open",
    [
        ("Compare the first and second floors for me", True),
        ("How do the floors compare?", True),
        ("What's the difference between floor 1 and floor 2?", True),
        ("Compare the temperature on the first and second floors", False),
        ("Compare the energy use of the floors", False),
    ],
)
def test_floors_compared_with_no_quantity_named_are_compared_on_what_is_measured(asked, is_open):
    got = fa._floors_with_no_quantity(asked)
    assert bool(got) is is_open
    assert all(t == "rank_places" and a["of"] == "floors" for t, a in got)


@pytest.mark.parametrize(
    "asked, of_nothing",
    [
        ("How long would it take me to get from the entrance to the top floor?", True),
        ("Is it possible to book a room for ten people?", True),
        ("How long would it take me to get there?", False),
        ("How long would it take to fix?", False),
        ("Is it safe to use?", False),
        ("Is it open?", False),
    ],
)
def test_an_it_that_stands_for_nothing_is_not_given_a_room(asked, of_nothing):
    """BUG-2429: "'1.14' does not exist in this building", of a walk to the top floor."""
    from orchestrator.services.context_switch import says_it_of_nothing

    assert says_it_of_nothing(asked) is of_nothing


def test_the_rows_that_are_not_shown_are_not_read_as_an_earlier_count():
    """ "And 84 more" of 90 was told as the 84 raised in the four weeks before."""
    gap = {"in_as_long_a_time_before": {"not_recorded": "the logs hold nothing for that time"}}
    steps = [_step("what_changed", result=gap)]
    said = complete.judged_without_a_reading(
        "There is a clear rise in upkeep.\n- **Work\u2011orders**: 90 were raised, up from the 84 raised "
        "in the preceding four weeks.",
        steps,
    )
    assert "cannot be told" in said


def test_a_gap_in_the_logs_is_not_told_as_nought():
    gap = {"from": "2026-10-31 05:44", "to": "2026-11-28 23:59", "not_recorded": "a gap"}
    steps = [_step("what_changed", result={"in_as_long_a_time_before": gap})]
    told = (
        "- **Work\u2011order activity**: In the last four weeks 90 work orders were raised, compared with "
        "**0** raised in the preceding four\u2011week period (2026\u201110\u201131\u202fto\u202f2026\u201111\u201129).  \n"
        "- CO2 is 3 ppm lower, compared with no change last month."
    )
    said = complete.without_a_count_nobody_kept(told, steps)
    assert "**0**" not in said and "90 work orders were raised; nothing is on record for" in said
    assert "2026-10-31 to 2026-11-28" in said and said.endswith(
        "compared with no change last month."
    )
    counted = "90 work orders were raised, compared with 84 before."
    assert complete.without_a_count_nobody_kept(counted, steps) == counted
    assert complete.without_a_count_nobody_kept(told, []) == told
