"""A short follow-up is said in full before anything is looked up for it.

On three sets of conversations nobody had prepared for, under half of the turns were good, and
most of the bad ones were follow-ups the tool loop read without what they go on from. No test
here depends on which building is active.
"""

import asyncio
from datetime import date, datetime

import pytest

from orchestrator.services.agent import closures, first_attempt, in_full, question_notes
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.context_switch import place_of
from orchestrator.services.semantic_router import SemanticRouter
from shared.config import Settings
from tests.test_agent_closures import NOW, box

pytestmark = pytest.mark.unit

BEFORE = [
    {"role": "user", "content": "the ladies' toilet on the second floor is out of order again"},
    {"role": "assistant", "content": "Logged as REP-1. Location: floor 2, near Room 2.05."},
]


@pytest.fixture
def on(monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FOLLOW_UPS_IN_FULL", True, raising=False)


def read(question, says, history=BEFORE):
    asked = []

    async def generate(prompt):
        asked.append(prompt)
        return says

    return asyncio.run(in_full.read(question, history, generate)), asked


# --- what is read, and what is not --------------------------------------------------------------


def test_it_is_off_unless_it_is_switched_on(monkeypatch):
    from shared.config import settings

    assert Settings.model_fields["AGENT_FOLLOW_UPS_IN_FULL"].default is False
    monkeypatch.setattr(settings, "AGENT_FOLLOW_UPS_IN_FULL", False, raising=False)
    assert read("is there another one close by", "Is there another toilet close by?") == ("", [])


@pytest.mark.parametrize(
    "question, goes_on",
    [
        ("who do I call if I get stuck?", True),
        ("ok and is there a socket or a table near a window for me", True),
        ("what about the rooms that face the street in the afternoon sun", True),
        ("Which rooms on the third floor have both a sensor for CO2 and for light?", False),
    ],
)
def test_which_messages_go_on_from_the_turn_before(question, goes_on):
    assert in_full.leans(question, BEFORE) is goes_on


def test_a_follow_up_is_said_with_what_it_goes_on_from(on):
    full, asked = read(
        "is there another one close by", "Is there another ladies\u2019 toilet near?"
    )
    assert full == "Is there another ladies' toilet near?"
    assert "second floor is out of order" in asked[0] and "Logged as REP-1" in asked[0]
    assert full in in_full.in_words(full) and in_full.in_words("") == ""


@pytest.mark.parametrize(
    "question,history",
    [
        ("Which rooms on the third floor have both a sensor for CO2 and for light?", BEFORE),
        ("is there another one close by", []),
        ("thanks!", BEFORE),
        ("how do you know that?", BEFORE),
    ],
)
def test_what_stands_by_itself_costs_no_call(on, question, history):
    assert read(question, "anything", history) == ("", [])


@pytest.mark.parametrize(
    "says",
    [
        "",
        "is there another one close by?",  # nothing gained
        "Is there another toilet near Room 7.31?",  # a room nobody named
        "Is there one close by, as of 2023?",
        "There is one on floor 1. " * 30,
    ],
)
def test_a_reading_that_says_more_than_was_said_is_not_used(on, says):
    assert read("is there another one close by", says)[0] == ""


def test_the_room_a_person_names_is_never_changed(on):
    assert read("what about 2.05 then", "Is Room 2 out of order?")[0] == ""
    assert read("what about 2.05 then", "Is Room\u202f2.05 out of order?")[0]


def test_a_failure_leaves_the_words_as_typed(on):
    async def broken(prompt):
        raise RuntimeError("gateway")

    assert asyncio.run(in_full.read("is there another one", BEFORE, broken)) == ""


# --- what is done with it -----------------------------------------------------------------------


def test_the_loop_is_given_the_words_in_full(on, monkeypatch):
    from types import SimpleNamespace as M

    seen = {}

    async def run(question, bus, why, **kw):
        seen.update(kw, question=question)
        return {"accepted": False}

    async def said_in_full(question, history):
        return "What needs doing this week on floor 2?"

    monkeypatch.setattr(first_attempt.second_attempt, "run", run)
    monkeypatch.setattr(in_full, "read", said_in_full)
    turns = [M(role=t["role"], content=t["content"]) for t in BEFORE]
    turns.append(M(role="user", content="and what needs doing there"))
    asyncio.run(first_attempt._attempt("and what needs doing there", {}, turns, "test"))
    assert seen["question"] == "and what needs doing there"
    assert seen["full"] == "What needs doing this week on floor 2?"
    assert seen["full"] in seen["context"]
    # The lookups known from its shape are those of the words in full.
    assert seen["begin_with"] == first_attempt.lookups_known(seen["full"], [])


def test_the_loops_own_conversation_stays_with_the_loop(on, monkeypatch):
    earlier = {first_attempt.EARLIER_KEY: [{"tool": "find_places", "arguments": {"text": "CO2"}}]}
    goes_on = first_attempt._goes_on_from_its_answer
    assert goes_on("recommend", "can I trust them for a study then?", earlier)
    assert goes_on("maintenance", "anything broken that would explain it", earlier)
    assert not goes_on("maintenance", "it is broken again", earlier)  # reported, not asked
    assert not goes_on("recommend", "can I trust them for a study then?", {})
    assert not goes_on("trend", "will it be warmer there tomorrow", earlier)
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FOLLOW_UPS_IN_FULL", False, raising=False)
    assert not goes_on("recommend", "can I trust them for a study then?", earlier)


def test_a_follow_up_read_as_a_lane_without_a_node_stays_with_the_loop(on, monkeypatch):
    from orchestrator.intents import registry

    own = registry.IntentDefinition(name="den_booking", description="", pipeline_group="standalone")
    monkeypatch.setattr(
        registry, "get_intent_registry", lambda *_: registry.IntentRegistry(intents=[own])
    )
    earlier = {first_attempt.EARLIER_KEY: [{"tool": "find_rooms", "arguments": {"seats": 6}}]}
    goes_on = first_attempt._goes_on_from_its_answer
    assert goes_on("den_booking", "one with a screen if possible", earlier)
    assert not goes_on("den_booking", "book it for me", earlier)  # an order
    assert not goes_on("visualization", "one with a screen if possible", earlier)


def test_a_question_without_is_there_reports_nothing():
    asks = SemanticRouter.is_information_question
    assert asks("anything broken that would explain it") and asks("and any leaks today")
    assert not asks("any chance you could fix the tap")
    assert not asks("anyone free to look at the broken door")
    assert not asks("the tap in 2.05 is broken")


def test_an_adverb_is_no_room():
    assert place_of("How loud does the room usually get?") is None
    assert place_of("How loud does room 2.05 usually get?") == "loc:2.05"


# --- how the figure is judged -------------------------------------------------------------------


def test_going_up_is_judged_by_the_time_before():
    month = {"tool": "read_period", "arguments": {
        "place": "the building", "quantity": "water", "start": "2026-07-01 00:00",
        "end": "2026-07-31 23:59"}}  # fmt: skip
    for said in ("is that going up", "Has it gone down?", "is it getting worse"):
        assert [t for t, _ in first_attempt.lookups_known(said, [month])] == [
            "read_period",
            "compare",
        ]
    assert not first_attempt._asks_to_judge_it("is that going to be repaired", [month])


def test_the_first_of_an_order_is_judged_by_its_name():
    order = {"tool": "rank_places", "arguments": {
        "quantity": "temperature", "start": "2026-08-10 00:00", "end": "2026-08-12 09:00"}}  # fmt: skip
    known = first_attempt.lookups_known(
        "is that unusual for there", [order], "Is the temperature on floor 1 unusual?"
    )
    assert known[1][0] == "compare_with_usual" and known[1][1]["place"] == "floor 1"
    assert len(first_attempt.lookups_known("is that unusual for there", [order])) == 1


# --- first lookups ------------------------------------------------------------------------------


def test_what_a_metered_supply_cost_is_read_from_the_meter_too():
    meter, lines = first_attempt.lookups_known("What did we spend on energy last month?", [])
    assert lines == ("query_records", {"register": "Cost line", "where": {"name": "electricity"}})
    assert meter[0] == "read_period" and meter[1]["quantity"] == "electricity"
    assert meter[1]["start"][8:10] == "01"
    assert len(first_attempt.lookups_known("What did we spend on cleaning last month?", [])) == 1


def test_an_order_to_open_something_does_not_ask_the_hours():
    opens = first_attempt._IS_IT_OPEN_RE.search
    assert not opens("can you open the vents") and not opens("could you close it")
    assert opens("what time do you open") and opens("are you open on Saturday?")


# --- registers ----------------------------------------------------------------------------------


def _log():
    def one(n, state, begun):
        fields = {"recordStatus": state, "effectiveFrom": begun}
        return reg.Record(f"x#{n}", "Incident", f"INC-{n}", fields)

    rows = [one(n, "closed", f"2026-0{n}-11") for n in range(1, 6)]
    rows += [one(6, "open", "2026-06-02"), one(7, "monitoring", "2026-06-30")]
    book = reg.Registers()
    book.rows = {"Incident": rows}
    return book


def test_a_register_the_search_lands_in_is_shown_whole():
    glance = _log().at_a_glance("Incident")
    assert glance["rows_in_all"] == 7
    assert [r["name"] for r in glance["not_finished"]] == ["INC-6", "INC-7"]
    assert glance["dates"] == "effectiveFrom from 2026-01-11 to 2026-06-30"
    assert [r["name"] for r in glance["newest"]] == ["INC-7", "INC-6", "INC-5", "INC-4"]


def test_a_question_about_a_day_gone_by_is_given_the_rows_of_that_day():
    """Asked what else was in alarm on 9 July, the eight alarms open now were named: they began
    in September, and the list of them held no date (BUG-1478)."""

    def one(n, state, begun, over=""):
        fields = {"recordStatus": state, "effectiveFrom": begun, "effectiveTo": over}
        return reg.Record(f"x#{n}", "Alarm", f"ALM-{n}", {k: v for k, v in fields.items() if v})

    book = reg.Registers()
    book.rows = {"Alarm": [
        one(1, "resolved", "2026-07-08T22:00:00", "2026-07-09T03:00:00"),
        one(2, "resolved", "2026-07-09T15:33:00", "2026-07-09T16:00:00"),
        one(3, "resolved", "2026-07-13T15:53:00", "2026-07-13T23:27:00"),
        one(4, "open", "2026-07-02T09:00:00"), one(5, "open", "2026-09-17T13:28:00"),
    ]}  # fmt: skip
    glance = book.at_a_glance("Alarm", "2026-07-09")
    assert next(iter(glance)) == "on_that_day"
    assert [r["id"] for r in glance["on_that_day"]["rows"]] == ["2", "1", "4"]
    assert glance["on_that_day"]["rows"][2]["to"] == "not ended"
    assert [r["since"] for r in glance["not_finished"]] == ["2026-07-02", "2026-09-17"]
    assert "on_that_day" not in book.at_a_glance("Alarm")


@pytest.mark.parametrize(
    "said, day",
    [
        ("What was in alarm when the damper failed on 9 July?", "2026-07-09"),
        ("Was the lift broken yesterday?", "2026-08-11"),
        ("What is due on 5 August?", ""),  # nothing in it speaks of the past
        ("What was in alarm in July?", ""),  # a month is no day
        ("What alarms are there now?", ""),
    ],
)
def test_the_day_gone_by_that_a_question_names(said, day):
    assert box(said)._day_gone_by() == day


def test_the_age_of_a_row_is_worked_out():
    row = reg.Record("x#1", "Warranty", "W1", {"effectiveFrom": "2024-12-29", "kind": "parts",
                                               "effectiveTo": "2026-12-29"})  # fmt: skip
    assert reg.ages_of(row, "2026-12-26 10:00") == {"effectiveFrom": "2 years ago"}
    assert reg.ages_of(row, "2025-01-20") == {"effectiveFrom": "22 days ago"}


def test_an_empty_period_gives_the_last_rows_before_it():
    got = asyncio.run(box("Any permits recently?").call(
        "query_records", {"register": "Permit", "date_from": "2026-10-01", "date_to": "2026-10-31"}
    ))  # fmt: skip
    assert got["status"] == tb.NOTHING_MATCHED
    assert got["the_newest_there_are"][0]["id"] == "P3"


# --- places and quantities ----------------------------------------------------------------------


def test_a_number_no_room_has_brings_the_nearest_ones():
    names = ["Room 3.46", "Room 3.48 (Lab)", "Room 13.47", "Room 3.4", "Room 3.61"]
    assert tb._numbered_near("3.47", names) == ["Room 3.46", "Room 3.48 (Lab)"]
    assert tb._numbered_near("the atrium", names) == []
    got = asyncio.run(box().call("read_now", {"place": "Room 7.32", "quantity": "CO2"}))
    assert got["status"] == tb.NOT_FOUND
    assert got["rooms_with_the_nearest_numbers"] == ["Room 7.31"]


@pytest.mark.parametrize(
    "question,floors",
    [
        ("which floor was coldest", True),
        ("What level uses the most water?", True),
        ("which room on which floor is warmest", False),
        ("which floor is it on", False),
        ("how warm is floor 3", False),
    ],
)
def test_which_floor_ranks_floors(question, floors):
    assert bool(tb._ASKS_WHICH_FLOOR_RE.search(question)) is floors


def test_a_figure_is_not_given_as_more_than_the_sensors_measure(monkeypatch):
    """ "36 % of the waste is recycled", of how full the bins are."""
    from types import SimpleNamespace as Spec

    held = box()

    async def specs(quantity):
        return [Spec(name="waste_fill", label="waste fill level")]

    monkeypatch.setattr(held, "_specs", specs)
    more = asyncio.run(held._more_than_is_measured("waste recycled"))
    assert more["read_was"] == "waste fill" and "waste recycled" in more["not_measured"]
    assert asyncio.run(held._more_than_is_measured("waste fill level")) == {}
    assert asyncio.run(held._more_than_is_measured("average waste level")) == {}
    assert asyncio.run(held._more_than_is_measured("rubbish")) == {}  # another word for it


# --- a weekday in a closure ---------------------------------------------------------------------


def test_a_weekday_inside_a_closure_is_the_first_one_after_it():
    """Closed from Tuesday 11 to Monday 17 August; asked on Wednesday 12."""
    said = asyncio.run(closures.said(box(), question="I need a room on a Friday afternoon"))
    assert "2026-08-14, is inside the closure" in said and "2026-08-21" in said
    for other in ("I need a room", "Is it quiet on Fridays?", "Was it busy on Friday?"):
        assert "first Friday after" not in asyncio.run(closures.said(box(), question=other))
    assert "first Tuesday" not in asyncio.run(closures.said(box(), question="a room on Tuesday"))


def test_the_weekdays_to_come():
    day = datetime(2026, 8, 12, 9, 0)  # a Wednesday
    to_come = question_notes.weekdays_to_come("Tuesday or Wednesday", day)
    assert [(n, f"{d:%m-%d}") for n, d in to_come] == [("Tuesday", "08-18"), ("Wednesday", "08-19")]
    assert NOW.year == 2026


def test_a_floor_said_in_words_may_be_written_as_a_number():
    history = [
        {"role": "user", "content": "the toilet on the second floor is out of order"},
        {"role": "assistant", "content": "Thank you, that has been reported."},
    ]
    said = "Is there another toilet close to the one on floor 2?"
    assert in_full.usable("is there another one close by", said, history) == said
    other = "Is there another toilet close to the one on floor 4?"
    assert in_full.usable("is there another one close by", other, history) == ""


def test_a_number_the_person_gave_may_be_written_as_a_word():
    history = [{"role": "user", "content": "which rooms are free"}]
    said = "Which rooms on the third floor are free?"
    assert in_full.usable("and on 3", said, history) == said


# --- the period of the question before -----------------------------------------------------------


def _hour(start="2026-09-08T10:00", end="2026-09-08T11:00"):
    given = {"place": "Room 7.31", "quantity": "CO2", "start": start, "end": end}
    return [{"tool": "read_period", "arguments": given}]


def test_a_short_follow_up_is_about_the_period_of_the_question_before_it():
    """An hour of September was followed by the light level of the night it was asked in."""
    full = "What was the light level in Room 7.31?"
    said = first_attempt.the_same_period("And the light level there?", full, _hour())
    assert "2026-09-08T10:00 to 2026-09-08T11:00" in said and "same period" in said


@pytest.mark.parametrize(
    "question, full",
    [
        ("And now?", "What is the CO2 in Room 7.31 now?"),
        ("Is it free?", "Is Room 7.31 free?"),
        ("And yesterday?", "What was the CO2 in Room 7.31 yesterday?"),
        ("What's the light there?", "What is the light level in Room 7.31?"),
        ("And the light level there?", ""),
    ],
)
def test_a_follow_up_with_a_time_of_its_own_is_not(question, full):
    assert first_attempt.the_same_period(question, full, _hour()) == ""


def test_two_periods_before_leave_it_open():
    two = [*_hour(), *_hour("2026-09-01T10:00", "2026-09-01T11:00")]
    full = "What was the light level in Room 7.31?"
    assert first_attempt.the_same_period("And the light level?", full, two) == ""


@pytest.mark.parametrize(
    "before, question, full, said",
    [
        (
            "Give me the average lighting level for Room 2.15 on 2026-08-09, 10:00 am to 11:00 am.",
            "Wrong room, it's Room 2.14 I need.",
            "Give me the average lighting level for Room 2.14.",
            "Give me the average lighting level for Room 2.14, on 2026-08-09, 10:00 am to 11:00 am?",
        ),
        (
            "Which rooms are free on floor 2 between 14:00 and 16:00 tomorrow?",
            "I meant floor 3",
            "Which rooms are free on floor 3?",
            "Which rooms are free on floor 3, between 14:00 and 16:00 tomorrow?",
        ),
        ("How warm is Room 2.15?", "Not that room, 2.14", "How warm is Room 2.14?", None),
        ("How warm was Room 2.15 last night?", "I meant yesterday", "How warm was it?", None),
        # Only a question put right keeps the time by itself; the model says the others in full.
        ("How warm was Room 2.15 last night?", "And the peak?", "What was the peak?", None),
    ],
)
def test_a_question_put_right_keeps_the_time_it_was_asked_of(before, question, full, said):
    history = [{"role": "user", "content": before}, {"role": "assistant", "content": "21 °C."}]
    assert in_full.with_its_period(question, full, history) == (said or full)


# --- "the same comparison" is of the question it repeats -----------------------------------------
_TWO_BEFORE = [
    {"role": "user", "content": "How much power did we use overnight last week compared with the daytime?"},
    {"role": "assistant", "content": "4,863 kWh overnight and 11,335 kWh in the day."},
    {"role": "user", "content": "Which floor is worst at night?"},
    {"role": "assistant", "content": "Floor 5."},
]  # fmt: skip


@pytest.mark.parametrize(
    "question, says, full",
    [
        ("Same comparison for the week before", "Same comparison for the week before last week.",
         "How much power did we use overnight the week before last week compared with the daytime?"),
        ("Can I have the same figures for October?", "Can I have the same figures for October?",
         "How much power did we use overnight in October compared with the daytime?"),
        ("Same thing for floor 3", "Which floor 3 rooms are worst at night?",
         "Which floor 3 rooms are worst at night?"),
        ("Same comparison for the month before", "Same comparison for the month before", ""),
    ],
)  # fmt: skip
def test_the_same_again_is_the_question_it_repeats(on, question, says, full):
    assert read(question, says, _TWO_BEFORE)[0] == full


def test_a_month_by_name_is_a_period():
    from orchestrator.services.agent import why_so

    now = datetime(2026, 12, 27, 13, 30)
    assert why_so.period_of("How much electricity in October?", now) == {
        "start": "2026-10-01 00:00", "end": "2026-10-31 23:59"}  # fmt: skip
    assert why_so.period_of("What changed since October?", now) == {}
    assert why_so.period_of("How warm was it the day before yesterday?", now)["start"][:10] == (
        "2026-12-25"
    )


def test_what_about_x_is_the_question_before_it_asked_of_x(monkeypatch):
    """ "What about the emergency exits?", after locks, was answered with where an exit is."""
    monkeypatch.setattr(in_full, "on", lambda: True)
    prompts = []

    async def model(prompt):
        prompts.append(prompt)
        first = len(prompts) == 1
        return "What about the exits?" if first else "Can the exits be locked from one place?"

    before = [
        {"role": "user", "content": "Can the doors be locked from one place?"},
        {"role": "assistant", "content": "Yes, from the desk."},
    ]
    got = asyncio.run(in_full.read("And what about the exits?", before, model))
    assert got == "Can the exits be locked from one place?"
    assert len(prompts) == 2 and "in place of what it was about" in prompts[1]
    prompts.clear()
    asyncio.run(in_full.read("Which exits are there?", before, model))
    assert len(prompts) == 1  # another form is asked once


# --- "that week" ----------------------------------------------------------------------------------

_ON_THE_16TH = [
    {"role": "user", "content": "How warm was room 2.02 on 16 December 2026 at 2 pm?"},
    {"role": "assistant", "content": "24.8 °C at 2026‑12‑16 14:00."},
    {"role": "user", "content": "And the day before?"},
    {"role": "assistant", "content": "25.0 °C at 2026‑12‑15 14:00."},
]
_WEEK_OF_IT = "from Monday 14 December 2026 to Sunday 20 December 2026"
_TODAY = date(2026, 12, 30)


@pytest.mark.parametrize(
    "question, says, full",
    [
        ("Show me a chart of its temperature that whole week",
         "Show me a chart of room 2.02's temperature for that whole week.",
         f"Show me a chart of room 2.02's temperature {_WEEK_OF_IT}."),
        # Not read by the model: the words as typed, with the dates.
        ("How warm was it that week?", "", f"How warm was it {_WEEK_OF_IT}?"),
        ("And over that month?", "How warm was room 2.02 over that month?",
         "How warm was room 2.02 in December 2026?"),
        # The model has said which week, or another one is meant.
        ("Show me that week", "Show me the week of 14 December", "Show me the week of 14 December"),
        ("and the week after that week before?", "and that week before?", "and that week before?"),
        ("How warm was it last week?", "How warm was room 2.02 last week?",
         "How warm was room 2.02 last week?"),
    ],
)  # fmt: skip
def test_that_week_is_the_one_the_conversation_is_about(question, says, full):
    """It was drawn of the last seven days."""
    assert in_full.that_span(question, says, _ON_THE_16TH, _TODAY) == full


def test_what_the_person_named_comes_before_what_the_answer_did():
    asked = {"role": "user", "content": "Which day in the week of 2 Nov was the busiest?"}
    said = {"role": "assistant", "content": "Tuesday 3 November; the quietest since 20 October."}
    full = in_full.that_span("How warm was it that week?", "", [asked, said], _TODAY)
    assert full == "How warm was it from Monday 2 November 2026 to Sunday 8 November 2026?"
    # Days of two weeks, and nothing to choose by.
    alone = [{"role": "user", "content": "Which day was the busiest?"}, said]
    assert in_full.that_span("How warm was it that week?", "", alone, _TODAY) == ""


def test_a_day_without_a_year_is_the_nearest_one():
    assert in_full._days_in("on 2 January", _TODAY) == [date(2027, 1, 2)]
    assert in_full._days_in("Nov 3rd and 2026-12-01", _TODAY) == [
        date(2026, 11, 3),
        date(2026, 12, 1),
    ]
    assert in_full._days_in("31 June, room 2.12, 3 maybe 4", _TODAY) == []


@pytest.mark.parametrize(
    "question, told",
    [
        ("How warm was it from Monday 14 December 2026 to Sunday 20 December 2026?", ()),
        ("Was it open on Tuesday the 8th?", ()),
        ("What was on Friday, December 11?", ()),
        ("What happened on Friday 11 December 2026 and on Saturday?", ("Saturday",)),
        ("Is it open Monday at 9?", ("Monday",)),
        ("Is it open on Monday, 9 am?", ("Monday",)),
    ],
)
def test_a_weekday_with_its_date_is_not_said_to_be_the_nearest_one(question, told):
    """Told that the Monday before today was the 28th, the model looked up the week of the 28th."""
    note = question_notes.dates_named(question, datetime(2026, 12, 30, 6, 30))
    assert [day for day in ("Monday", "Tuesday", "Friday", "Saturday", "Sunday")
            if f"the {day} before today" in note] == list(told)  # fmt: skip


def _said(*turns):
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(turns)
    ]


@pytest.mark.parametrize(
    "question, last_kept",
    [
        ("what about last week?", "and upstairs?"),
        ("And what about yesterday?", "and upstairs?"),
        ("what about room 2.53?", "why is that?"),  # another place, and not another time
        ("who told you that?", "why is that?"),
    ],
)
def test_another_time_is_asked_of_the_question_and_not_of_the_reason(question, last_kept):
    """'What about last week?' after 'why is that?' became 'why was that upstairs last week?'."""
    before = _said(
        "Do you know how many people are in the meeting room?",
        "Which meeting room do you mean?",
        "and upstairs?",
        "Which meeting room do you mean?",
        "why is that?",
        "There are 18 of them.",
    )
    kept = in_full.of_another_time(question, before)
    assert [t["content"] for t in kept if t["role"] == "user"][-1] == last_kept


def test_a_reason_asked_first_is_all_there_is_to_go_on_from():
    before = _said("why is it so warm?", "The heating runs early.")
    assert in_full.of_another_time("what about last week?", before) == before
