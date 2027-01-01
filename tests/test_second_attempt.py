"""A second attempt is made only on an unestablished refusal, and is not taken at its word.

Plan of 24 December 2026, W2. The model and the tools are scripted; the claim binder is the
real one, because whether a figure is in a tool result is the whole acceptance test.
"""

import asyncio
import json
from typing import Any, Dict

import pytest

from orchestrator.services.agent import loop
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import toolbox as tb

pytestmark = pytest.mark.unit

UNESTABLISHED = {"kind": "did_not_answer", "established": False, "why": "the text declines"}
QUESTION = "What was the average temperature in Room 7.31 on 11 August 2026 from 9am to 12pm?"
READINGS = {
    "status": tb.OK,
    "place": "Room 7.31",
    "quantity": "temperature",
    "unit": "°C",
    "from": "2026-08-11 09:00:00",
    "to": "2026-08-11 12:00:00",
    "readings": 36,
    "average": 22.61,
    "highest": 23.9,
    "lowest": 21.4,
    "_series": ["wide_db"],
}


def run(coro):
    return asyncio.run(coro)


def call(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": "c1", "function": {"name": name, "arguments": json.dumps(arguments)}}


class Model:
    def __init__(self, *script):
        self.script = list(script)

    async def __call__(self, messages, tools, force_answer=False, **_):
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return {"finish_reason": "stop", "content": "", "tool_calls": [], **step}


class Tools:
    def __init__(self, **results):
        self.results = results

    async def call(self, name, arguments):
        return self.results.get(name, {"status": tb.NOTHING_MATCHED})


def attempt(model, tools, bus=None, deadline_s=300.0):
    return run(
        sa.run(
            QUESTION,
            bus or {},
            "the text declines",
            toolbox=tools,
            generate=model,
            deadline_s=deadline_s,
            now_local="2026-08-12 10:00 (Wednesday)",
        )
    )


READ = {
    "tool_calls": [
        call(
            "read_period",
            {
                "place": "Room 7.31",
                "quantity": "temperature",
                "start": "2026-08-11T09:00",
                "end": "2026-08-11T12:00",
            },
        )
    ]
}


# --- when ---------------------------------------------------------------------------------------


def test_it_is_off_unless_the_flag_is_set():
    from shared.config import Settings

    assert Settings.model_fields["SECOND_ATTEMPT_ENABLED"].default is False


@pytest.mark.parametrize(
    "kind, bus, expected",
    [
        (UNESTABLISHED, {}, True),
        # An established refusal is left alone: a second look can only add a wrong answer.
        ({"kind": "not_in_model", "established": True, "why": "referent gate"}, {}, False),
        ({"kind": "no_rows_in_window", "established": True, "why": "lane"}, {}, False),
        ({"kind": "not_permitted", "established": True, "why": "policy"}, {}, False),
        ({"kind": "needs_a_choice", "established": True, "why": "asked back"}, {}, False),
        ({"kind": "answered", "established": True, "why": ""}, {}, False),
        ({"kind": "answered_in_part", "established": False, "why": ""}, {}, False),
        (UNESTABLISHED, {"cache_hit": True}, False),
        (None, {}, False),
        ({}, {}, False),
    ],
)
def test_only_an_unestablished_refusal_gets_a_second_attempt(kind, bus, expected):
    assert sa.wanted(kind, bus, "sensor_data")[0] is expected


@pytest.mark.parametrize("lane", sorted(sa.ELIGIBLE_LANES))
def test_lanes_that_answer_by_lookup_are_eligible(lane):
    assert sa.wanted(UNESTABLISHED, {}, lane)[0] is True


@pytest.mark.parametrize(
    "lane",
    [
        "control",  # an action declined on purpose
        "privacy_refusal",  # a refusal that IS the answer
        "maintenance",  # a report taken, not a question
        "complaint",
        "scope_boundary",
        "clarification",
        "greeting",
        "general",
        "export",  # wants a file
        "visualization",  # wants a chart
        "trend",  # may want a forecast
        "compliance",  # wants a verdict against a standard no tool holds
        "",
    ],
)
def test_lanes_that_decline_report_or_produce_are_never_looked_at_again(lane):
    made, why = sa.wanted(UNESTABLISHED, {}, lane)
    assert made is False and "does not answer by lookup" in why


@pytest.mark.parametrize(
    "bus",
    [
        {"privacy_refusal_result": {"formatted_response": "I can't say where a person is."}},
        {"control_result": {"declined": True}},
        {"report_intake_result": {"ticket": "R-1"}},
        {"disclosure_decision": {"refused": True}},
        {"applied_policies": ["bldg:OccupantPolicy (restrict: k-floor)"]},
        {"sql_result": {"success": False, "denied_by_policy": "bldg:OccupantPolicy"}},
        {"sparql_result": {"denied_by_policy": "bldg:OccupantPolicy"}},
    ],
)
def test_a_turn_a_rule_decided_is_never_looked_at_again(bus):
    """Read from what the turn recorded: such a refusal's WORDING looks like any other."""
    made, why = sa.wanted(UNESTABLISHED, bus, "sensor_data")
    assert made is False and why == sa.refused_by_a_rule(bus)


def test_a_turn_no_rule_touched_is_not_taken_for_one():
    assert sa.refused_by_a_rule({"sql_result": {"success": True, "rows": []}}) == ""
    assert sa.refused_by_a_rule({"disclosure_decision": {"refused": False}}) == ""
    assert sa.refused_by_a_rule(None) == ""


def test_a_lookup_a_policy_refused_ends_the_attempt_in_words_that_are_not_the_models():
    refused = {
        "status": tb.NOT_PERMITTED,
        "note": "a policy does not allow this reader these readings: room-level occupancy "
        "needs at least 5 sensors",
    }
    # The model, told "not permitted", answers anyway from a lookup that was allowed.
    model = Model(
        READ,
        {"tool_calls": [call("query_records", {"register": "access events"})]},
        {"content": "From the door log, 14 people entered Room 7.31 that morning."},
    )
    tools = Tools(read_period=refused, query_records={"status": tb.OK, "matched": 14, "rows": []})
    before = sa.counts()["refused_by_policy"]
    out = attempt(model, tools)
    assert out["accepted"] is True
    assert out["kind"]["kind"] == "not_permitted" and out["kind"]["established"] is True
    assert out["text"] == (
        "I can't give you those readings with your access to this building. Room-level "
        "occupancy needs at least 5 sensors."
    )
    assert "14" not in out["text"] and "door log" not in out["text"]
    assert out["steps"] == [] and out["claim_binding"] is None  # nothing gathered is evidence
    assert sa.counts()["refused_by_policy"] == before + 1


def test_time_left_is_the_deadline_less_what_the_stages_took():
    bus = {"lane_outcomes": [{"lane": "dialogue", "duration_ms": 40000}, {"duration_ms": 95000}]}
    assert sa.seconds_left(bus, 300) == 300 - 135 - sa._MARGIN_S
    assert sa.seconds_left({}, 300) == 300 - sa._MARGIN_S


def test_with_too_little_time_left_no_attempt_is_made():
    before = sa.counts()
    bus = {"lane_outcomes": [{"lane": "sparql", "duration_ms": 250000}]}
    out = attempt(Model(), Tools(), bus=bus)
    assert out["ran"] is False and out["accepted"] is False and "deadline" in out["reason"]
    assert sa.counts()["skipped_no_time"] == before["skipped_no_time"] + 1
    assert sa.also_looked_sentence(out) == ""


def test_time_the_calling_step_has_already_used_counts_against_what_is_left():
    """The response step's own time is not on the bus until it ends."""
    bus = {"lane_outcomes": [{"lane": "sparql", "duration_ms": 200000}]}  # 75 s left by the bus
    out = run(
        sa.run(
            QUESTION,
            bus,
            toolbox=Tools(),
            generate=Model(),
            deadline_s=300.0,
            now_local="now",
            spent_in_this_step_s=50.0,  # 25 s really left: too little
        )
    )
    assert out["ran"] is False and "only 25s" in out["reason"]


# --- whether ------------------------------------------------------------------------------------


def test_an_answer_whose_figures_are_in_the_tool_results_replaces_the_first():
    model = Model(READ, {"content": "The average temperature in Room 7.31 was 22.61 °C."})
    out = attempt(model, Tools(read_period=READINGS))
    assert out["accepted"] is True and out["text"].endswith("22.61 °C.")
    assert out["kind"]["kind"] == "answered" and out["kind"]["established"] is True
    assert out["binding"]["unbound_figures"] == 0 and out["tool_calls"] == 1
    assert out["steps"] and out["steps"][0]["tool"] == "read_period"


def test_a_figure_no_lookup_returned_keeps_the_first_answer():
    model = Model(READ, {"content": "The average temperature in Room 7.31 was 25.37 °C."})
    before = sa.counts()["rejected_unbound_figure"]
    out = attempt(model, Tools(read_period=READINGS))
    assert out["accepted"] is False and out["text"] == ""
    assert "25.37" in out["reason"] and out["steps"] == []
    assert sa.counts()["rejected_unbound_figure"] == before + 1
    assert "temperature in Room 7.31 from 2026-08-11T09:00" in sa.also_looked_sentence(out)


def test_a_figure_no_lookup_returned_can_be_put_right_and_is_counted():
    """BUG-1852. The second text passes the same check the first failed, or is refused as it was."""
    before = sa.counts()
    wrong = {"content": "It averaged 22.61 °C, above the 18 °C limit."}
    out = attempt(
        Model(READ, wrong, {"content": "It averaged 22.61 °C."}), Tools(read_period=READINGS)
    )
    assert out["accepted"] is True and out["text"] == "It averaged 22.61 °C."
    assert "18" in out["told_to_correct"] and "18" in sa.summary(out)["told_to_correct"]
    again = attempt(Model(READ, wrong, wrong), Tools(read_period=READINGS))
    assert again["accepted"] is False and "18" in again["reason"]
    after = sa.counts()
    assert after["told_to_correct"] == before["told_to_correct"] + 2
    assert after["corrected"] == before["corrected"] + 1


def test_a_question_back_after_a_lookup_is_a_question_back():
    """Asked where the nearest toilet is, the loop found them all and asked which floor."""
    found = {"status": tb.OK, "matched": 12, "facts": []}
    look = {"tool_calls": [call("find_facility_or_topic", {"text": "toilet"})]}
    out = attempt(
        Model(look, {"content": "Which floor are you on?"}), Tools(find_facility_or_topic=found)
    )
    assert out["accepted"] is True and out["kind"]["kind"] == "needs_a_choice"


def test_an_answer_given_without_any_lookup_is_not_accepted():
    out = attempt(Model(*[{"content": "It was about 22 °C."}] * 2), Tools())  # told once to look
    assert out["accepted"] is False and "without a lookup" in out["reason"]


def test_lookups_that_did_not_run_establish_nothing():
    failed = {"status": tb.FAILED, "error": "store unreachable"}
    model = Model(READ, {"content": "There are no readings for that room."})
    out = attempt(model, Tools(read_period=failed))
    assert out["accepted"] is False and sa.also_looked_sentence(out) == ""


def test_a_typed_nothing_from_a_lookup_that_ran_replaces_an_untyped_refusal():
    empty = {"status": tb.NO_ROWS, "place": "Room 7.31", "note": "holds no reading then"}
    model = Model(READ, {"content": "Room 7.31's temperature series has no reading that morning."})
    out = attempt(model, Tools(read_period=empty))
    assert out["accepted"] is True
    assert out["kind"] == {
        "kind": "no_rows_in_window",
        "established": True,
        "why": "a direct lookup found the series and no reading in the window",
    }


def test_an_answer_that_ends_on_a_failed_lookup_keeps_the_first_and_says_what_was_looked_at():
    """One lookup found nothing and the next did not run: that establishes nothing in between."""
    nothing = {"status": tb.NOTHING_MATCHED, "register_title": "Service visit", "rows": []}
    model = Model(
        {"tool_calls": [call("query_records", {"register": "service visits"})]},
        {"content": "It was 44 days ago."},
    )
    out = attempt(model, Tools(query_records=nothing))
    assert out["accepted"] is False and "no lookup returned" in out["reason"]
    assert sa.also_looked_sentence(out) == (
        "\n\n_I also looked directly at the Service visit register, and that did not give an "
        "answer either._"
    )


def test_a_place_that_does_not_measure_it_is_a_typed_nothing():
    absent = {"status": tb.NOTHING_MATCHED, "note": "Room 7.31 has no sensor for radon"}
    model = Model(READ, {"content": "There is no radon sensor in Room 7.31."})
    out = attempt(model, Tools(read_period=absent))
    assert out["accepted"] is True and out["kind"]["kind"] == "not_in_model"


def test_what_was_shown_beside_a_condition_that_matched_none_is_an_answer():
    """The right date of the last inspection was counted among the refusals."""
    beside = {"status": tb.NOTHING_MATCHED, "rows": [], "fields": {"lastInspected": ["2026-01-22"]}}
    looks = {"tool_calls": [call("query_records", {"register": "assets"})]}
    for said, kind in (
        ("The extinguishers were last inspected on 2026-01-22.", "answered"),
        ("No inspection of them is recorded since 2026-01-22.", "not_in_model"),
    ):
        out = attempt(Model(looks, {"content": said}), Tools(query_records=beside))
        assert out["accepted"] is True and out["kind"]["kind"] == kind, said


@pytest.mark.parametrize(
    "text",
    [
        "Between 9 am and 12 pm the average was 22.61 °C.",
        "From 9:00 to 12:00 on 11 August 2026 the average was 22.61 °C.",
        "From 09:00 to 12:00 the average was 22.61 °C, and it did not exceed 25.5 °C.",
        "The 36 readings from 9:00 am average 22.61 °C.",
    ],
)
def test_repeating_the_questions_own_times_and_limits_is_not_a_claim(text):
    """BUG-1762: nine right answers were rejected for these, and nothing wrong was."""
    question = QUESTION.replace("?", " and did it exceed 25.5 °C?")
    steps = [{"arguments": {"start": "2026-08-11T09:00"}, "result": READINGS}]
    assert sa.bind(text, steps, question)["unbound"] == []


@pytest.mark.parametrize("gap", [" ", "\u2009", "\u202f", "\u00a0", "-", ""])
def test_a_recorded_telephone_number_is_held_however_it_is_spaced(gap):
    """The gas emergency number was sent back as a figure no lookup gave, and was taken out."""
    steps = [
        {
            "tool": "find_topic",
            "status": "ok",
            "arguments": {"words": "gas"},
            "result": {"topics": [{"says": "Leave, then ring 0800 111 999 from outside."}]},
        }
    ]
    said = gap.join(["0800", "111", "999"])
    held = sa.bind(f"Leave and ring {said} from outside.", steps, "I smell gas")
    assert held["unbound_figures"] == 0
    wrong = sa.bind("Leave and ring 0800\u2009111\u2009888.", steps, "I smell gas")
    assert wrong["unbound_figures"] >= 1


@pytest.mark.parametrize(
    "said", ["24 Dec 17:00 to 4 Jan 07:00", "24 December to January 4th", "the 24th of December"]
)
def test_a_recorded_day_is_held_when_it_is_said_without_its_year(said):
    """A closure was taken out of an answer for the 24 of "24 Dec"."""
    closed = {"from": "2026-12-24 17:00", "to": "2027-01-04 07:00"}
    steps = [{"arguments": {}, "result": {"status": tb.OK, "closed": closed}}]
    assert not sa.bind(f"The building is closed, {said}.", steps, "Can I sit here?")["unbound"]
    assert sa.bind("It is closed until 9 January.", steps, "Can I sit here?")["unbound"]


def test_a_count_written_with_a_thin_space_is_one_figure():
    steps = [{"arguments": {}, "result": {"status": tb.OK, "readings": 45288}}]
    text = "The series holds 45\u202f288 readings."
    assert sa.bind(text, steps, "How many readings are there?")["unbound"] == []


def test_the_rest_of_a_period_read_in_part_is_no_new_figure():
    """ "There is no reading for the other 94 %" cost the answer about a day's water."""
    covers = "6% of the period; the rest has no reading"
    steps = [
        {"result": {"status": "ok", "total": 403.3, "total_unit": "L", "total_covers": covers}}
    ]
    said = "403.3 L were counted; the other {} % of the day has no reading."
    assert sa.bind(said.format(94), steps, "How much water today?")["unbound"] == []
    assert sa.bind(said.format(81), steps, "How much water today?")["unbound"]


def test_a_figure_from_nowhere_is_still_caught_beside_repeated_ones():
    steps = [{"arguments": {"start": "2026-08-11T09:00"}, "result": READINGS}]
    out = sa.bind("From 9:00 to 12:00 the average was 27.4 °C.", steps, QUESTION)
    assert out["unbound_figures"] == 1 and "27.4" in out["unbound"][0]


@pytest.mark.parametrize("said", ["2:55 p.m.", "2:55 pm", "14:55", "2:55", "14:55:13"])
def test_a_time_a_lookup_returned_may_be_said_either_way(said):
    """A lookup writes 14:55:13; a right answer was handed to the lane for saying 2:55."""
    result = {**READINGS, "highest_at": "2026-08-11T14:55:13"}
    steps = [{"arguments": {}, "result": result}]
    assert not sa.bind(f"It peaked at 23.9 °C at {said}.", steps, "When?")["unbound_figures"]
    assert sa.bind("It peaked at 23.9 °C at 3:40 pm.", steps, "When?")["unbound_figures"] == 1


@pytest.mark.parametrize(
    "period, known",
    [
        ("between 1 pm and 5 pm", True),
        ("from 1\u20135 pm", True),
        ("from 1 to 5 pm", True),
        ("from 13:00 to 17:00", True),
        ("between 1 p.m. and 5 p.m.", True),
        ("between 1 pm and 6 pm", False),
        ("between 1 am and 5 am", False),
        ("from 11 to 5 pm", False),
    ],
)
def test_a_follow_up_may_state_the_period_it_looked_up(period, known):
    """BUG-1808: "I meant Room 3.56" names no hours, and the right answer was rejected for "5"."""
    arguments = {"place": "Room 3.56", "start": "2026-09-02T13:00", "end": "2026-09-02T17:00"}
    steps = [{"arguments": arguments, "result": {"status": tb.OK, "average": 49.8152}}]
    text = f"Room 3.56 averaged 49.8 % {period} on 2 September 2026."
    out = sa.bind(text, steps, "I should have said Room 3.56, not that room.")
    assert (out["unbound_figures"] == 0) is known, out["unbound"]


@pytest.mark.parametrize("dash", ["-", "\u2010", "\u2011", "\u2013", "\u2014", " \u2013 "])
def test_a_range_is_two_figures_and_not_a_negative_one(dash):
    """BUG-1863: "20.0-26.0 °C" was read as minus 26, and a right answer refused for it."""
    result = {**READINGS, "recommended_range": {"from": 20.0, "to": 26.0}}
    steps = [{"arguments": {}, "result": result}]
    text = f"It averaged 22.61 °C, inside the recommended 20.0{dash}26.0 °C."
    assert sa.bind(text, steps, "Is it warm?")["unbound"] == []
    wrong = f"It averaged 22.61 °C, inside the recommended 20.0{dash}28.0 °C."
    assert sa.bind(wrong, steps, "Is it warm?")["unbound"] == ["28.0 °C"]


@pytest.mark.parametrize("said", ["30 % \u2013 60 %", "30%-60%", "30 % \u201160 %"])
def test_a_range_with_its_unit_said_twice_is_a_range(said):
    """The answer to "it's so dry up here" was refused for a figure of -60 %."""
    result = {**READINGS, "recommended_range": {"from": 30.0, "to": 60.0}}
    steps = [{"arguments": {}, "result": result}]
    text = f"It averaged 22.61, inside the recommended {said}."
    assert sa.bind(text, steps, "Is it dry?")["unbound"] == []


@pytest.mark.parametrize("kept", ["2026-12-16", "2026-12", "14:00-15:00", "WO-016", "Zone 5-02a"])
def test_a_date_a_time_and_a_code_are_not_ranges(kept):
    assert sa._ranges_in_words(f"See {kept} for it.") == f"See {kept} for it."


INSPECTED = [
    {
        "tool": "find_record",
        "status": tb.OK,
        "arguments": {"name": "passenger lift"},
        "result": {
            "status": tb.OK,
            "records": [{"lastVisited": "2026-06-16", "inspectionIntervalDays": "180"}],
        },
    }
]


@pytest.mark.parametrize(
    "said, held",
    [
        ("It was last inspected on 2026-06-16.", True),
        ("It was last inspected on 16 June 2026.", True),
        # The recorded date and the recorded interval: the day the inspection fell due.
        ("The next was due on 2026-12-13, so today, 2026-12-25, it is 12 days overdue.", True),
        ("The next was due on 13 December 2026.", True),
        # 2026, 12 and 16 all stand in the question or the record; the date does not (BUG-1865).
        ("The next was due on 2026-12-16.", False),
        ("The next was due on 16\u202fDecember 2026.", False),
        ("It is 20 days overdue.", False),
    ],
)
def test_a_date_is_checked_whole(said, held):
    asked = "Is the lift inspected on 2026-06-16 overdue on 25 December? I have 12 lifts, 16 doors."
    out = sa.bind(said, INSPECTED, asked, today="2026-12-25")
    assert (out["unbound_figures"] == 0) is held, out["unbound"]


QUIET = {
    "status": tb.NOTHING_MATCHED,
    "needs": [{"need": "noise below 30 dB", "rooms_that_meet_it": 0}],
}


@pytest.mark.parametrize(
    "asked, stated, result, made_up",
    [
        # The model asked for noise below 30 and told the person it was their limit (BUG-1876).
        ("Is there a quiet room?", "", QUIET, "30"),
        ("Is there a room below 30 dB?", "", QUIET, ""),
        ("Is there a quiet room?", "The limit you gave was 30 dB.", QUIET, ""),
        ("Is there a room under thirty decibels?", "", QUIET, ""),
        ("Is there a quiet room?", "", {**QUIET, "recommended_range": {"to": 30.0}}, ""),
    ],
)
def test_a_limit_is_the_persons_or_the_buildings_and_never_the_models(
    asked, stated, result, made_up
):
    arguments = {"readings": [{"quantity": "noise", "below": 30}]}
    steps = [{"tool": "find_rooms", "arguments": arguments, "result": result, "status": "x"}]
    said = "No room is below the 30 dB you specified."
    assert sa.limit_nobody_gave(said, steps, asked, stated) == made_up
    assert (sa.bind(said, steps, asked, stated)["unbound_figures"] > 0) is bool(made_up)
    assert ("ask for the best" in sa.objection_to(said, steps, asked, stated)) is bool(made_up)
    assert sa.limit_nobody_gave("No room is quiet enough.", steps, asked, stated) == ""


@pytest.mark.parametrize(
    "said, passes",
    [
        # 16,198.77 is the answer before's and 8,523.56 this turn's lookup (BUG-1879)
        ("It was 16,198.77 kWh, 7,675.21 kWh more than the 8,523.56 kWh before it (90 %).", True),
        ("It was 8,523.56 kWh, 47.4 % less than the 16,198.77 kWh of last week.", True),
        ("It was 8,523.56 kWh, 90 % less than the 16,198.77 kWh of last week.", False),
        ("It was 16,198.77 kWh, 7,875.21 kWh more than the 8,523.56 kWh before it.", False),
        ("It was 7,675.21 kWh more than the week before.", False),  # nothing to check it by
        ("It was 16,198.77 kWh, 7,675.21 kWh more than the 8,523.99 kWh before it.", False),
    ],
)
def test_a_difference_worked_out_from_two_figures_given_is_checked(said, passes):
    step = {
        "tool": "read_period",
        "arguments": {"place": "the building", "quantity": "electricity"},
        "result": {"status": tb.OK, "total": 8523.56, "unit": "kWh"},
        "status": tb.OK,
    }
    held = sa.bind(said, [step], "How does that compare?", "We used 16,198.77 kWh.")
    assert (held["unbound_figures"] == 0) is passes, held["unbound"]


@pytest.mark.parametrize(
    "said, wrong",
    [
        # Both figures were in the results, and the advice was about air within the limit.
        ("The average is **922 ppm**, just above the recommended limit of **1000 ppm**.", True),
        ("The average is 922 ppm, below the recommended limit of 1000 ppm.", False),
        ("It is 1,050 ppm, within the limit of 1,000 ppm.", True),
        ("At 27.1 °C, which is inside the recommended range of 20–26 °C.", True),
        ("At 24.02 °C, comfortably inside the range of 20.0–26.0 °C.", False),
        ("At 27.1 °C, inside the Standard 26 range (20.0–26.0 °C).", True),
        ("At 25 °C, outside the range of 20 to 26 °C.", True),
        # The figure before "above" is a difference, another subject's, or in another unit.
        ("It was 22 °C, 2 °C above the usual 20 °C.", False),
        ("It averages 922 ppm, with peaks above 1000 ppm.", False),
        ("It is 922 ppm but was above 1000 ppm at noon.", False),
        ("Noise is 49 dB, below the 30 % of last week.", False),
        ("It is 22 °C, higher than yesterday by 25 °C.", False),
        ("It lasted 2 hours, more than 3 hours in all.", False),
    ],
)
def test_a_comparison_its_own_figures_contradict_is_not_sent(said, wrong):
    assert bool(sa.wrong_way_round(said)) is wrong
    step = {
        "tool": "read_now",
        "arguments": {},
        "result": {"status": tb.OK, "figures": [922, 1000, 1050, 27.1, 20, 26, 24.02, 25, 22, 2,
                                                49, 30, 3]},
        "status": tb.OK,
    }  # fmt: skip
    assert ("other way round" in sa.objection_to(said, [step], "How is it?")) is wrong
    assert (sa.bind(said, [step], "How is it?")["unbound_figures"] > 0) is wrong


def test_a_total_read_in_part_is_not_subtracted_from_a_whole_one():
    """The week before held half its readings, and "90 % more" was the model's own sum."""
    half = {"status": tb.OK, "total": 8523.56, "total_covers": "51% of the period"}
    step = {"tool": "read_period", "arguments": {}, "result": half, "status": tb.OK}
    said = "It was 16,198.77 kWh, 7,675.21 kWh (90 %) more than the 8,523.56 kWh before it."
    earlier = "We used 16,198.77 kWh."
    objection = sa.objection_to(said, [step], "How does that compare?", earlier)
    assert "7,675.21" in objection and "per day" in objection
    # Nor when both were looked up in this turn, where the binder itself allows a difference.
    both = [step, {**step, "result": {"status": tb.OK, "total": 16198.77}}]
    assert "per day" in sa.objection_to(said, both, "How does that compare?")
    told = (
        "It was 16,198.77 kWh against 8,523.56 kWh, but the earlier week has 51 % of its readings."
    )
    assert sa.objection_to(told, both, "How does that compare?") == ""


def test_a_count_of_the_rows_the_answer_lists_is_not_a_claim():
    result = {"status": tb.OK, "rooms": [{"room": f"Room 7.{n}"} for n in range(31, 36)]}
    listed = "\n".join(f"- Room 7.{n}" for n in range(31, 36))
    steps = [{"arguments": {}, "result": result}]
    assert sa.bind(f"The 5 rooms are:\n{listed}", steps, "Which rooms?")["unbound"] == []
    assert sa.bind(f"The 9 rooms are:\n{listed}", steps, "Which rooms?")["unbound"] == ["9"]
    table = "| Room |\n|---|\n" + "\n".join(f"| Room 7.{n} |" for n in range(31, 36))
    assert sa.bind(f"The 5 rooms are:\n{table}", steps, "Which rooms?")["unbound"] == []


def test_a_floor_a_lookup_counted_by_may_be_named():
    """ "Floor 5 has the most, with 70" was refused: the floors were the keys of the count."""
    result = {"status": tb.OK, "sensors_per_floor": {"floor 4": 41, "floor 5": 70}}
    steps = [{"arguments": {}, "result": result}]
    assert sa.bind("Floor 5 has the most, with 70.", steps, "Which has most?")["unbound"] == []
    assert sa.bind("Floor 6 has the most, with 70.", steps, "Which has most?")["unbound"] == ["6"]


def test_opening_hours_written_with_a_dash_are_the_hours_a_lookup_gave():
    steps = [{"arguments": {}, "result": {"status": tb.OK, "answer": "Open 08:00\u201316:30."}}]
    assert sa.bind("It is open 08:00\u201316:30.", steps, "When is it open?")["unbound"] == []


def _found_another(answer, held=None):
    held = held or {"label": "Gas boiler 1", "lastInspected": "2026-06-24"}
    steps = [
        {"tool": "find_record", "arguments": {"name": "biomass boiler"}, "status": tb.NOT_FOUND,
         "result": {"status": tb.NOT_FOUND}},
        {"tool": "find_record", "arguments": {"name": "boiler"}, "status": tb.OK,
         "result": {"status": tb.OK, "records": [held]}},
    ]  # fmt: skip
    return sa.name_not_found(steps, answer)


def test_another_things_date_is_not_given_as_the_one_that_was_not_found():
    """BUG-1801: "biomass boiler" was not found, "boiler" was, and its date was given for it."""
    assert _found_another("The biomass boiler was last inspected on 24 June 2026.")
    assert not _found_another("Gas boiler 1 was last inspected on 24 June 2026.")
    assert not _found_another(
        "The records hold no biomass boiler. Gas boiler 1 was last inspected on 24 June 2026."
    )
    both = {"label": "Biomass boiler", "lastInspected": "2026-06-24"}
    assert not _found_another("The biomass boiler was last inspected on 24 June 2026.", both)


def test_asking_which_of_several_places_is_an_answer_of_its_own_kind():
    several = {"status": tb.AMBIGUOUS, "candidates": [{"name": "A"}, {"name": "B"}]}
    model = Model(READ, {"content": "Which one do you mean, A or B?"})
    out = attempt(model, Tools(read_period=several))
    assert out["accepted"] is True and out["kind"]["kind"] == "needs_a_choice"


def test_a_provider_failure_keeps_the_first_answer_and_is_counted():
    before = sa.counts()["provider_failed"]
    out = attempt(Model(RuntimeError("gateway down")), Tools())
    assert out["accepted"] is False and out["outcome"] == loop.PROVIDER_FAILED
    assert sa.counts()["provider_failed"] == before + 1


def test_nothing_that_goes_wrong_inside_it_is_raised():
    class Broken:
        async def call(self, name, arguments):
            raise AssertionError("never reached")

    async def exploding(messages, tools, force_answer=False):
        raise KeyboardInterrupt()  # not an Exception: the loop cannot swallow it

    out = run(sa.run(QUESTION, {}, toolbox=Broken(), generate=None, deadline_s="not a number"))
    assert out["accepted"] is False and out["reason"].startswith("direct lookups failed")
    assert exploding is not None


# --- what the record under the answer then says ------------------------------------------------


def test_the_evidence_record_is_restated_for_an_accepted_answer():
    first = {
        "status": "not_assessable",
        "operation": "",
        "sources": [{"source_id": "ontology", "label": "Building model", "kind": "building_model"}],
        "access_tier": "occupant",
        "not_assessable_reason": "the lane returned nothing",
    }
    model = Model(READ, {"content": "The average temperature in Room 7.31 was 22.61 °C."})
    accepted = attempt(model, Tools(read_period=READINGS))
    record = sa.amend_evidence_record(first, accepted)
    assert (record["status"], record["operation"]) == ("calculated", "calculation")
    assert record["not_assessable_reason"] == "" and record["access_tier"] == "occupant"
    assert [s["source_id"] for s in record["sources"]] == ["store:wide_db"]
    assert record["source_tier"] == "measurement"
    assert "after the first attempt did not answer" in record["analysis_method"]
    assert len(record["looked_up"]) == 1 and "Room 7.31" in record["looked_up"][0]
    from orchestrator.services.answer_provenance import render

    assert f"**Looked up:** {record['looked_up'][0]}" in render(record, inline=True)
    assert "Looked up" not in render(first)  # a lane that made no lookups names none
    assert first["status"] == "not_assessable"  # the first record is not edited in place


def test_a_typed_nothing_is_recorded_as_not_assessable_with_its_reason():
    attempt_record = {
        "accepted": True,
        "kind": {"kind": "not_in_model", "established": True, "why": "x"},
        "reason": "a direct lookup did not find what was named in the building model",
        "steps": [{"tool": "find_places", "status": tb.NOT_FOUND, "result": {}}],
        "tool_calls": 1,
    }
    record = sa.amend_evidence_record({"sources": [{"source_id": "ontology"}]}, attempt_record)
    assert record["status"] == "not_assessable"
    assert "did not find" in record["not_assessable_reason"]
    assert record["sources"] == [{"source_id": "ontology"}]  # nothing returned, nothing replaced


def test_what_was_looked_at_is_in_a_readers_words_and_each_thing_once():
    here = {"place": "Room 7.31", "quantity": "co2"}
    steps = [
        {"tool": "read_now", "status": tb.OK, "arguments": here},
        {"tool": "read_now", "status": tb.OK, "arguments": here},
        {"tool": "find_record", "status": tb.NOT_FOUND, "arguments": {"name": "north gate"}},
        {
            "tool": "query_records",
            "status": tb.OK,
            "arguments": {},
            "result": {"register_title": "Service visit"},
        },
        {"tool": "search_documents", "status": tb.FAILED, "arguments": {"query": "x"}},
    ]
    assert sa.looked_at(steps) == [
        "the newest co2 reading in Room 7.31",
        "records named “north gate”",
        "the Service visit register",
    ]


def test_a_check_that_could_not_run_does_not_let_the_answer_through():
    """Fails closed: this decides whether a model's answer replaces the pipeline's."""
    out = {"outcome": loop.ANSWERED, "established": {"found": True, "lookups_ran": 2}}
    verdict = sa.decide(out, {"checked": False, "unbound_figures": 0})
    assert verdict["accepted"] is False and "could not be checked" in verdict["reason"]


def test_the_sentence_goes_at_the_end_of_the_answer_before_its_footers():
    text = "I could not find that.\n\n---\n**You might also ask:** x\n\n---\n*Sources: `y`*"
    out = sa.with_sentence(text, "\n\n_I also looked directly at z._")
    assert out.startswith("I could not find that.\n\n_I also looked directly at z._\n\n---\n")
    assert sa.with_sentence("Plain.", "\n\n_More._") == "Plain.\n\n_More._"
    assert sa.with_sentence(text, "") == text


def test_what_is_returned_with_the_answer_holds_no_rows():
    model = Model(READ, {"content": "The average temperature in Room 7.31 was 22.61 °C."})
    record = attempt(model, Tools(read_period=READINGS))
    assert record["steps"] and isinstance(record["claim_binding"], dict)
    shown = sa.summary(record)
    assert "steps" not in shown and "claim_binding" not in shown and "text" not in shown
    assert shown["accepted"] is True and shown["binding"]["unbound_figures"] == 0
    assert "report" not in shown["binding"]


DAILY = {
    "tool": "read_over_time",
    "status": tb.OK,
    "arguments": {"start": "2026-12-14", "end": "2026-12-20"},
    "result": {
        "status": tb.OK,
        "unit": "kWh",
        "buckets": [
            {"start": f"2026-12-{day}", "value": 192.0 if day > 18 else 415.7}
            for day in range(14, 21)
        ],
    },
}


@pytest.mark.parametrize(
    "said",
    [
        "192.0 kWh on 19 and 20 Dec.",
        "192.0 kWh on 19\u201320 December.",
        "192.0 kWh on 19 \u2013 20 Dec 2026.",
        "192.0 kWh at the weekend (19/20 Dec).",
        "From 19 to 20 December it was 192.0 kWh.",
        "On Sat 19 and Sunday the 20th it was 192.0 kWh.",
    ],
)
def test_days_a_lookup_gave_may_be_named_as_a_range(said):
    """ "19\u201320 December" was sent back twice for a 19 that no lookup gave."""
    assert sa.bind(said, [DAILY], "Show me the daily electricity use")["unbound"] == []


@pytest.mark.parametrize(
    "said, loose",
    [
        ("192.0 kWh on 22\u201323 December.", ["22", "23"]),
        ("On Sat 18 it was 192.0 kWh.", ["18"]),  # the 18th was a Friday
        ("It was 19 \u00b0C.", ["19 \u00b0C"]),
    ],
)
def test_days_no_lookup_gave_are_still_figures(said, loose):
    assert sa.bind(said, [DAILY], "Show me the daily electricity use")["unbound"] == loose


# --- wiring --------------------------------------------------------------------------------------


def _response_node_source() -> str:
    import inspect

    from orchestrator.workflow._orchestrator import WorkflowOrchestrator

    # The end of the step is shared with the loop's own answers, so it is a method.
    return inspect.getsource(WorkflowOrchestrator._response_node) + inspect.getsource(
        WorkflowOrchestrator._finish_response
    )


def test_the_attempt_is_made_after_the_kind_is_stamped_and_before_the_panel():
    src = _response_node_source()
    made = src.index("await _second.run(")
    assert src.index('state.intermediate_results["answer_kind"] = _answer_kind') < made
    assert made < src.index("_render_evidence(") < src.index("state.messages.append(")


def test_nothing_is_attempted_unless_the_flag_is_on_and_the_kind_asks_for_it():
    src = _response_node_source()
    start = src.index("# Plan of 24 December 2026, W2")
    block = src[start : src.index("# D11 (QA-trial plan", start)]
    assert "if _second.enabled(" in block and 'else (False, "")' in block
    assert block.index("_second.wanted(") < block.index("await _second.run(")
    assert "[second_attempt] skipped" in block  # fails open: the first answer is still sent


def test_an_accepted_answer_restates_the_record_under_it():
    src = _response_node_source()
    start = src.index("# Plan of 24 December 2026, W2")
    block = src[start : src.index("# D11 (QA-trial plan", start)]
    assert "_second.amend_evidence_record(" in block
    assert 'state.intermediate_results["claim_binding"] = _attempt["claim_binding"]' in block
    assert 'state.intermediate_results["answer_kind"] = _kind_now' in block


@pytest.mark.parametrize(
    "text, notes",
    [
        ("Need door clearances. No tool for that. I could not find any record.", True),
        ("Let's check the register. The lift is open.", True),
        ("We need to look at floor 3. It is 21 C.", True),
        ("No tool for that. The door width is not recorded.", True),
        ("The records do not say who needs it.", False),
        ("You need to book Room 7.31 first.", False),
        ("We have no record of it.", False),
    ],
)
def test_notes_to_itself_are_not_sent(text, notes):
    assert ("note to yourself" in sa.objection_to(text, [], "Does it fit?")) is notes


@pytest.mark.parametrize(
    "answer, turned",
    [
        (
            "- Store: 48.6 dB\n- Office: 48.9 dB\n\nThese levels are below the recommended 45 dB.",
            True,
        ),
        (
            "- Store: 41.2 dB\n- Office: 48.9 dB\n\nThese levels are below the recommended 45 dB.",
            False,
        ),
        ("- Store: 41.2 dB\n- Office: 43.0 dB\n\nThey are all below the 45 dB limit.", False),
        ("- Store: 48.6 dB\n\nThese are not below the recommended 45 dB.", False),
        ("The rooms read 850 ppm and 910 ppm. Both are above the recommended 1000 ppm.", True),
        ("The limit is 1000 ppm. These rooms are above 800 ppm.", False),
        ("It was 21.0 °C and 21.4 °C. These are higher than usual by 3 °C.", False),
    ],
)
def test_a_list_said_to_be_on_the_wrong_side_of_a_limit(answer, turned):
    assert bool(sa.wrong_way_round(answer)) is turned


LIT = [
    {
        "tool": "read_period",
        "status": tb.OK,
        "arguments": {"quantity": "light level", "place": "Room 1.01"},
        "result": {
            "status": tb.OK,
            "average": 715.28,
            "unit": "lux",
            "recommended_range": {
                "from": 300.0,
                "to": 750.0,
                "source": "CIBSE LG 7 (2022); SLL Code for Lighting (2022)",
            },
        },
    }
]


@pytest.mark.parametrize(
    "said, held",
    [
        # The number is part of the standard's name, not a figure (BUG-2207).
        ("It averaged 715.28 lux, inside the 300–750 lux of CIBSE LG 7 (2022).", True),
        ("It averaged 715.28 lux, inside the 300–750 lux of CIBSE\u202fLG\u202f7 (2022).", True),
        ("It averaged 715.28 lux, inside the 300–750 lux of CIBSE LG 9.", False),
        ("It averaged 715.28 lux in 7 rooms, inside the range of CIBSE LG 7 (2022).", False),
        ("It averaged 715.28 lux, 7 lux above the range of CIBSE LG 7 (2022).", False),
        ("It averaged 715.28 lux. The Average 7 is not held.", False),
    ],
)
def test_a_standard_s_own_number_is_part_of_its_name(said, held):
    out = sa.bind(said, LIT, "And the light level there?", today="2026-12-25")
    assert (out["unbound_figures"] == 0) is held, out["unbound"]


@pytest.mark.parametrize(
    "said, sent",
    [
        ("24.46 °C at 12:03 am.", "24.46 °C at 12:03 pm."),
        ("24.46 °C at 12:03 a.m. that day", "24.46 °C at 12:03 p.m. that day"),
        ("between 11:45 and 12:15 AM", "between 11:45 and 12:15 PM"),
        ("24.46 °C at 12:03 pm.", "24.46 °C at 12:03 pm."),
        # Asked with, or in no lookup either way: not this correction's business.
        ("until 9:30 pm", "until 9:30 pm"),
        ("at 4:20 pm", "at 4:20 pm"),
    ],
)
def test_a_time_is_said_with_the_half_of_the_day_it_was_read_in(said, sent):
    """An answer about noon gave its highest reading "at 12:03 am" (BUG-2209)."""
    steps = [
        {
            "tool": "read_period",
            "status": tb.OK,
            "arguments": {"start": "2026-12-26T12:00", "end": "2026-12-26T12:00"},
            "result": {
                "from": "2026-12-26 11:45:00",
                "to": "2026-12-26 12:15:00",
                "highest_at": "2026-12-26 12:03:11",
                "opens": "09:30",
            },
        }
    ]
    assert sa.in_the_right_half(said, "at noon, not at 9:30 pm?", steps) == sent


@pytest.mark.parametrize(
    "said, wrong",
    [
        (
            "It was higher on **24 August 2026** (22.72 °C) than on **23 August 2026** (23.08 °C).",
            1,
        ),
        ("It was higher on 23 August 2026 (23.08 °C) than on 24 August 2026 (22.72 °C).", 0),
        ("Floor 2 was quieter (41.2 dB) than floor 5 (38.0 dB).", 1),
        ("Floor 5 was quieter (38.0 dB) than floor 2 (41.2 dB).", 0),
        ("Floor 5 was warmer (22.1 °C) than its air was humid (48 %).", 0),
    ],
)
def test_two_things_compared_stand_the_right_way_round(said, wrong):
    """23.08 °C was called lower than 22.72 °C (BUG-2211)."""
    assert bool(sa.wrong_way_round(said)) is bool(wrong)


@pytest.mark.parametrize(
    "asked, said, unsaid",
    [
        (
            "So on which day was it higher?",
            "The mean on Friday was 51.0 %. The mean on Saturday was 49.7 %.",
            True,
        ),
        (
            "So on which day was it higher?",
            "Friday: 51.0 %, against 49.7 % on Saturday, higher.",
            False,
        ),
        ("Which room is warmer?", "Room 1.01 at 22.1 °C; Room 1.02 is at 21.0 °C.", True),
        ("Which room is warmer?", "They are the same, 22.1 °C and 22.1 °C.", False),
        ("Which rooms are on floor 2?", "Room 2.01 (22.1 °C) and Room 2.02 (21 °C).", False),
        ("When is it higher than 25 °C?", "It has not been: 22.1 °C to 23 °C.", False),
    ],
)
def test_which_was_higher_is_answered_with_which(asked, said, unsaid):
    assert bool(sa.which_was_left_unsaid(asked, said)) is unsaid


@pytest.mark.parametrize(
    "said, sent",
    [
        ("Which rooms are open?\n\nRoom 1.01 is.", "Room 1.01 is."),
        ("Which rooms are open\nRoom 1.01 is.", "Room 1.01 is."),
        ("Which rooms are open?", "Which rooms are open?"),
        ("Room 1.01 is.\n\nWhich rooms are open?", "Room 1.01 is.\n\nWhich rooms are open?"),
    ],
)
def test_the_question_is_not_written_above_its_answer(said, sent):
    assert sa.without_the_question(said, "Which rooms are open?") == sent


@pytest.mark.parametrize(
    "said, held",
    [
        (
            "The two arrays gave 7,516 and 7,515 kWh, so at 0.233 kg CO2e a kWh it is 3,502 kg.",
            True,
        ),
        (
            "The two arrays gave 7,516 and 7,515 kWh, so at 0.233 kg CO2e a kWh it is 3,902 kg.",
            False,
        ),
        ("The first array gave 7,516 kWh: at 0.233 kg CO2e a kWh that is 1,751 kg.", True),
        ("The first array gave 7,516 kWh: at 0.233 kg CO2e a kWh, 1,751 kg (\u2248 1.8 t).", True),
        ("The first array gave 7,516 kWh: at 0.233 kg CO2e a kWh, 1,751 kg (\u2248 2.8 t).", False),
        # By a factor that the lookups do not hold, and of no emissions at all.
        ("The first array gave 7,516 kWh: at 0.412 kg CO2e a kWh that is 3,097 kg.", False),
        ("The first array gave 7,516 kWh, which at 0.233 a unit is 1,751 pounds.", False),
    ],
)
def test_emissions_are_an_energy_by_the_factor_of_the_building(said, held):
    """The right figure was thrown away as one no lookup gave, with the answer it stood in."""
    rows = {"status": "ok", "arrays": [{"kwh": 7516.0}, {"kwh": 7515.0}], "kg_per_kwh": 0.233}
    steps = [{"tool": "read_period", "arguments": {}, "status": "ok", "result": rows}]
    assert (sa.bind(said, steps, "What emissions did the panels avoid?")["unbound"] == []) is held


@pytest.mark.parametrize(
    "days, held", [(154, True), (155, True), (153, False), (156, False), (11, False)]
)
def test_how_long_a_job_has_been_open_is_counted_from_its_date_with_no_year(days, held):
    """ "30 Jul 14:46 | 154 days" was refused twice, and two minutes of work went with it."""
    job = {"id": "WO-7", "reported": "2026-07-30T14:46:00", "status": "open"}
    steps = [{"tool": "query_records", "arguments": {}, "status": "ok", "result": {"rows": [job]}}]
    said = f"WO-7 is open.\n\n| Job | Reported | Open for |\n|---|---|---|\n| WO-7 | 30 Jul 14:46 | {days} days |"
    loose = sa.bind(said, steps, "How long has each job been open?", today="2027-01-01")["unbound"]
    assert (loose == []) is held
