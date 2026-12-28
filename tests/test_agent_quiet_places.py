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
