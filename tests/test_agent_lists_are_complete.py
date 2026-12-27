"""An answer that lists the records a lookup matched must name every one of them."""

import pytest

from orchestrator.services.agent import complete
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent.complete import (
    ground_floor_taken_for_another,
    only_how_many,
    rows_left_out,
)

pytestmark = pytest.mark.unit

ROWS = [
    {"id": "FN-03", "name": "Refuge point communication", "systemState": "degraded"},
    {"id": "FN-05", "name": "Laboratory spill response", "systemState": "degraded"},
    {"id": "FN-10", "name": "Lift recall and entrapment", "systemState": "degraded"},
    {"id": "FN-13", "name": "Roll call and accounting", "systemState": "degraded"},
]
QUESTION = "Which functions have the state 'degraded'?"


def _step(rows=ROWS, matched=None, where=None, tool="query_records"):
    return {
        "tool": tool,
        "status": "ok",
        "arguments": {"register": "X", "where": {"systemState": "degraded"}, **(where or {})},
        "result": {
            "status": "ok",
            "rows": rows,
            "matched": len(rows) if matched is None else matched,
        },
    }


THREE = (
    "The functions are:\n- **Refuge point communication** (FN\u201103)\n"
    "- Laboratory spill response (FN\u201105)\n- Lift recall and entrapment (FN\u201110)"
)


def test_the_record_left_out_is_named():
    wrong = rows_left_out(QUESTION, THREE, [_step()])
    assert "Roll call and accounting (FN-13)" in wrong
    assert "Refuge" not in wrong


def test_half_of_the_records_given_as_all_is_told():
    """Two of the four were named "the coordination functions whose state is degraded are"."""
    two = "They are:\n- Lift recall and entrapment (FN-10)\n- Roll call and accounting (FN-13)"
    wrong = rows_left_out(QUESTION, two, [_step()])
    assert "FN-03" in wrong and "FN-05" in wrong


def test_the_loop_is_told():
    assert "FN-13" in sa.objection_to(THREE, [_step()], QUESTION)


def test_a_whole_list_passes():
    assert not rows_left_out(QUESTION, THREE + "\n- Roll call and accounting", [_step()])


def test_a_name_put_in_other_words_counts_as_named():
    assert not rows_left_out(QUESTION, THREE + "\n- Accounting and roll\u2011call", [_step()])


@pytest.mark.parametrize(
    "answer",
    [
        "Four, such as refuge point communication, laboratory spill response and lift recall "
        "and entrapment.",
        "Only the refuge point communication (FN-03).",
    ],
)
def test_an_answer_that_gives_a_selection_passes(answer):
    assert not rows_left_out(QUESTION, answer, [_step()])


@pytest.mark.parametrize(
    "question",
    [
        "What is the oldest function that is degraded?",
        "How many functions are degraded?",
        "Is the lift all right?",
    ],
)
def test_a_question_that_does_not_ask_for_them_all_passes(question):
    assert not rows_left_out(question, THREE, [_step()])


def test_a_result_the_model_saw_a_part_of_is_not_judged():
    assert not rows_left_out(QUESTION, THREE, [_step(matched=60)])


def test_a_register_read_whole_is_not_judged():
    step = _step()
    step["arguments"] = {"register": "X"}
    assert not rows_left_out(QUESTION, THREE, [step])


def test_two_lists_read_are_not_judged():
    assert not rows_left_out(QUESTION, THREE, [_step(), _step()])


def _found(floor):
    return {"tool": "search_everything", "status": "ok", "result": {"on_floor": f"Floor{floor}"}}


@pytest.mark.parametrize(
    "answer, floor, wrong",
    [
        ("Yes, the café is on the ground floor (floor 1).", 0, True),
        ("The café is on the ground floor (floor 0).", 0, False),
        ("The café is on the ground floor, not on floor 1.", 0, False),
        ("Yes, the café is on the ground floor (floor 1).", 1, False),  # counted from 1 there
    ],
)
def test_the_ground_floor_is_not_floor_one_where_floors_are_counted_from_0(answer, floor, wrong):
    assert bool(ground_floor_taken_for_another(answer, [_found(floor)])) is wrong


LOG = [{"place": "Room 1.41", "priority": "high"}, {"place": "Room 3.20", "priority": "high"}]


@pytest.mark.parametrize(
    "question, answer, told",
    [
        (
            "which of them are high priority?",
            "12 work orders were raised with high priority.",
            True,
        ),
        ("And which are still open?", "There are 7 still open.", True),
        ("which of them are high priority?", "Two: Room 1.41 and Room 3.20, of 12.", False),
        ("which of them are high priority?", "12 in all:\n- cleaning, 15 December\n- x", False),
        ("how many are high priority?", "12 are high priority.", False),
        ("which trade has the most?", "Cleaning, with 13.", False),
        ("which of them are high priority?", "None of them is.", False),
    ],
)
def test_how_many_is_no_answer_to_which(question, answer, told):
    steps = [_step(LOG, 45, tool="query_events")]
    assert bool(only_how_many(question, answer, steps)) is told


def _searched(shown, states, rows_in_all=14, register="Coordination function"):
    return {
        "tool": "search_everything",
        "status": "ok",
        "result": {
            "found": [{"register": register, "nearest": [{"rows": rows_in_all}, *shown]}],
            "whole_registers": {
                register: {"rows_in_all": rows_in_all, "how_many_in_each_state": states}
            },
        },
    }


DEGRADED = [
    {"id": "CF-13", "name": "Roll call", "systemState": "degraded", "decisionRequired": "true"},
    {"id": "CF-10", "name": "Lift recall", "systemState": "degraded", "decisionRequired": "true"},
]
ASKED = "Which coordination functions have the system state 'degraded'?"


@pytest.mark.parametrize(
    "answer, tools, sent_back",
    [
        ("Not used: the register shows zero bookings that day.", ["search_everything"], True),
        ("It was not booked on the 23rd.", ["search_everything", "search_documents"], True),
        ("There were no open work orders there.", ["find_facility_or_topic"], True),
        ("There were no bookings that day.", ["search_everything", "query_events"], False),
        ("There is no booking system for the kitchen.", ["search_everything"], False),
        ("Eight people had booked it.", ["search_everything"], False),
        ("There were no bookings that day.", [], False),
    ],
)
def test_none_is_not_said_from_a_search_alone(answer, tools, sent_back):
    """BUG-2250: "zero bookings" of a room that was booked all day, and no booking read."""
    said = complete.none_without_reading(answer, [{"tool": t, "status": "ok"} for t in tools])
    assert bool(said) is sent_back


def test_no_register_of_work_orders_is_not_said_with_the_log_unread():
    """BUG-2273: the building logs its work orders and has no register of that name."""
    steps = [
        {"tool": "query_records", "status": "nothing_matched"},
        {"tool": "search_documents", "status": "ok"},
    ]
    answer = "The building does not keep a register of maintenance work orders."
    assert "query_events" in complete.none_without_reading(answer, steps)
    looked = [*steps, {"tool": "query_events", "status": "no_rows_in_window"}]
    assert complete.none_without_reading(answer, looked) == ""


def test_the_nearest_few_are_not_given_as_all_of_them():
    """Two of four were named as if they were all (BUG-2210)."""
    said = complete.nearest_given_as_all(
        ASKED, "They are CF-13 Roll call and CF-10 Lift recall.", [_searched(DEGRADED, {})]
    )
    assert "14 rows" in said and "'Coordination function'" in said
    assert '{"systemState": "degraded"}' in said


@pytest.mark.parametrize(
    "question, answer, step",
    [
        # The register was read after the search.
        (ASKED, "CF-13 and CF-10.", "read"),
        # The search says how many there are, and they are all named.
        (ASKED, "CF-13 and CF-10.", "counted"),
        # Every row of a small register was shown.
        (ASKED, "CF-13 and CF-10.", "small"),
        ("Which function covers lifts?", "CF-10 Lift recall.", "plain"),
        ("How many functions are degraded?", "CF-13 and CF-10 at least.", "plain"),
        (ASKED, "For example CF-13 Roll call.", "plain"),
    ],
)
def test_a_list_that_is_whole_or_no_list_is_left(question, answer, step):
    steps = {
        "read": [
            _searched(DEGRADED, {}),
            {
                "tool": "query_records",
                "status": "ok",
                "result": {"register": "Coordination function", "rows": DEGRADED},
            },
        ],
        "counted": [_searched(DEGRADED, {"systemState": {"degraded": 2, "ready": 12}})],
        "small": [_searched(DEGRADED, {}, rows_in_all=2)],
        "plain": [_searched(DEGRADED, {})],
    }[step]
    assert complete.nearest_given_as_all(question, answer, steps) == ""
