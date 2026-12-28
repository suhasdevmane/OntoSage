"""The tool loop asked before the lane: when, what it is given, and that off changes nothing.

Plan of 24 December 2026, v3, step S5. The model and the tools are scripted, as in
``test_second_attempt``; the claim binder is the real one.
"""

import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import toolbox as tb
from orchestrator.workflow._orchestrator import WorkflowOrchestrator, _clear_stale_lane_results
from tests.test_second_attempt import READINGS, Model, Tools, call

pytestmark = pytest.mark.unit

ASKED = "What was the average temperature in Room 7.31 on 11 August 2026 from 9am to 12pm?"
ARGS = {
    "place": "Room 7.31",
    "quantity": "temperature",
    "start": "2026-08-11T09:00",
    "end": "2026-08-11T12:00",
}
FOUND = "Room 7.31 averaged 22.61 °C from 9 am to 12 pm on 11 August 2026."


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"sensor_data", "analytics", "discovery"}))


def said(role, content):
    return SimpleNamespace(role=role, content=content)


def test_the_loop_looks_before_the_reading_asks_back(on):
    """ "What should I worry about first?" was asked back about after 35 s, with nothing read."""
    asks = {"dialogue_response": "Could you say which area?"}
    question = "ok what should I worry about first today"
    assert fa.wanted("clarification", "response", question, dict(asks))[0] is False
    bus = {**asks, fa.ASKED_BACK_KEY: True}
    assert fa.wanted("clarification", "response", question, bus)[0] is True
    # The question back stays, for when the lookups give no answer; the mark is of one turn.
    assert bus["dialogue_response"] == asks["dialogue_response"]
    fa.start_turn(bus)
    assert fa.ASKED_BACK_KEY not in bus


def test_what_to_worry_about_first_is_read_from_what_is_wrong_and_due():
    for said_so in ("What should I worry about first?", "which jobs should we check first"):
        assert [t for t, _ in fa.lookups_known(said_so, [])] == ["what_is_due", "what_is_wrong_now"]


def test_one_picked_out_of_a_list_is_no_order_for_an_alert(on):
    held = [{"tool": "what_is_wrong_now", "arguments": {}}]
    bus = {fa.EARLIER_KEY: held}
    assert fa.wanted("alert", "alert", "tell me more about the second one", dict(bus))[0] is True
    assert (
        fa.wanted("alert", "alert", "tell me when the second one is fixed", dict(bus))[0] is False
    )
    assert fa.lookups_known("tell me more about the second one", held) == [
        ("what_is_wrong_now", {})
    ]


@pytest.mark.parametrize(
    "question, earlier, known",
    [
        (
            "how often is it sampled",
            [{"tool": "read_now", "arguments": {"place": "Room 5.01", "quantity": "co2"}}],
            [("what_is_measured", {"about": "co2"})],
        ),
        ("how often is it sampled", [], [("what_is_measured", {})]),
        (
            "I need CO2 data for a paper. What have you got?",
            [],
            [("what_is_measured", {"about": "CO2"})],
        ),
    ],
)
def test_what_data_there_is_is_looked_up_by_what_it_measures(question, earlier, known):
    assert fa.lookups_known(question, earlier) == known


LIST = """The most urgent items are:
- **Circuit breaker trip**, Floor 3 (high, since 2026-09-16).
  - It has not been acknowledged.
- **Frost protection trip**, Air Handling Unit, Floor 4 (high).

Next, the outages:
- **Lift 1** has tripped."""


@pytest.mark.parametrize(
    "question, item",
    [
        ("tell me more about the second one", "Frost protection trip"),
        ("what about the last one?", "Lift 1 has tripped"),
        ("and number 1?", "Circuit breaker trip"),
        ("tell me more about the fifth one", ""),
        ("which of them is worst?", ""),
    ],
)
def test_the_second_one_is_the_second_of_the_list(question, item):
    """It was read as the second lookup, whose whole result was read out."""
    note = fa.the_one_picked(question, LIST)
    assert (item in note and "that one alone" in note) if item else note == ""


def test_it_after_a_list_of_the_loops_own_is_left_to_the_loop(on):
    """ "Who is responsible for it?" was asked back as one of the four rooms the list named."""
    bus = {fa.EARLIER_KEY: [{"tool": "what_is_wrong_now", "arguments": {}}]}
    assert fa.may_tell_what_it_is(bus, "who is responsible for it?")
    assert fa.may_tell_what_it_is(bus, "has it happened before?")
    assert not fa.may_tell_what_it_is(bus, "how warm is it there?")
    assert not fa.may_tell_what_it_is(bus, "is it noisy?")
    assert not fa.may_tell_what_it_is({}, "who is responsible for it?")


def test_gaps_are_looked_for_in_what_was_just_read():
    held = [{"tool": "what_is_measured", "arguments": {"about": "CO2"}}]
    [(tool, asked)] = fa.lookups_known("are there any gaps?", held)
    assert tool == "read_over_time" and asked["quantity"] == "CO2" and asked["every"] == "day"
    assert asked["place"] == "the building"
    assert fa.lookups_known("are there any gaps?", []) == []


def test_whether_one_can_walk_in_rests_on_the_closures_and_the_hours():
    for question in ("can I just walk in?", "Can visitors go straight in on a Sunday?"):
        found = fa.lookups_known(question, [])
        assert found[0] == ("query_records", {"register": "Closure period"}), question
    assert fa.lookups_known("can I get in touch with someone?", []) == []


def turn(text=ASKED, earlier=(), **bus):
    return SimpleNamespace(
        user_message=text,
        messages=[*earlier, said("user", text)],
        intermediate_results=bus,
        current_intent="sensor_data",
        conversation_id="c-1",
    )


def ask(bus, *script, question=ASKED, messages=(), result=READINGS):
    kwargs = {
        "toolbox": Tools(read_period=result),
        "generate": Model(*script),
        "deadline_s": 300.0,
        "now_local": "2026-08-12 10:00 (Wednesday)",
    }
    return asyncio.run(fa.run(question, bus, messages, "asked before the lane", **kwargs))


# ------------------------------------------------------------------ when it is asked


def test_off_is_the_default_and_then_nothing_is_asked_first(monkeypatch):
    from shared.config import Settings, settings

    assert Settings.model_fields["AGENT_FIRST_ENABLED"].default is False
    monkeypatch.setattr(settings, "AGENT_FIRST_ENABLED", False)  # whatever this machine's .env says
    assert fa.wanted("sensor_data", "sparql", ASKED, {})[0] is False


def test_a_lookup_lane_is_asked_first_and_another_lane_is_not(on):
    assert fa.wanted("sensor_data", "sparql", ASKED, {})[0]
    assert fa.wanted("discovery", "response", "which sensors are in Room 7.31?", {})[0]
    # The dialogue step writes a discovery question's sensor count before the loop is asked.
    counted = {"dialogue_response": "The building has 280 CO2 sensors."}
    out_of_range = "do you have any CO2 meters that are out of normal range?"
    assert fa.wanted("discovery", "response", out_of_range, counted)[0]
    assert not fa.wanted("sensor_data", "sparql", out_of_range, counted)[0]
    refused = {**counted, "referent_refusal_result": {"text": "no such room"}}
    assert not fa.wanted("discovery", "response", out_of_range, refused)[0]


@pytest.mark.parametrize(
    "question, first",
    [
        # A topic speaks of the terrace; the model has no room of that name.
        ("Is the air quality okay to take a break in the terrace?", True),
        ("Is the CO2 high on the terrace?", True),
        ("What is the CO2 in Room 9.99?", False),
        ("Is the swimming pool on floor 42 warm?", False),
        # After "my office is 9.99": whom to tell does not hang on the room (BUG-2366).
        ("Who do I tell?", True),
    ],
)
def test_a_kind_of_space_the_model_lacks_is_looked_for_before_it_is_denied(
    monkeypatch, question, first
):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"sensor_data", "capability"}))
    refused = {"referent_refusal_result": {"kind": "referent_not_found"}}
    assert fa.wanted("sensor_data", "response", question, refused)[0] is first


@pytest.mark.parametrize(
    "lane, question, first",
    [
        ("capability", "How do I report a broken light?", True),
        ("events", "Which incidents were reported last month?", True),
        ("sensor_data", "Give me a weekly report on energy", False),
        ("sensor_data", "Report on the CO2 of floor 2", False),
        ("sensor_data", "energy report", False),
        ("capability", "how does the building track report?", True),
        ("capability", "build a short report", False),
        ("automation_capability", "how will the building respond if the CO2 is unhealthy?", True),
        ("control", "Set the temperature in 5.01 to 21", False),
    ],
)
def test_a_report_asked_for_and_a_thing_reported_are_told_apart(monkeypatch, lane, question, first):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"sensor_data", "capability", "events"}))
    assert fa.wanted(lane, lane if lane != "sensor_data" else "sparql", question, {})[0] is first


def test_words_that_join_a_turn_to_the_last_do_not_hide_what_it_asks(monkeypatch):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"sensor_data", "capability"}))
    for said in (
        "who can I complain to if the lights keep going off",
        "ok and who can I complain to if they keep going off",
        "right, so how do I report it?",
    ):
        assert fa.wanted("complaint", "complaint", said, {})[0], said
    assert not fa.wanted("complaint", "complaint", "ok, the lights keep going off", {})[0]
    assert fa._as_it_begins("ok and who can help") == "who can help"
    assert fa._as_it_begins("yes, thanks. What about 5.02?") == "What about 5.02?"
    for whole in ("so?", "No hot water in 5.01", "cool the room down", "Right now is it warm?"):
        assert fa._as_it_begins(whole) == whole


def test_the_last_answer_in_other_words_repeats_its_lookups():
    """ "Put that in two sentences for the board" was looked for in the documents."""
    before = [{"tool": "read_period", "arguments": {"place": "Floor 3", "quantity": "energy"}}]
    for said in (
        "put that in two sentences for the board",
        "ok, can you explain that in simpler words?",
        "Summarise your last answer",
        "make it shorter please",
    ):
        assert fa._says_it_again(said, before), said
        assert fa.lookups_known(said, before) == [("read_period", before[0]["arguments"])]
        assert not fa._says_it_again(said, [])
    for other in (
        "give me that floor for last week", "make it warmer in here than 21", "is that a lot?",
        "explain this building to me", "say when it is quiet",
    ):  # fmt: skip
        assert not fa._says_it_again(other, before), other


def test_a_figure_is_judged_by_its_range_and_by_what_is_usual():
    now = [{"tool": "read_now", "arguments": {"place": "Room 3.01", "quantity": "noise"}}]
    [again, usual] = fa.lookups_known("is that a lot?", now)
    assert again == ("read_now", now[0]["arguments"])
    assert usual == ("compare_with_usual", {"place": "Room 3.01", "quantity": "noise"})
    month = {"place": "the building", "quantity": "energy", "start": "2026-12-01 00:00"}
    month["end"] = "2026-12-26 11:00"
    before = [{"tool": "read_period", "arguments": month}]
    tool, given = fa.lookups_known("ok, is that high for a building like this?", before)[1]
    assert tool == "compare" and given["sides"][0]["start"] == "2026-12-01 00:00"
    assert given["sides"][1]["end"] == "2026-11-30 23:59"
    ranked = [{"tool": "rank_places", "arguments": {"quantity": "noise", "of": "floors"}}]
    assert fa.lookups_known("what does that feel like?", ranked) == [
        ("rank_places", ranked[0]["arguments"])
    ]
    for other in ("is it open today?", "is that room free?", "what does that cost?"):
        assert not fa._asks_to_judge_it(other, now), other


def test_what_a_register_told_is_judged_by_a_target_the_building_holds():
    """ "Is that enough?", of what is recycled, had the amounts read out a second time."""
    rows = [{"tool": "query_records", "arguments": {"register": "Waste return"}}]
    [again, target] = fa.lookups_known("is that enough", rows)
    assert again == ("query_records", {"register": "Waste return"})
    assert target == (
        "search_everything", {"text": "target or required level: Waste return"},
    )  # fmt: skip
    full = "Is it enough that a quarter of the waste is recycled?"
    assert fa.lookups_known("is that enough", rows, full=full)[1][1]["text"].endswith(full)
    for said in ("are they on track?", "is it where it should be?", "was that sufficient"):
        assert fa._asks_to_judge_it(said, rows), said
    assert not fa._asks_to_judge_it("is it on floor 2?", rows)


def test_how_it_is_done_here_keeps_the_answer_the_lookups_gave():
    """'How do you monitor VOCs?' was answered with general guidance, by a building with 41."""
    found = {
        "accepted": True, "kind": {"kind": "answered"}, "text": "With 41 sensors on six floors.",
        "steps": [{"result": {"quantities": ["tvoc"]}}],
    }  # fmt: skip
    kept = fa._only_from_the_building("How do you monitor VOCs?", found, "general_guidance")
    assert kept["accepted"]
    general = fa._only_from_the_building("Tips for good air?", found, "general_guidance")
    assert not general["accepted"]
    # "Not recorded here" answers no question about how things are anywhere.
    text = "The building's documents do not contain any information about ontologies."
    looked = [{"result": {"documents": [text]}}]
    held = {**found, "steps": looked, "text": text}
    assert fa._drawn("How do ontologies help?", held) >= fa._DRAWN_FROM_THE_RECORDS
    refused = fa._only_from_the_building("How do ontologies help?", held, "general_knowledge")
    assert not refused["accepted"]
    assert not fa.wanted("compliance", "sparql", ASKED, {})[0]


@pytest.mark.parametrize("target", ["deliberate", "maintenance", "locked_capability", "floor_plan"])
def test_a_turn_a_rule_sent_elsewhere_keeps_its_lane_name_and_is_left_alone(on, target):
    ask_first, why = fa.wanted("sensor_data", target, ASKED, {})
    assert not ask_first and target in why


WAITS = [{"tool": "which_place_was_asked", "arguments": {"question": "Is the air ok in the lab?"}}]
LOOKED = [{"tool": "read_now", "arguments": ARGS}]


@pytest.mark.parametrize(
    "lane, target, text, earlier, first",
    [
        # The reply to "which lab?" went to the compliance lane, which took 88 s to refuse it.
        ("compliance", "compliance", "The one on floor 5", WAITS, True),
        ("floor_plan", "floor_plan", "Room 7.31", WAITS, True),
        ("compliance", "compliance", "The one on floor 5", LOOKED, False),
        ("compliance", "compliance", "Does the lab meet the air quality standard we follow?",
         WAITS, False),
        ("control", "control", "turn it off instead", WAITS, False),
        ("complaint", "complaint", "report it then", WAITS, False),
        # "Why?" alone is about the answer just given.
        ("diagnosis", "diagnosis", "Why?", LOOKED, True),
        ("diagnosis", "diagnosis", "why is that?", LOOKED, True),
        ("diagnosis", "diagnosis", "Why?", [], False),
        # It was worked out again from nothing, for 241 s, to give the same text.
        ("general", "response", "How sure are you?", LOOKED, True),
        ("deliberate", "deliberate", "are you sure about that?", LOOKED, True),
        ("general", "response", "How sure are you?", [], False),
        ("general", "response", "How sure are you that the lift is safe?", LOOKED, False),
        ("diagnosis", "diagnosis", "Why does the air handler on floor 7 keep tripping?",
         LOOKED, False),
    ],
)  # fmt: skip
def test_a_few_words_after_its_own_turn_come_back_to_the_loop(
    on, lane, target, text, earlier, first
):
    bus = {fa.EARLIER_KEY: earlier}
    assert fa.wanted(lane, target, text, bus)[0] is first
    assert fa.keeps_its_answer(lane, text, bus) is first


@pytest.mark.parametrize(
    "lane, text, first",
    [
        # Read as a fault to file, it was answered with three assets called problems (BUG-1899).
        ("maintenance", "What are the three biggest problems in the building at the moment?", True),
        ("general", "How is the building doing today?", True),
        ("maintenance", "The lift is not working, is anything urgent planned?", False),
        ("maintenance", "The tap in the kitchen is dripping", False),
        ("control", "How is the building doing today?", False),
    ],
)
def test_a_question_about_the_whole_building_is_the_loops(on, lane, text, first):
    assert fa.wanted(lane, lane, text, {})[0] is first
    assert fa.keeps_its_answer(lane, text, {}) is first


@pytest.mark.parametrize(
    "text, arguments, said",
    [
        # Answered with the building's hourly averages, none of which was over (BUG-1890).
        ("How long for?", {"above": 1000, "below": None}, True),
        ("And for how long?", {"below": 18}, True),
        ("how long did it stay above that", {"above": 1000}, True),
        ("How long for?", {"above": None, "below": None}, False),
        ("How long does the lift take to reach level 7?", {"above": 1000}, False),
    ],
)
def test_how_long_for_is_asked_of_the_places_that_went_over(text, arguments, said):
    looked = [{"tool": "read_period", "arguments": {"place": "the building", **arguments}}]
    assert fa._asks_how_long(text, looked) is said


@pytest.mark.parametrize(
    "looked, place",
    [
        ([{"tool": "query_events", "arguments": {"place": "Room 7.31"}}], "room 7.31"),
        ([{"tool": "find_record", "arguments": {"name": "LIFT-01"}}], "lift-01"),
        ([{"tool": "read_now", "arguments": {"place": f"Room 7.3{n}"}} for n in (1, 2)], ""),
        ([{"tool": "read_now", "arguments": {"place": "the building"}}], ""),
        ([], ""),
    ],
)
def test_the_last_lookup_says_which_of_two_names_is_meant(on, looked, place):
    """ "Who looks after it?" was asked back "which one do you mean?" after one room's lookup."""
    assert fa.one_place_before({fa.EARLIER_KEY: looked}) == place


@pytest.mark.parametrize(
    "text, whole",
    [
        ("How is the building doing today?", True),
        ("Give me a quick summary of how the building is doing", True),
        ("Is there anything that needs my attention?", True),
        ("How's everything going?", True),
        ("What are the three biggest problems in the building at the moment?", True),
        ("What are the main issues we have today?", True),
        ("What is the biggest problem with the projector in Room 7.31?", False),
        ("How is the building heated?", False),
        ("What is the average temperature of the building?", False),
        ("Give me a summary of the CO2 in Room 7.31", False),
    ],
)
def test_a_question_about_the_whole_building_says_what_to_look_up(text, whole):
    """Asked how the building was doing, the answer was its temperature and nothing else."""
    assert bool(fa._OVERVIEW_RE.search(text)) is whole


@pytest.mark.parametrize(
    "question, said",
    [
        ("How much electricity did we use last week?", "2026-12-14 00:00 to 2026-12-20 23:59"),
        ("Is it warmer this month?", "2026-12-01 00:00 to 2026-12-31 23:59"),
        ("And the week before last?", "2026-12-07 00:00 to 2026-12-13 23:59"),
        ("Compare this week with last week", "'last week' is 2026-12-14"),
        ("How much in the last 7 days?", ""),
        ("How warm was it yesterday?", ""),
        ("How warm is Room 7.31?", ""),
    ],
)
def test_a_calendar_period_is_the_one_every_lane_uses(question, said):
    """BUG-1873: "last week" was the seven days to yesterday here, and Monday to Sunday there."""
    from datetime import datetime

    got = fa.periods_in_words(question, datetime(2026, 12, 25, 14, 0))
    assert (said in got) if said else got == ""


@pytest.mark.parametrize(
    "question, said",
    [
        ("Which contractors are due next week?", "'next week' is 2026-12-28 to 2027-01-03"),
        ("What is due next month?", "'next month' is 2027-01-01 to 2027-01-31"),
        ("What is planned over the next two weeks?", "2026-12-27 to 2027-01-10"),
        ("What is due by the end of the month?", "runs to 2026-12-31"),
        ("Was anyone in at the weekend?", "this weekend is 2026-12-26 and 2026-12-27"),
        ("Is the building busy at a weekend?", ""),
        ("Who is the next contractor?", ""),
        ("How warm was it yesterday?", ""),
    ],
)
def test_a_week_to_come_is_given_as_dates(question, said):
    """BUG-2215: on a Sunday "next week" was looked up as that Sunday to the Saturday."""
    from datetime import datetime

    from orchestrator.services.agent import question_notes

    got = question_notes.dates_named(question, datetime(2026, 12, 27, 14, 0))
    assert (said in got and "the one before" not in got) if said else got == ""
    friday = question_notes.dates_named("What is on this weekend?", datetime(2026, 12, 25, 14, 0))
    assert "the last weekend was 2026-12-19" in friday and "next is 2026-12-26" in friday


AIR = [{"tool": "read_now", "arguments": {"place": "Room 7.31", "quantity": "air quality"}}]


def test_since_when_is_read_by_the_hour():
    for asked in ("How long has it been like that?", "Since when?", "when did it start?"):
        got = fa.lookups_known(asked, AIR)
        assert [(t, a["quantity"], a["every"]) for t, a in got] == [
            ("read_over_time", "PM2.5", "hour"),
            ("read_over_time", "CO2", "hour"),
        ]
    fault = [{"tool": "what_is_wrong_now", "arguments": {"about": "lift"}}]
    for before in ([], fault):
        assert not any(
            t == "read_over_time"
            for t, _ in fa.lookups_known("How long has it been like that?", before)
        )


def test_another_floor_is_looked_for_among_all_of_them():
    got = fa.lookups_known("Would it be better on another floor?", AIR)
    assert [(t, a["of"], a["quantity"]) for t, a in got] == [
        ("rank_places", "floors", "PM2.5"),
        ("rank_places", "floors", "CO2"),
    ]


@pytest.mark.parametrize(
    "question, first",
    [
        ("Are any meeting rooms over their seating capacity right now?", ("rank_places", "people")),
        ("Is any room overcrowded on floor 7?", ("rank_places", "floor 7")),
        ("Is Room 7.31 over its capacity?", None),
        ("What is costing us the most?", ("query_records", "Cost line")),
        ("Where does all the money go?", ("query_records", "Cost line")),
        ("Is there step-free access from the car park?", ("find_facility_or_topic", "step-free")),
        ("Can I have yesterday's readings for floor 7 as a file?", None),
    ],
)
def test_more_questions_begin_with_the_lookup_they_need(question, first):
    got = fa.lookups_known(question, [])
    if first is None:
        assert got == []
    else:
        assert got[0][0] == first[0] and first[1] in str(got[0][1])


@pytest.mark.parametrize(
    "question, is_one",
    [
        ("Give me a quick status before my 9 o'clock meeting", True),
        ("Can you catch me up?", True),
        ("Short summary for today please", True),
        ("What do I need to know this morning?", True),
        ("Give me a quick update on the lift", False),
        ("What is the current status of AHU-3?", False),
        ("Catch me a taxi", False),
    ],
)
def test_a_brief_status_is_of_the_whole_building(question, is_one):
    begins = fa.lookups_known(question, [])
    assert (("what_is_wrong_now", {}) in begins) is is_one


@pytest.mark.parametrize(
    "question, order",
    [
        ("Which rooms are hardly ever used?", "lowest first"),
        ("What are our least used meeting rooms?", "lowest first"),
        ("Which rooms are used the most?", "highest first"),
        ("Which rooms were used the most yesterday?", None),
        ("Is Room 7.31 rarely used?", None),
    ],
)
def test_how_much_rooms_are_used_is_read_over_weeks(question, order):
    begins = fa.lookups_known(question, [])
    if order is None:
        assert not any("start" in a for _, a in begins)
    else:
        [(tool, asked)] = begins
        assert (tool, asked["quantity"], asked["order"]) == ("rank_places", "people", order)


def test_a_file_is_made_by_its_lane():
    assert fa._MAKES_SOMETHING_RE.search("Can I have yesterday's readings for floor 7 as a file?")
    assert not fa._MAKES_SOMETHING_RE.search("Which profile does the door use?")


def _looked_at(start, end, n=1):
    one = {"tool": "read_period", "arguments": {"place": "Room 7.31", "start": start, "end": end}}
    return [one] * n


@pytest.mark.parametrize(
    "question, start, end, said",
    [
        ("And the day before?", "2026-12-24T00:00", "2026-12-24T23:59", "2026-12-23 00:00 to 2026-12-23 23:59"),
        ("What about the week before that?", "2026-12-14 00:00", "2026-12-20 23:59", "2026-12-07 00:00 to 2026-12-13 23:59"),
        ("And the previous month?", "2026-03-01T00:00", "2026-03-31T23:59", "2026-02-01 00:00 to 2026-02-28 23:59"),
        ("and the month before?", "2026-01-01T00:00", "2026-01-31T23:59", "2025-12-01 00:00 to 2025-12-31 23:59"),
        ("and the day after?", "2026-12-24T13:00", "2026-12-24T17:00", "2026-12-25 13:00 to 2026-12-25 17:00"),
        ("and the day before yesterday?", "2026-12-24T00:00", "2026-12-24T23:59", ""),
        ("and the week before last?", "2026-12-24T00:00", "2026-12-24T23:59", ""),
        ("And on floor 7?", "2026-12-24T00:00", "2026-12-24T23:59", ""),
    ],
)  # fmt: skip
def test_the_day_before_is_counted_from_the_period_before(question, start, end, said):
    """BUG-1875: after "yesterday", "and the day before?" was answered for yesterday again."""
    got = fa.shifted_period(question, _looked_at(start, end, 2))
    assert (said in got) if said else got == ""


def test_the_day_before_is_not_guessed_after_two_periods_or_none():
    two = _looked_at("2026-12-24T00:00", "2026-12-24T23:59") + _looked_at(
        "2026-12-17T00:00", "2026-12-17T23:59"
    )
    assert fa.shifted_period("And the day before?", two) == ""
    now = [{"tool": "read_now", "arguments": {"place": "Room 7.31", "quantity": "noise"}}]
    assert fa.shifted_period("And the day before?", now) == ""


def test_the_question_waits_until_the_place_is_said(on):
    """ "The one on floor 5" can still fit several: the first question keeps waiting."""
    several = {"status": tb.AMBIGUOUS, "note": "'lab' fits 17 places", "candidates": []}
    look = {"tool_calls": [call("read_period", {**ARGS, "place": "the lab"})]}
    bus = {}
    ask(bus, look, {"content": "Which lab do you mean?"}, question="Is the lab warm?",
        result=several)  # fmt: skip
    assert bus[fa.FOCUS_KEY] == [
        {"tool": "which_place_was_asked", "arguments": {"question": "Is the lab warm?"}}
    ]
    nxt = {fa.EARLIER_KEY: bus[fa.FOCUS_KEY]}
    ask(nxt, look, {"content": "Which of those on floor 5?"}, question="The one on floor 5",
        result=several)  # fmt: skip
    held = nxt[fa.FOCUS_KEY][0]["arguments"]["question"]
    assert held == "Is the lab warm? (The one on floor 5)"


def test_a_figure_of_the_answer_before_may_be_said_again(on):
    """ "For how long?" after "it reached 26.9 °C": the 26.9 was checked when it was first said."""
    before = [said("user", "How warm did it get?"), said("assistant", "It reached 26.9 °C.")]
    text = {"content": "It averaged 22.61 °C and was at 26.9 °C once."}
    look = {"tool_calls": [call("read_period", ARGS)]}
    messages = [*before, said("user", "For how long?")]
    followed = ask(
        {fa.EARLIER_KEY: LOOKED}, look, text, question="For how long?", messages=messages
    )
    assert followed["accepted"] is True
    # Not when the turn before was answered by something else: nobody checked its figures here.
    alone = ask({}, look, text, text, question="For how long?", messages=messages)
    assert alone["accepted"] is False and "26.9" in alone["reason"]


@pytest.mark.parametrize(
    "bus",
    [
        {"referent_refusal_result": {"formatted_response": "There is no Room 9.99."}},
        {"dialogue_response": "Which room do you mean?"},
        {"privacy_refusal_result": {"formatted_response": "no"}},
        {"applied_policies": ["p1"]},
    ],
)
def test_a_turn_already_decided_is_not_asked_again(on, bus):
    assert not fa.wanted("sensor_data", "sparql", ASKED, bus)[0]


@pytest.mark.parametrize(
    "text", ["Plot the temperature in Room 7.31", "export last week's CO2", "show it as a graph"]
)
def test_what_a_lookup_cannot_make_goes_to_the_lane_that_makes_it(on, text):
    assert not fa.wanted("analytics", "sparql", text, {})[0]


def test_every_lookup_lane_is_asked_first_unless_the_setting_says_less():
    """'How many people are in Room 2.20 right now?' was read as a question about geometry."""
    from orchestrator.services.agent.second_attempt import ELIGIBLE_LANES
    from shared.config import Settings

    named = Settings.model_fields["AGENT_FIRST_LANES"].default.split(",")
    assert set(named) == set(ELIGIBLE_LANES)


@pytest.mark.parametrize(
    "text, first",
    [
        ("Which room on floor 2 had the highest average CO2 yesterday?", True),
        ("Which room is the warmest right now?", True),
        ("Which is the quietest free room for a meeting?", True),  # free is looked up too
        ("We are six and need a quiet room on Monday from 2 to 3pm", True),
        ("Is there a step-free room with power sockets where I can work?", True),
        ("Is there a step-free room where I can work?", True),  # one need
        ("Is there anywhere warm to work this morning?", True),
        ("Is there a bookable room for 20 people?", True),
        ("Which room is the quietest and the coolest?", True),  # two orders, their ranks added
        ("Which rooms are below 23 degrees, under 800 ppm of CO2 and empty?", True),
        ("Which rooms are below 23 degrees?", True),  # nothing to weigh (BUG-2004)
        ("Which room is best to study in?", True),  # no quantity named
        ("What about for 25 people?", False),  # it goes on from that lane's own answer
        ("Is the CO2 in the rooms on floor 2 acceptable?", True),  # the range settles it
    ],
)
def test_what_the_lookups_can_settle_is_asked_of_the_loop_first(on, text, first):
    """Whether a rule or the classifier sent it to the weighing lane (BUG-1796)."""
    bus = {}
    if "warmest" in text:  # an everyday word is a quantity through the turn's own concepts
        bus["concepts"] = [{"concept_id": "warmth", "brick_classes": ["Air_Temperature_Sensor"]}]
    if "highest average CO2" in text:  # two concepts of one quantity are one quantity
        bus["concepts"] = [
            {"concept_id": "stuffiness", "brick_classes": ["CO2_Sensor"]},
            {"concept_id": "air_quality", "brick_classes": ["CO2_Level_Sensor", "CO2_Sensor"]},
        ]
    assert fa.wanted("deliberate", "deliberate", text, bus)[0] is first
    assert fa.keeps_its_answer("deliberate", text, bus) is first
    bus["parse_rules_applied"] = ["superlative_room_takeover"]
    assert fa.wanted("deliberate", "deliberate", text, bus)[0] is first


@pytest.mark.parametrize(
    "text, lane, first",
    [
        ("I'm looking for a barber shop. Where is it?", "general_knowledge", True),
        ("Where is Room 7.31?", "general_knowledge", False),
        ("Where is the west stair on floor 2?", "general", False),
        ("Show me a layout", "general", False),
        ("My phone is nearly dead, where can I plug it in?", "floor_plan", True),
        ("Where is the nearest step-free toilet?", "floor_plan", True),  # one of several
    ],
)
def test_where_a_thing_is_is_looked_up_unless_a_floor_or_a_room_is_named(
    monkeypatch, text, lane, first
):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"capability"}))
    route = {"route_decision": {"intent_from_dialogue": lane}}
    assert fa.wanted("floor_plan", "floor_plan", text, route)[0] is first


@pytest.mark.parametrize(
    "text, felt",
    [
        ("It feels stuffy in here, I'm in room 7.31", True),
        ("I'm cold. I'm sitting in room 7.31", True),
        ("It's too noisy in 7.31 to concentrate", True),
        ("Room 7.31 is freezing", True),
        ("Is it too warm in here?", False),  # asked, and answered as any question is
        ("It's cold in here, can you turn the heating up?", False),  # something is to be done
        ("How can we make the building less stuffy", False),  # advice
        ("The tap is dripping in room 7.31", False),  # a fault, which no sensor bears out
    ],
)
def test_how_a_place_feels_is_looked_up_and_not_advised_on(on, text, felt):
    """235 s of advice to move a damper, for what one reading settles."""
    assert fa.says_how_it_feels(text) is felt
    assert fa.wanted("recommend", "sparql", text, {})[0]
    assert fa._wants_advice("recommend", text) is not felt
    # Sent to report intake it stays there and is recorded, unless it asks and reports nothing.
    asks = text.startswith(("Is it", "How can"))
    assert fa.wanted("complaint", "complaint", text, {})[0] is asks


def test_only_lookup_lanes_can_be_named_in_the_setting(monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FIRST_LANES", "sensor_data, privacy_refusal,control")
    assert fa.lanes() == frozenset({"sensor_data"})


# ------------------------------------------------------------------ what it is given


def test_the_loop_reads_the_turns_before_this_one():
    past = [said("user", "How warm is Room 7.31?"), said("assistant", "22 °C.")]
    assert fa.history([*past, said("user", "and there?")]) == [
        {"role": "user", "content": "How warm is Room 7.31?"},
        {"role": "assistant", "content": "22 °C."},
    ]


def test_the_places_of_the_turn_before_may_be_named_and_its_figures_may_not():
    held = [
        {"tool": "read_period", "arguments": {"place": "Room 7.31", "above": 25}},
        {"tool": "compare", "arguments": {"sides": [{"place": "7.02"}, {"place": "7.05"}]}},
    ]
    assert fa._places_of(held) == "Room 7.31 7.02 7.05"


def test_a_limit_said_aloud_is_still_the_limit_a_turn_later():
    held = [{"tool": "read_period", "arguments": {"place": "Room 7.31", "above": 66.0}}]
    asked = turn(
        "And in Room 7.32?", [said("user", "How long was it above 66 dB in Room 7.31?")]
    ).messages
    assert fa._limits_of(held, asked) == "66"
    # 30 was the model's own, and nobody has read it
    held[0]["arguments"] = {"place": "Room 7.31", "below": 30, "above": None}
    assert fa._limits_of(held, asked) == ""


def test_a_thank_you_ends_no_topic():
    """ "Thanks" and then "and the humidity?" is still about the same room."""
    bus = {fa.FOCUS_KEY: [{"tool": "read_now"}]}
    fa.start_turn(bus)
    fa.keep_for_the_next_turn(bus)
    bus.pop(fa.EARLIER_KEY)  # cleared with the turn's own results
    fa.start_turn(bus)
    assert bus[fa.EARLIER_KEY] == [{"tool": "read_now"}]


def test_the_question_is_the_one_typed_and_not_the_rewritten_one():
    state = turn("and the day before?")
    state.messages[-1].content = "What was the temperature the day before?"  # the rewrite
    assert fa.question_of(state) == "and the day before?"
    state.intermediate_results["_user_lang"] = "cy"  # there the message is the English of it
    assert fa.question_of(state) == "What was the temperature the day before?"


# ------------------------------------------------------------------ started beside the reading


@pytest.fixture
def early(on, monkeypatch):
    """The loop may start early; how often it ran and whether it was stopped is recorded."""
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FIRST_EARLY", True)
    seen = {"ran": 0, "stopped": 0, "bus": None}

    async def attempt(question, bus, why, **kwargs):
        seen["ran"] += 1
        seen["bus"] = bus
        try:
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            seen["stopped"] += 1
            raise
        return {"ran": True, "accepted": True, "text": "612 ppm", "reason": "found", "focus": [1]}

    monkeypatch.setattr(fa.second_attempt, "run", attempt)
    fa._EARLY.clear()
    return seen


def test_an_attempt_begun_early_is_the_one_that_is_read(early):
    async def one_turn():
        state = turn(ASKED)
        assert fa.start_early(state)
        state.intermediate_results["intent"] = "sensor_data"  # the dialogue step goes on writing
        await fa.run(
            ASKED, state.intermediate_results, state.messages, "why", state.conversation_id
        )
        return state.intermediate_results

    bus = asyncio.run(one_turn())
    assert early["ran"] == 1 and fa.accepted(bus) and bus[fa.RESULT_KEY]["started_early"]
    assert "intent" not in early["bus"] and not fa._EARLY


def test_a_turn_that_goes_elsewhere_stops_it(early):
    async def one_turn():
        state = turn(ASKED)
        fa.start_early(state)
        await asyncio.sleep(0.01)
        fa.drop_early(state.conversation_id)
        await asyncio.sleep(0.01)
        return state.intermediate_results

    bus = asyncio.run(one_turn())
    assert early["stopped"] == 1 and fa.RESULT_KEY not in bus and not fa._EARLY


@pytest.mark.parametrize(
    "text",
    [
        "thanks!",
        "hello there",
        "plot the CO2 in Room 7.31 today",
        "What are my saved preferences?",
        # Its own lane answers: a lookup beside the reading made both slower.
        "There is a leak in the second floor toilet",
    ],
)
def test_it_is_not_started_for_what_is_plainly_no_lookup(early, text):
    async def one_turn():
        return fa.start_early(turn(text))

    assert asyncio.run(one_turn()) is False and early["ran"] == 0


def test_a_condition_that_is_felt_is_looked_up_at_once(early):
    """A complaint by its words, answered by one reading: it took 33 s from a cold start."""

    async def one_turn():
        state = turn("It feels stuffy in here, I'm in Room 7.31")
        begun = fa.start_early(state)
        fa.drop_early(state.conversation_id)
        return begun

    assert asyncio.run(one_turn()) is True


def test_it_does_not_start_early_unless_told_to(on, monkeypatch):
    from shared.config import Settings, settings

    assert Settings.model_fields["AGENT_FIRST_EARLY"].default is False
    monkeypatch.setattr(settings, "AGENT_FIRST_EARLY", False)  # whatever this .env says
    assert fa.start_early(turn(ASKED)) is False


def test_the_dialogue_step_starts_it_and_every_end_of_a_turn_stops_it():
    text = Path("orchestrator/workflow/_orchestrator.py").read_text(encoding="utf-8")
    dialogue = text[text.index("async def _dialogue_node") :]
    assert dialogue.index("first_attempt.start_early(state)") < dialogue.index("_generate_title_bg")
    assert text.count("self._drop_early_attempt(state)") == 2  # execute and stream_execute


# ------------------------------------------------------------------ what it leaves behind


def test_an_accepted_answer_leaves_its_lookups_for_the_next_turn_only():
    state = turn()
    bus = state.intermediate_results
    ask(bus, {"tool_calls": [call("read_period", ARGS)]}, {"content": FOUND})
    assert fa.accepted(bus)
    assert bus[fa.FOCUS_KEY] == [{"tool": "read_period", "arguments": ARGS}]

    _clear_stale_lane_results(state)  # the next turn begins
    assert not fa.accepted(bus)
    assert bus[fa.EARLIER_KEY][0]["arguments"]["place"] == "Room 7.31"
    assert fa.FOCUS_KEY not in bus

    _clear_stale_lane_results(state)  # a lane answered that turn; the one after gets nothing
    assert fa.EARLIER_KEY not in bus


def test_an_answer_with_a_figure_no_lookup_returned_goes_to_the_lane():
    bus = {}
    ask(
        bus,
        {"tool_calls": [call("read_period", ARGS)]},
        {"content": "Room 7.31 averaged 31.4 °C."},
    )
    assert not fa.accepted(bus) and fa.FOCUS_KEY not in bus
    # ...and the lane's own refusal is then final: the loop has already looked.
    unsure = {"kind": "did_not_answer", "established": False}
    assert sa.wanted(unsure, bus, "sensor_data")[0] is False


def test_a_failure_of_the_provider_costs_the_lane_nothing():
    bus = {}
    ask(bus, RuntimeError("gateway down"), RuntimeError("gateway down"))
    assert not fa.accepted(bus)


# ------------------------------------------------------------------ how it is wired


def _workflow(target="sparql"):
    flow = WorkflowOrchestrator.__new__(WorkflowOrchestrator)
    flow._route_from_dialogue_impl = lambda state: target
    return flow


def test_the_router_puts_the_loop_before_the_lane_only_when_it_is_on(on, monkeypatch):
    state = turn()
    assert _workflow()._route_from_dialogue(state) == "agent_first"
    monkeypatch.setattr(fa, "enabled", lambda: False)
    assert _workflow()._route_from_dialogue(state) == "sparql"


def test_after_the_loop_the_turn_is_answered_or_goes_to_its_own_lane():
    flow = _workflow("events")
    assert flow._route_from_agent_first(turn()) == "events"
    answered = turn(**{fa.RESULT_KEY: {"accepted": True, "text": FOUND}})
    assert flow._route_from_agent_first(answered) == "response"


def test_the_loops_answer_is_sent_with_its_own_kind_and_record():
    state = turn()
    bus = state.intermediate_results
    ask(bus, {"tool_calls": [call("read_period", ARGS)]}, {"content": FOUND})
    flow = _workflow()
    flow._i18n = None
    sent = {}

    async def _finish(_state, text, media):
        sent["text"], sent["media"] = text, media
        return _state

    flow._finish_response = _finish
    asyncio.run(flow._respond_from_loop(state))
    assert "22.61" in sent["text"] and sent["media"] is None
    assert bus["answer_kind"]["kind"] == "answered"
    assert bus["answer_kind"]["first_attempt"]["tool_calls"] == 1
    record = bus["evidence_record"]
    assert record["status"] == "calculated" and record["sources"][0]["kind"] == "sensor"
    assert "after the first attempt" not in record["analysis_method"]


def test_the_response_step_hands_a_loop_answer_over_before_any_lane_guard():
    src = inspect.getsource(WorkflowOrchestrator._response_node)
    handed = src.index("return await self._respond_from_loop(state)")
    assert handed < src.index("_grade_spatial_adequacy(") < src.index("format_response(")


def test_a_cached_answer_brings_back_what_its_turn_looked_up():
    stored = inspect.getsource(WorkflowOrchestrator._finish_response)
    served = inspect.getsource(WorkflowOrchestrator._serve_from_cache)
    assert '"agent_focus": results["agent_focus"]' in stored
    assert 'state.intermediate_results["agent_focus"] = _cached_focus' in served


def test_a_no_status_the_loop_uses_is_left_out_of_the_kinds():
    assert set(sa._KIND_FOR_NOTHING) == {tb.NOTHING_MATCHED, tb.NO_ROWS, tb.NOT_FOUND}


# ------------------------------------------------------------- who asks, and what was said before


def test_the_loop_is_told_who_asks_and_what_was_said_before_the_turns_it_is_shown():
    bus = {"session_summary": "Earlier in this session: I work in room 7.31 (general)"}
    said = fa.what_is_known(bus, "facility_manager")
    assert "a facility manager" in said and "room 7.31" in said
    assert "the figures are the same for everyone" in said
    assert "an executive" in fa.what_is_known({}, "executive")


@pytest.mark.parametrize("persona", ["", "general", "occupant", "General "])
def test_a_plain_reader_with_nothing_said_before_adds_nothing(persona):
    assert fa.what_is_known({}, persona) == ""


def test_both_ways_of_starting_the_loop_pass_it_on(early, monkeypatch):
    seen = []
    inner = fa.second_attempt.run

    async def noted(question, bus, why, **kwargs):
        seen.append(kwargs["context"])
        return await inner(question, bus, why, **kwargs)

    monkeypatch.setattr(fa.second_attempt, "run", noted)

    async def one_turn(start_first: bool):
        state = turn(ASKED)
        state.persona = "researcher"
        if start_first:
            assert fa.start_early(state)
        await fa.run(
            ASKED,
            state.intermediate_results,
            state.messages,
            "why",
            state.conversation_id,
            persona=state.persona,
        )

    asyncio.run(one_turn(True))
    asyncio.run(one_turn(False))
    assert len(seen) == 2 and all("a researcher" in s for s in seen)


# ---------------------------------------------------------- what the person has said suits them

RANGE = {"category": "temperature_comfort", "label": "Temperature comfort range", "unit": "°C"}


@pytest.fixture
def saved(monkeypatch):
    """A person whose saved comfort range is 17.5 to 24.5 °C, read by their own id."""
    from orchestrator.services import user_preference_store as ups

    async def stated_ranges(self, user_id):
        return [{**RANGE, "pref_min": 17.5, "pref_max": 24.5}] if user_id == "u-7" else []

    monkeypatch.setattr(ups.UserPreferenceStore, "stated_ranges", stated_ranges)


LOOKUP = {"tool_calls": [call("read_period", ARGS)]}
MINE = "Was Room 7.31 comfortable for me on 11 August 2026 from 9am to 12pm?"
SUITS = "Yes. It averaged 22.61 °C, inside the 17.5 to 24.5 °C you said suits you."


def test_an_answer_may_repeat_the_range_the_person_saved_and_is_theirs_alone(on, saved):
    bus = {"user_id": "u-7", "user_role": "facility_manager"}
    attempt = ask(bus, LOOKUP, {"content": SUITS}, question=MINE)
    assert attempt["accepted"], attempt["reason"]
    assert bus[fa.PERSONAL_KEY] is True
    # The same words from someone who saved nothing: those figures come from nowhere.
    other = {"user_id": "u-8", "user_role": "facility_manager"}
    assert not ask(other, LOOKUP, {"content": SUITS}, question=MINE)["accepted"]
    assert fa.PERSONAL_KEY not in other


def test_a_question_that_is_not_about_the_asker_is_answered_for_everyone(on, saved):
    bus = {"user_id": "u-7", "user_role": "facility_manager"}
    assert ask(bus, LOOKUP, {"content": FOUND})["accepted"]
    assert fa.PERSONAL_KEY not in bus


def test_a_guest_has_no_saved_range(on, saved):
    assert asyncio.run(fa._ranges_of({"user_id": "u-7", "user_role": "guest"})) == []


@pytest.mark.parametrize(
    "low, high, words",
    [(21.0, 23.0, "21 to 23 °C"), (21.5, None, "at least 21.5 °C"), (None, 23, "at most 23 °C")],
)
def test_a_saved_range_is_said_in_words(low, high, words):
    suits = fa._ranges_in_words([{**RANGE, "pref_min": low, "pref_max": high}])
    assert suits == f"temperature comfort range: {words}"
    assert words in fa.what_is_known({}, "general", suits)


def test_a_personal_answer_is_not_put_in_the_shared_cache():
    src = inspect.getsource(WorkflowOrchestrator._finish_response)
    assert f'results.pop("{fa.PERSONAL_KEY}", False)' in src
    assert src.index("and not _personal") < src.index("self.response_cache.put(")


def test_a_refused_place_leaves_the_next_turn_what_was_asked(on):
    """'OK, Room 3.64 then', after a room that does not exist, had lost the quantity (BUG-2213)."""
    tried = [{"tool": "read_now", "arguments": {"place": "Room 9.99", "quantity": "temperature"}}]

    async def refused(finished):
        state = turn("What is the temperature in Room 9.99?")

        async def attempt():
            return {"focus": tried}

        fa._EARLY["c-1"] = asyncio.ensure_future(attempt())
        try:
            if finished:
                await fa._EARLY["c-1"]
            fa.keep_what_was_tried(state)
        finally:
            fa.drop_early("c-1")
        return state.intermediate_results

    assert asyncio.run(refused(True))[fa.FOCUS_KEY] == tried
    assert fa.FOCUS_KEY not in asyncio.run(refused(False))
    after = turn("And in Room 9.98?", **{fa.EARLIER_KEY: tried})
    fa.keep_what_was_tried(after)
    assert after.intermediate_results[fa.FOCUS_KEY] == tried


def test_a_refused_place_leaves_nothing_with_the_loop_off(monkeypatch):
    monkeypatch.setattr(fa, "enabled", lambda: False)
    state = turn("And in Room 9.98?", **{fa.EARLIER_KEY: [{"tool": "read_now"}]})
    fa.keep_what_was_tried(state)
    assert fa.FOCUS_KEY not in state.intermediate_results


# ------------------------------------------------------------------ which place is meant
MINE = "Is my office too warm?"


@pytest.mark.parametrize(
    "question, unsaid",
    [
        (MINE, True),
        ("Why is it so stuffy in here?", True),
        ("How loud is this room?", True),
        ("Is my office, Room 7.31, too warm?", False),
        ("Where is the nearest toilet?", False),  # the toilets there are is an answer
        ("Is the building too warm?", False),
    ],
)
def test_when_a_place_is_left_unsaid(question, unsaid):
    from orchestrator.services import usual_place

    assert usual_place.unsaid(question) is unsaid


def test_a_place_nobody_named_is_asked_for_and_the_question_waits(on):
    bus = {}
    attempt = ask(bus, {"content": "Which room is your office?"}, question=MINE)
    assert attempt["accepted"] and attempt["text"] == "Which room is your office?"
    assert attempt["kind"]["kind"] == "needs_a_choice"
    assert bus[fa.PERSONAL_KEY] is True  # the next person's office is another room
    fa.start_turn(bus)
    assert fa.agent_loop.waiting_question(bus[fa.EARLIER_KEY]) == MINE

    told = []

    async def model(messages, tools, force_answer=False, **_):
        told.append(" ".join(str(m.get("content")) for m in messages))
        return {"finish_reason": "stop", "content": "", "tool_calls": []}

    kwargs = {"toolbox": Tools(read_period=READINGS), "deadline_s": 300.0, "now_local": "x"}
    asyncio.run(fa.run("7.31", bus, [], "early", generate=model, **kwargs))
    assert MINE in told[0] and "which place they mean" in told[0]


def test_only_the_question_itself_is_taken_from_the_model(on):
    reply = "Offices are usually kept at a comfortable level. Which one is yours? Tell me more."
    assert ask({}, {"content": reply}, question=MINE)["text"] == sa.WHICH_PLACE


def test_a_question_back_is_no_answer_when_the_place_was_named(on):
    assert not ask({}, {"content": "Which room do you mean?"}, question=ASKED)["accepted"]
    assert not ask({}, {"content": "Offices are kept cool."}, question=MINE)["accepted"]


@pytest.mark.parametrize(
    "question, said",
    [
        ("Is the emergency release for this opening tested?", "this opening"),
        ("Who approved these permits?", "these permits"),
        ("Is this asset AHU-3 due for service?", ""),  # named after all
        ("How warm was it this week?", ""),
        ("Is this building accessible?", ""),
        ("Is this normal for a Friday?", ""),
        ("What happened during this shift?", ""),
    ],
)
def test_a_thing_that_is_pointed_at_and_not_named(question, said):
    assert fa._points_at(question, [], []) == said
    # An earlier turn may have named it.
    assert fa._points_at(question, [], [{"tool": "find_record", "arguments": {}}]) == ""


def test_a_thing_nobody_named_is_asked_for(on):
    """BUG-1936: "this opening" with none named went to a lane that read another register."""
    question = "Is the emergency release for this opening tested?"
    back = {"content": "Which door or opening do you mean?"}
    bus = {}
    attempt = ask(bus, back, question=question)
    assert attempt["accepted"] and attempt["text"] == back["content"]
    assert attempt["kind"]["kind"] == "needs_a_choice"
    fa.start_turn(bus)
    assert fa.agent_loop.waiting_question(bus[fa.EARLIER_KEY]) == question
    # Only the question is taken from a reply that says more; a named thing is looked up.
    more = {"content": "Openings are tested yearly. Which one is it? Say more."}
    assert ask({}, more, question=question)["text"] == sa.WHICH_THING
    assert not ask({}, back, question="Is the release of door D-014 tested?")["accepted"]


def test_it_looks_first_and_may_then_ask_which_one(on):
    """ "The study" names nothing and points at nothing: asked only after it was told to look."""
    question = "Is the noise of the sensors small enough for the study?"
    asks = {"content": "Which study are you referring to?"}
    attempt = ask({}, asks, asks, question=question)
    assert attempt["accepted"] and attempt["kind"]["kind"] == "needs_a_choice"
    # What it writes after a look is judged as every other answer is.
    assert ask({}, asks, LOOKUP, {"content": FOUND}, question=ASKED)["text"] == FOUND


def test_what_the_loop_looked_for_is_kept_when_it_found_no_answer(on):
    """BUG-1942: the lane had no answer either, and said less about it."""
    said = "I'm sorry, the building's records do not give a detection limit for its sensors."
    attempt = ask({}, LOOKUP, {"content": said}, question="What is the detection limit there?")
    assert not attempt["accepted"] and attempt["declined_with"] == said
    # An answer, a question back and a refusal with nothing looked up are not kept.
    assert ask({}, LOOKUP, {"content": FOUND})["declined_with"] == ""
    assert ask({}, {"content": said}, {"content": said})["declined_with"] == ""
    src = inspect.getsource(WorkflowOrchestrator._response_node)
    assert src.index('.get("declined_with")') < src.index("return await self._finish_response(")


def test_it_is_asked_once(on):
    waiting = [{"tool": fa.agent_loop.WAITING, "arguments": {"question": MINE}}]
    bus = {fa.EARLIER_KEY: waiting}
    assert not ask(bus, "Which room is it?", question="my office, the usual one")["accepted"]


def test_the_name_of_the_place_is_answered_without_being_classified(early, monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FIRST_NO_WAIT", True, raising=False)
    waiting = [{"tool": fa.agent_loop.WAITING, "arguments": {"question": MINE}}]
    state = turn("it's 7.31", **{fa.EARLIER_KEY: waiting})
    monkeypatch.setattr(fa, "_early_of", lambda s: object())
    assert fa.may_answer_alone(state)
    assert not fa.may_answer_alone(turn("it's 7.31"))


def test_the_same_needs_with_one_changed_stay_with_the_loop(on):
    text = "What about for 25 people instead?"
    assert not fa.wanted("deliberate", "deliberate", text, {})[0]
    before = {fa.EARLIER_KEY: [{"tool": "find_rooms", "arguments": {"seats": 6}}]}
    assert fa.wanted("deliberate", "deliberate", text, before)[0]
    assert fa.keeps_its_answer("deliberate", text, before)


# ── lookups a question is known to need ─────────────────────────────────────────────────────

_WARMEST = {"tool": "rank_places", "arguments": {"quantity": "temperature", "of": "rooms"}}


@pytest.mark.parametrize(
    "question,tools",
    [
        (
            "How is the building doing today?",
            ["read_now", "read_now", "what_is_due", "what_is_wrong_now"],
        ),
        ("What are the three biggest problems at the moment?", ["what_is_wrong_now"]),
        ("Is there anything that needs my attention?", ["what_is_wrong_now"]),
        ("Why?", ["rank_places"]),
        ("How sure are you?", ["rank_places"]),
        ("How long for?", []),  # nothing before it was held against a limit
        ("Which room is warmest?", []),
    ],
)
def test_the_lookups_a_question_is_known_to_need(question, tools):
    assert [name for name, _ in fa.lookups_known(question, [_WARMEST])] == tools


@pytest.mark.parametrize(
    "question,overview",
    [
        ("Which monitored components are unavailable now?", True),
        ("Is any equipment broken?", True),
        ("Which sensors can I not rely on?", True),
        # A filter on one register, answered from the overview with a projector (BUG-1954).
        ("Which functions have the system state 'degraded'?", False),
        ("Which meters are marked faulty in the asset register?", False),
        ("Which equipment was out of service last month?", False),
    ],
)
def test_what_is_out_of_use_starts_from_the_overview_of_faults(question, overview):
    known = [name for name, _ in fa.lookups_known(question, [])]
    assert known == (["what_is_wrong_now"] if overview else [])


@pytest.mark.parametrize(
    "question,does",
    [
        ("Which of those needs attention first?", True),
        ("Which one is worst?", True),
        ("Which is the closest?", True),
        ("How much would it cost to fix them?", True),
        ("Are any of them on floor 5?", True),
        ("Can someone fix them?", False),
        ("Which rooms are above 25 degrees?", False),
        ("Thanks for those", False),
    ],
)
def test_a_question_about_the_things_just_named_starts_from_their_lookup(question, does):
    """BUG-1906: "which of those needs attention first?" was hunted for in nine model calls."""
    assert bool(fa.lookups_known(question, [_WARMEST])) is does
    assert fa.lookups_known(question, []) == []
    bus = {fa.EARLIER_KEY: [_WARMEST]}
    assert fa._goes_on_from_its_answer("maintenance", question, bus) is does


AT_3_08 = [{"tool": "read_now", "arguments": {"place": "Room 3.08", "quantity": "CO2"}}]


@pytest.mark.parametrize(
    "question, quantity, order, floor",
    [
        ("Is there a quieter room on the same floor?", "noise", "lowest first", "the floor of room 3.08"),
        ("Is there a warmer room on floor 2?", "temperature", "highest first", "floor 2"),
        ("Any less stuffy room?", "CO2", "lowest first", None),
        ("Is there a less quiet room?", "noise", "highest first", None),
    ],
)  # fmt: skip
def test_a_comparative_reads_the_place_itself_and_then_the_order(
    monkeypatch, question, quantity, order, floor
):
    """BUG-1927 and BUG-1930: ranked by the CO2 just asked about, and its own room not read."""
    monkeypatch.setattr(fa, "enabled", lambda: True)
    ranking = {"quantity": quantity, "order": order, **({"floor": floor} if floor else {})}
    assert fa.lookups_known(question, AT_3_08) == [
        ("read_now", {"place": "room 3.08", "quantity": quantity}),
        ("rank_places", ranking),
    ]


@pytest.mark.parametrize(
    "question",
    ["Is there a quieter room tomorrow?", "Is there a bigger room?", "Is it quieter there?"],
)
def test_a_comparative_it_cannot_settle_now_is_left_to_the_model(monkeypatch, question):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    assert fa.lookups_known(question, AT_3_08) == []


def test_a_why_with_nothing_before_it_begins_with_nothing():
    assert fa.lookups_known("Why?", []) == []
    waiting = {"tool": fa.agent_loop.WAITING, "arguments": {"question": "Is it warm?"}}
    assert fa.lookups_known("Why?", [waiting]) == []


def test_how_long_repeats_the_lookup_that_held_the_limit():
    over = {"tool": "read_period", "arguments": {"place": "floor 5", "above": 1000}}
    assert fa.lookups_known("How long for?", [over]) == [("read_period", over["arguments"])]


@pytest.mark.parametrize(
    "text, settled_by_readings",
    [
        ("Which remaining period today has the best balance of light and quiet?", True),
        ("What time of day should I go to the library?", True),
        ("When is the atrium quietest?", True),
        ("Where should I sit to read?", True),
        ("What HVAC settings do you recommend?", False),
        ("How can I improve air quality?", False),
        ("Suggest energy saving measures.", False),
    ],
)
def test_what_wants_advice_is_looked_up_first_and_a_choice_needs_none(
    on, text, settled_by_readings
):
    """BUG-1946: the person was told which sensors to go and look at. BUG-2136: a contractor who
    asked what a job on the roof needs was given the roof's sensors, with the rules held here."""
    assert fa.wanted("recommend", "sparql", text, {})[0]
    assert fa.keeps_its_answer("recommend", text)
    assert fa._wants_advice("recommend", text) is not settled_by_readings


@pytest.mark.parametrize(
    "text, asks",
    [
        ("What needs my attention first?", True),
        ("What most needs attention here?", True),
        ("What's the most urgent job?", True),
        ("What should we fix first?", True),
        ("What needs cleaning this week?", False),
        ("Which plants need attention from a gardener?", False),
    ],
)
def test_what_comes_first_is_read_from_the_faults_and_the_due_dates(text, asks):
    """Answered from the due dates alone: toilet tissue, and no word of a dead refuge intercom."""
    both = ["what_is_due", "what_is_wrong_now"]
    assert ([t for t, _ in fa.lookups_known(text, [])] == both) is asks


@pytest.mark.parametrize(
    "text, asks",
    [
        ("A visitor who uses a wheelchair is coming next week, what should I arrange?", True),
        ("Is there a step-free way to the top floor?", True),
        ("My friend can't use the stairs, where can we meet?", True),
        ("Where are the stairs?", False),
    ],
)
def test_who_cannot_use_the_stairs_is_told_which_lift_is_out(text, asks):
    known = fa.with_the_state_of_the_lifts(text, [])
    assert [t for t, _ in known] == (["what_is_wrong_now"] if asks else [])
    held = [("what_is_wrong_now", {})]
    assert fa.with_the_state_of_the_lifts(text, held) == held


def test_an_answer_the_search_gave_is_called_an_answer():
    asked = "What does a contractor need before cutting metal on the terrace?"
    held = {"status": "ok", "found": [{"name": "Hot works permit", "rule": "issued by estates"}]}
    got = {
        "accepted": True,
        "text": "A hot works permit, issued by estates.",
        "kind": {"kind": "not_in_model", "established": True},
        "steps": [
            {"tool": fa.SEARCH, "status": "ok", "result": held},
            {"tool": "query_records", "status": "nothing_matched", "result": {}},
        ],
    }
    assert fa._found_by_the_search(asked, got)["kind"]["kind"] == "answered"
    for changed in (
        {"text": "The records do not say what a hot works permit needs."},
        {"text": "Bring goggles, gloves, an extinguisher and a helper."},  # of its own knowledge
        {"steps": got["steps"][1:]},
        {"accepted": False},
    ):
        assert fa._found_by_the_search(asked, {**got, **changed})["kind"]["kind"] == "not_in_model"


@pytest.mark.parametrize(
    "kind, stands",
    [("answered", True), ("answered_in_part", True), ("needs_a_choice", True),
     ("not_permitted", True), ("not_in_model", False), ("did_not_answer", False)],
)  # fmt: skip
def test_advice_that_the_records_do_not_hold_is_left_to_the_advising_lane(on, kind, stands):
    asked = "What does a contractor need before cutting metal on the terrace?"
    got = {"accepted": True, "text": "Nothing is recorded.", "kind": {"kind": kind}, "steps": []}
    assert fa._only_from_the_building(asked, got, "recommend")["accepted"] is stands
    # A choice among readings is no advice: what the lookups said of it stands.
    assert fa._only_from_the_building("When is the atrium quietest?", got, "recommend")["accepted"]
    declined = {"accepted": False, "declined_with": "It is not recorded.",
                "established": {"lookups_ran": 3}}  # fmt: skip
    assert not fa._says_what_it_looked_for(asked, declined, "recommend")["accepted"]
    assert fa._says_what_it_looked_for(asked, declined, "sensor_data")["accepted"]


@pytest.mark.parametrize(
    "text, asks",
    [
        ("What is the safest next step when a leaking item is reported?", True),
        ("Which drains have needed jetting more than twice this year?", True),
        ("There is a leak in room 2.01, what should I do?", False),
        ("The tap is dripping in room 1.04", False),
        ("Can someone fix the light in room 3.02?", False),
        ("What is the status of REP-A1B2C3?", False),
        ("The lift is not working, is anything planned?", False),
    ],
)
def test_a_question_that_reports_nothing_is_looked_up(on, text, asks):
    """BUG-1945: a report stays with intake, whatever else its sentence asks."""
    for lane in ("safety_report", "maintenance"):
        assert fa.wanted(lane, lane, text, {})[0] is asks
        assert fa.keeps_its_answer(lane, text) is asks
    assert not fa.wanted("suggestion", "suggestion", text, {})[0]


def test_who_to_contact_starts_from_the_building_s_own_topics():
    for question in ("Who should I contact about a broken lift?", "How do I report a leak?"):
        known = fa.lookups_known(question, [])
        # The thing's own contact, and the desk that takes any fault (BUG-1965).
        assert known == [
            ("find_facility_or_topic", {"text": question}),
            ("find_facility_or_topic", {"text": "report a fault"}),
            # A building that keeps its numbers in a note and in no topic (BUG-2319).
            (fa.SEARCH, {"text": question}),
        ]
    assert fa.lookups_known("Who looks after the lift?", []) == []


@pytest.mark.parametrize(
    "question, known",
    [
        ("Is the building open today?", True),
        ("When does the building open again?", True),
        ("Can I come in this afternoon?", True),
        ("Which floors are closed at the moment?", True),
        ("Are any closures planned?", True),
        ("What time do you close?", True),
        ("Is the window open in 7.31?", False),
        ("How many work orders are still open?", False),
        ("Which open plan offices are quiet?", False),
    ],
)
def test_being_open_starts_from_the_closures_and_the_normal_hours(question, known):
    """BUG-1958: the normal hours were given on a day the building is closed."""
    tools = [tool for tool, _ in fa.lookups_known(question, [])]
    assert (tools == ["query_records", "find_facility_or_topic"]) is known


@pytest.mark.parametrize("lane", ["safety_report", "maintenance", "complaint"])
def test_a_question_of_procedure_reaches_the_loop_by_the_node_the_intent_is_routed_to(lane, on):
    """BUG-1960: tested with a node name no intent has, the rule passed here and never ran."""
    from orchestrator.intents.registry import get_intent_registry

    node = get_intent_registry().route_target_for(lane)
    asks = "What is the next step when an unlabelled or leaking item is reported?"
    assert fa.wanted(lane, node, asks, {})[0]
    assert not fa.wanted(lane, node, "There is a leaking pipe in the corridor.", {})[0]


@pytest.fixture
def with_topics(on, monkeypatch):
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"sensor_data", "capability"}))


@pytest.mark.parametrize(
    "lane, text, first",
    [
        # Answered with a page of general guidance, while the building says whom to ask.
        ("general_guidance", "How can I change the temperature?", True),
        ("general", "Do the fans pull air from outside?", True),
        ("automation_capability", "Will I be told if the CO2 is too high?", True),
        ("alert", "Would people be warned when it gets too hot?", True),
        ("floor_plan", "Can you direct guests to the right place?", True),
        # No building holds these.
        ("general", "What does a delta-T mean?", False),
        ("general", "Write me a poem about lifts", False),
        ("general", "How sure are you?", False),
        # An order, its own lane; a room's plan, the plan lane.
        ("control", "Can you turn the heating up?", False),
        ("control", "Can I turn off the lights in Room 7.31?", False),
        ("alert", "Alert me when CO2 goes above 1000 ppm", False),
        ("floor_plan", "Can you guide me to Room 7.31?", False),
    ],
)
def test_a_general_question_is_looked_up_here_first(with_topics, lane, text, first):
    assert fa.wanted(lane, lane, text, {})[0] is first
    assert fa.keeps_its_answer(lane, text, {}) is first


def test_a_question_about_abilities_begins_with_what_can_be_done():
    asked = "Will I be told if the CO2 is too high?"
    # What the building does by itself is asked as well, and stands in its records.
    assert fa.lookups_known(asked, []) == [
        ("what_can_be_done", {}),
        ("search_everything", {"text": asked}),
    ]
    # What a rule already looks up stays first.
    assert fa.lookups_known("What needs doing this week?", [])[0][0] == "what_is_due"


def _found(text, result, kind="answered"):
    steps = [{"tool": "find_facility_or_topic", "status": "ok", "result": result}]
    return {"accepted": True, "text": text, "kind": {"kind": kind}, "steps": steps}


def test_a_general_answer_is_kept_only_when_the_records_say_it():
    ask = "How can I change the temperature?"
    topic = {"text": "Occupants cannot adjust the heating. Ring the estates helpdesk, who will."}
    ours = _found("Occupants cannot adjust the heating; the estates helpdesk will.", topic)
    assert fa._only_from_the_building(ask, ours, "general_guidance")["accepted"]
    known = _found("Fit a smart thermostat, bleed radiators and insulate loft pipework.", topic)
    left = fa._only_from_the_building(ask, known, "general_guidance")
    assert not left["accepted"] and "general question" in left["reason"]
    # The same text for a question of any other lane is judged elsewhere.
    assert fa._only_from_the_building(ask, known, "sensor_data")["accepted"]


def test_not_recorded_is_no_answer_to_a_general_question():
    nothing = _found("The building's records do not say.", {}, kind="not_in_model")
    assert not fa._only_from_the_building("How do fans work?", nothing, "general")["accepted"]
    for asked, kept in (
        ("Where can I find a barber shop?", True),
        ("I'm looking for a barber shop. Where is it?", True),
        ("How much does a barber earn?", False),
    ):
        looked_for = {"tool": "find_facility_or_topic", "status": "nothing_matched", "result": {}}
        got = {**nothing, "steps": [looked_for]}
        assert fa._only_from_the_building(asked, got, "general")["accepted"] is kept
        assert not fa._only_from_the_building(asked, nothing, "general")["accepted"]
    refused = _found("You may not see that.", {}, kind="not_permitted")
    assert fa._only_from_the_building("How do fans work?", refused, "general")["accepted"]
    looked = {
        "accepted": False,
        "declined_with": "I found nothing",
        "established": {"lookups_ran": 4},
    }
    assert not fa._says_what_it_looked_for("How do fans work?", looked, "general")["accepted"]


def test_an_order_about_ones_own_alert_goes_to_the_alert_lane(on):
    """ "Delete it please" was read as an order, and then sent on as a change to a record."""
    from orchestrator.services.agent import watch

    order = {watch.ORDERS_KEY: [["stop_alerts", {"ids": ["a1"]}]]}
    asked, why = fa.wanted("alert", "alert_mgmt", "Delete it please", order)
    assert not asked and "alert of the person" in why
    assert "capability lane" in fa.wanted("alert", "alert_mgmt", "Delete it please", {})[1]
