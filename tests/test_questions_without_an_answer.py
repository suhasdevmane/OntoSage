# -*- coding: utf-8 -*-
"""The console lists what was asked and not answered, and never who asked it."""

from __future__ import annotations

import inspect
import json
from datetime import datetime, timedelta

import pytest

from orchestrator.services import answer_kind, turn_memory, unanswered

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 30, 9, 0)


def _row(question, kind, days_ago=0):
    return {
        "user_query": question,
        "outcome": json.dumps({"kind": kind}),
        "created_at": NOW - timedelta(days=days_ago),
    }


def test_the_same_question_is_counted_once_with_the_number_of_times():
    rows = [
        _row("Where is the pool?", "not_in_model", 2),
        _row("where is the  pool", "not_in_model", 0),
        _row("How noisy was the hall?", "no_rows_in_window", 1),
    ]
    out = unanswered.gathered(rows, 10)
    assert [q["times"] for q in out] == [2, 1]
    assert out[0]["last"].startswith("2026-12-30")
    assert out[1]["open"] == "readings"


def test_a_question_that_was_held_back_is_not_listed():
    """Listing it would tell an administrator that somebody tried."""
    assert "not_permitted" not in unanswered.WHY
    assert unanswered.gathered([_row("Who is in 3.08?", "not_permitted")], 10) == []


def test_every_kind_that_is_listed_is_one_an_answer_can_have():
    # A turn that ran out of time never reaches the node that names its kind: the route does.
    # That an answer only says "it is not held" is read where the turn is kept.
    from orchestrator import main

    source = inspect.getsource(answer_kind) + inspect.getsource(main)
    source += inspect.getsource(unanswered.outcome_of)
    for kind in unanswered.WHY:
        assert f'"{kind}"' in source


def test_a_question_nobody_waited_long_enough_for_is_listed():
    out = unanswered.gathered([_row("What is in the plant room?", "took_too_long")], 5)
    assert out[0]["open"] == "ai" and "too long" in out[0]["says"]


def test_nobody_is_named():
    out = unanswered.gathered(
        [_row("Ask jane.doe@example.com why it is cold", "did_not_answer")], 5
    )
    assert "jane.doe" not in json.dumps(out)
    assert "user_id" not in inspect.getsource(unanswered)


@pytest.mark.parametrize(
    "said, searched, lacks",
    [
        ("The building's records do not list a prayer room. No document names one.", True, True),
        ("The records do not contain any information about a supplier.", True, True),
        ("The supplier of the lift is not recorded.", True, True),
        ("There is no information on that.", True, True),
        ("No prayer room is recorded in the building's documents.", True, True),
        ("The lift is out of service. When it returns is not recorded.", True, False),
        ("The prayer room is on the first floor.", True, False),
        ("The records do not list any open work order.", False, False),  # read from a register
    ],
)
def test_an_answer_that_only_says_it_is_not_held_is_shown_to_the_manager(said, searched, lacks):
    results = {
        "answer_kind": {"kind": "answered", "established": True},
        "evidence_record": {"only_searched": searched},
    }
    kept = json.loads(unanswered.outcome_of(results, said))
    assert kept["kind"] == "answered"  # the turn's own kind is as it was
    assert ("lacks" in kept) is lacks
    row = {**_row("Is there one?", "answered"), "outcome": json.dumps(kept)}
    assert bool(unanswered.gathered([row], 5)) is lacks


def test_a_turn_keeps_the_kind_of_answer_it_gave():
    said = unanswered.outcome_of({"answer_kind": {"kind": "not_in_model", "established": True}})
    assert json.loads(said) == {"kind": "not_in_model", "established": True}
    assert unanswered.outcome_of({}) == "" and unanswered.outcome_of({"answer_kind": None}) == ""
    assert "outcome_of(" in inspect.getsource(turn_memory)
