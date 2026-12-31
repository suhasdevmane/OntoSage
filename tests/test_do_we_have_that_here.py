# -*- coding: utf-8 -*-
""" "Do we have that here?" after a question about a kind of thing asks for the thing.

"What are the drawbacks of underfloor heating?" was answered from general knowledge, and "do we
have that here?" was then looked up as "any records of the drawbacks" (30 December 2026).
"""

from __future__ import annotations

import pytest

from orchestrator.services.context_switch import resolve_have_that_thing

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "before, latest, want",
    [
        (
            "What are the drawbacks of underfloor heating?",
            "Do we have that here?",
            "underfloor heating",
        ),
        ("What is a heat pump?", "And do we have one?", "a heat pump"),
        ("How does a heat recovery wheel work?", "Is there one here?", "a heat recovery wheel"),
        (
            "what are the pros and cons of chilled beams",
            "do you have any in this building",
            "chilled beams",
        ),
        ("Explain what night cooling is", "Does this building use it?", "night cooling"),
        (
            "What's the purpose of a sprinkler system?",
            "Have we got that as well?",
            "a sprinkler system",
        ),
    ],
)
def test_the_thing_is_named(before: str, latest: str, want: str) -> None:
    assert resolve_have_that_thing(latest, before) == f"Do we have {want} in this building?"


@pytest.mark.parametrize(
    "before, latest",
    [
        ("What is the temperature in room 5.01?", "Do we have that for last week?"),
        ("What is the current power use?", "Do we have that here?"),
        ("What is this room used for?", "Do we have one here?"),
        ("Which rooms have a projector?", "Is there one here?"),
        ("What are the drawbacks of underfloor heating?", "Do we have a boiler here?"),
        ("What are the drawbacks of underfloor heating?", "And of radiators?"),
        ("", "Do we have that here?"),
    ],
)
def test_anything_else_is_left_to_the_rewrite(before: str, latest: str) -> None:
    assert resolve_have_that_thing(latest, before) is None
