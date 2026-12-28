# -*- coding: utf-8 -*-
"""A record found by the words of a question is not the asker's (28 December 2026)."""

import pytest

from orchestrator.services.agent import whose

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "question, words",
    [
        ("Can you guide me to my classroom or office?", "my classroom"),
        ("Where is our next meeting?", "our next meeting"),
        ("Is my office, 2.11, warm?", ""),
        ("Where is the nearest lift?", ""),
        ("How does my comfort change with humidity?", ""),
    ],
)
def test_something_of_their_own_is_known_by_its_words(question, words):
    assert whose.said(question) == words
    assert bool(whose.context(question)) is bool(words)


@pytest.mark.parametrize(
    "answer, wrong",
    [
        ("You have an approved use for a Level 2 office (APR-9).", True),
        ("Your booking for Room 2.11 is cancelled.", True),
        ("You are currently booked into Room 2.11.", True),
        ("If you have a booking, go to reception.", False),
        ("Show your permit at the barrier.", False),
        ("You have to sign in at reception.", False),
        ("Room 2.11 is booked until noon.", False),
    ],
)
def test_a_record_is_not_given_to_the_person_as_theirs(answer, wrong):
    assert bool(whose.objection(answer)) is wrong


def test_what_the_person_said_is_theirs():
    answer = "Your booking for Room 2.11 begins at 10:00."
    assert whose.objection(answer)
    assert not whose.objection(answer, "I have booked 2.11. When does it begin?")
