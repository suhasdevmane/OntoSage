# -*- coding: utf-8 -*-
"""Somewhere to sit and work is read from the building's study areas (28 December 2026)."""

import pytest

from orchestrator.services.agent import first_attempt, quiet_places

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "question, first",
    [
        ("Where can I find the least crowded place to sit or study?", "people"),
        ("Can you show me a quiet spot to work?", "noise"),
        ("Is there a quiet place nearby?", "noise"),
        ("I need somewhere peaceful to read", "noise"),
        ("Any not too busy spaces to study in?", "people"),
    ],
)
def test_a_place_to_work_is_looked_for_among_the_study_areas(question: str, first: str) -> None:
    tool, arguments = first_attempt.lookups_known(question, [])[0]
    assert tool == "find_rooms" and arguments["kind"] == "study area"
    assert [r["quantity"] for r in arguments["readings"]][0] == first


@pytest.mark.parametrize(
    "question",
    [
        "Can I reserve a quiet room for the next two hours?",
        "Which rooms are empty?",
        "Is Room 2.03 quiet enough to study?",
        "Are quiet zones being maintained effectively?",
        "What is the quietest sound the noise event sensor can detect?",
        "Can the system suggest the quietest path through the building?",
        "How do you keep the study areas quiet?",
        "Where is the study area?",
        "Which room is the quietest right now?",
        "Are there areas where people are supposed to be quiet?",
        "",
    ],
)
def test_other_questions_about_quiet_are_left_alone(question: str) -> None:
    assert quiet_places.lookups(question) == []


@pytest.mark.parametrize(
    "asked, wanted",
    [
        ("which zones are best for collaborative work right now?", True),
        ("Is there anywhere we can work together as a group?", True),
        ("Where can I find a space for group study?", True),
        ("Any rooms for teamwork?", True),
        ("Which research groups are on floor 3?", False),
        ("Who collaborates with the school?", False),
        ("Is there a quiet place to work?", False),
        ("Can I book Room 2.13 for group work?", False),
    ],
)
def test_a_place_to_work_together_is_read_from_the_spaces_that_allow_it(asked, wanted):
    """ "Best for collaborative work" was answered with the heating zone of floor 3."""
    got = quiet_places.lookups(asked)
    read = ("query_records", {"register": "Workspace profile", "where": {"groupFriendly": "true"}})
    assert (read in got) is wanted
