"""What a set of unseen questions, asked once before and once after a round of work, still got wrong.

Each case is the general cause and not the question itself: a question said as a statement was
filed as a repair, a question for a person was read as an order for a document, a general question
was refused because it holds the word "the", and an alert on how full a place is was denied.
"""

import pytest

from orchestrator.services.agent import abilities, first_attempt, registers, watch
from orchestrator.services.report_statement import wants_to_find_out

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "said",
    [
        "I need to determine if the oven is used or whether the canteen is closed in the evenings",
        "I want to find out if the heating is broken",
        "We'd like to know when the lift was last serviced",
        "Hi, I'm just trying to work out whether the back door is locked at night",
        "I was wondering how the bins are sorted",
        "I need to check if anyone fixed the leaking tap",
    ],
)
def test_a_question_said_as_a_statement_is_not_filed(said):
    assert wants_to_find_out(said)
    assert first_attempt._asks_and_reports_nothing("maintenance", said)


@pytest.mark.parametrize(
    "said",
    [
        "I need to report that the tap is leaking",
        "I need someone to fix the heating",
        "I was wondering if somebody could fix the tap",
        "I want to know if the projector can be repaired",
        "I need to know when it will be mended. The tap is leaking badly.",
        "The heating is broken",
        "I want to complain about the noise",
    ],
)
def test_a_report_is_still_a_report(said):
    assert not wants_to_find_out(said)


@pytest.mark.parametrize(
    "question",
    [
        "Who should I talk to if I want to see the latest energy report?",
        "Who can I ask for a floor plan?",
        "Who do I contact to get a forecast of the demand?",
        # Somebody with something to tell, who orders no document.
        "I need to report something about the network. Who do I get in touch with?",
        "I want to report a broken blind, how does that work?",
    ],
)
def test_a_question_for_a_person_makes_nothing(question):
    assert not first_attempt._makes_something(question)


@pytest.mark.parametrize(
    "question",
    [
        "Give me the latest energy report",
        "Show me a floor plan",
        "Export the readings",
        "Prepare figures to report to the board",
    ],
)
def test_what_is_to_be_made_is_still_made(question):
    assert first_attempt._makes_something(question)


@pytest.mark.parametrize(
    "question",
    [
        "What is the purpose of curing in concrete?",
        "What is the difference between a chiller and a heat pump?",
        "How much does off-gassing decrease after the first six months of a building's life?",
        "What are the main benefits of a green roof?",
    ],
)
def test_a_general_question_may_hold_the_word_the(question):
    assert first_attempt.asks_how_things_are(question)


async def test_a_general_question_left_over_is_not_refused_for_want_of_access(monkeypatch):
    from types import SimpleNamespace

    from orchestrator.services import general_knowledge_gate
    from orchestrator.workflow import _orchestrator as flow

    told = []

    async def generate(_prompt, system_message="", **_kw):
        told.append(system_message)
        return "Most of it goes in the first months."

    async def nothing(*_a, **_kw):
        return ""

    monkeypatch.setattr(flow.llm_manager, "generate", generate)
    monkeypatch.setattr(general_knowledge_gate, "records_answer", nothing)
    for held in ({}, {first_attempt.IN_GENERAL: True, "reason": "general"}):
        state = SimpleNamespace(
            messages=[SimpleNamespace(role="user", content="How much does off-gassing decrease?")],
            summary="",
            intermediate_results={first_attempt.RESULT_KEY: held},
        )
        await flow.WorkflowOrchestrator._general_knowledge_node(None, state)
        assert "first months" in state.intermediate_results["dialogue_response"]
    without, given = told
    assert first_attempt.ASKED_IN_GENERAL_CONTEXT not in without
    assert first_attempt.ASKED_IN_GENERAL_CONTEXT in given


@pytest.mark.parametrize(
    "question",
    [
        "What is the purpose of the atrium?",
        "What is the difference between the two lifts?",
        "How much did the energy use decrease last month?",
        "What is the temperature on floor 3?",
        "What is the role of Room 2.14?",
    ],
)
def test_a_question_of_this_building_is_not_general(question):
    assert not first_attempt.asks_how_things_are(question)


def test_whom_to_contact_for_an_alert_is_answered_with_how_to_set_it_here(monkeypatch):
    monkeypatch.setattr(watch, "enabled", lambda: True)
    asked, full = (
        "If I want to set that up, who do I contact?",
        "If I want to set up a notification for when the lounge is quiet, who do I contact?",
    )
    before = [{"tool": "what_can_be_done", "arguments": {}}]
    assert first_attempt.lookups_known(asked, before, full) == [("what_can_be_done", {})]
    assert first_attempt._whom_for_an_alert(asked, full)
    assert not first_attempt._whom_for_an_alert(asked)


@pytest.mark.parametrize(
    "question",
    [
        "The fire alarm alert went off, who do I call?",
        "Who should I call about a leak?",
        "Notify me when CO2 goes above 1000 ppm",
    ],
)
def test_other_contacts_are_still_looked_up(question, monkeypatch):
    monkeypatch.setattr(watch, "enabled", lambda: True)
    assert not first_attempt._whom_for_an_alert(question)


def test_without_alerts_of_ones_own_nobody_is_told_to_set_one(monkeypatch):
    monkeypatch.setattr(watch, "enabled", lambda: False)
    assert not first_attempt._whom_for_an_alert("Who do I contact to get an alert when it is hot?")


def test_an_alert_can_be_on_how_many_people_there_are(monkeypatch):
    monkeypatch.setattr(watch, "enabled", lambda: True)
    monkeypatch.setattr(abilities, "_rules", lambda building_id: [])
    monkeypatch.setattr(abilities, "_reaches_somebody", lambda building_id: False)
    said = abilities._warnings("anywhere")["an_alert_of_ones_own"]
    assert "how many people" in said and "crowded or quiet" in said


@pytest.mark.parametrize(
    "period, noted",
    [
        ("2022/23 academic year", True),
        ("2019/20", True),
        ("calendar year 2024", True),
        ("January to March", False),
        ("", False),
    ],
)
async def test_a_target_of_a_year_says_that_it_is_one(period, noted):
    rows = [
        ("targetMetric", "Electricity"),
        ("targetValue", "15.0"),
        ("targetBaselinePeriod", period),
    ]
    found = [
        {
            "s": {"value": "urn:x#T1"},
            "cls": {"value": "urn:o#SustainabilityTarget"},
            "p": {"value": f"urn:o#{name}"},
            "v": {"value": value},
        }
        for name, value in rows
        if value
    ]

    async def run(_query):
        return {"results": {"bindings": found}}

    class Kind:
        local_name, label, instances = "SustainabilityTarget", "Sustainability target", 1

    book = await registers.Registers.load(run, [Kind])
    [record] = book.rows["SustainabilityTarget"]
    assert ("whole year" in record.fields.get("note", "")) is noted


@pytest.mark.parametrize(
    "quantity, given, unit, said, limit",
    [
        ("occupancy", "%", "", "alert me when the lounge is less than 20 % occupied", None),
        ("occupancy", "", "", "alert me when the lounge is less than 20% occupied", None),
        ("people count", "percent", "people", "tell me when it is under 20 percent full", None),
        ("occupancy", "people", "", "alert me when fewer than 20 people are in the lounge", 20.0),
        ("occupancy", "%", "%", "alert me when the lounge is less than 20 % occupied", 20.0),
        ("humidity", "%", "", "alert me when humidity is under 20 %", 20.0),
    ],
)
def test_a_share_is_not_watched_as_a_number_of_people(quantity, given, unit, said, limit):
    order = {"quantity": quantity, "value": 20, "unit": given}
    got, why = watch._the_limit(order, unit, None, False, [said])
    assert got == limit
    assert ("percentage" in why) is (limit is None)
