# -*- coding: utf-8 -*-
"""What could still be done to use less, and an idea that is weighed and not reported."""

import pytest

from orchestrator.services.agent import first_attempt, savings

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "question, saves",
    [
        ("are there any quick wins to use less energy?", ["Electricity", "Gas", "Heat"]),
        ("How could we bring down our water bills?", ["Water"]),
        ("Which efficiency projects have the best payback?", None),
        ("suggest some ways to cut electricity costs", ["Electricity"]),
        ("What should we do to lower our carbon emissions?", None),
    ],
)
def test_what_is_still_open_is_read_by_how_soon_it_pays(question, saves):
    (tool, asked), second = savings.lookups(question)
    assert tool == "query_records" and asked["register"] == savings.REGISTER
    assert asked["sort_by"] == "payback"
    # A measure that is done is no quick win, and one that was turned down is no opportunity.
    assert set(asked["where"]["status"]) == {"Approved", "Proposed", "Under way"}
    assert asked["where"].get("measureSaves") == saves
    assert second[0] == "search_everything"


@pytest.mark.parametrize(
    "question",
    [
        "How much energy have we saved this year?",
        "Can you reduce energy usage at night?",
        "How can I save energy at my desk?",
        "Is the building saving energy right now?",
        "How do you reduce carbon emissions?",
        "what is the energy consumption of floor 2?",
        "How can we reduce the noise in the atrium?",
        "",
    ],
)
def test_other_questions_about_energy_keep_their_own_way(question):
    assert savings.lookups(question) == []


@pytest.mark.parametrize(
    "question",
    [
        "for the garden can we consider rainwater",
        "Can we consider rainwater for the garden?",
        "Should we look into heat pumps for the plant room?",
        "Would it make sense to add more solar panels?",
        "Has anyone considered a green wall in the lobby?",
    ],
)
def test_an_idea_that_is_weighed_is_looked_up_and_not_filed(question):
    assert first_attempt._asks_and_reports_nothing("suggestion", question)
    assert savings.weighs_an_idea(question)


@pytest.mark.parametrize(
    "message",
    [
        "Suggestion: add more bins on floor 2",
        "It would be good to have a water fountain by the stairs",
        "You should consider opening the atrium earlier",
        "I suggest we look at the lights in the corridor.",
        "Can we have more plants in the lobby?",
    ],
)
def test_a_suggestion_that_is_made_is_still_taken(message):
    assert not first_attempt._asks_and_reports_nothing("suggestion", message)


def test_the_register_is_read_for_an_idea_about_a_supply_and_not_for_another():
    of_heat = savings.lookups("Should we look into heat pumps for the plant room?")
    assert ("query_records", {"register": savings.REGISTER}) in of_heat
    for other in (
        "Has anyone considered a green wall in the lobby?",
        "Is it worth opening the window to cool this room?",
        "Can you look into the heating in here?",
    ):
        assert savings.lookups(other) == []
