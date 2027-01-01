"""With ``ONE_ENGINE_ENABLED`` every question is the tool loop's; code keeps what is no question.

The loop was asked for twelve lanes and for each kind of misread question a rule had been written
for. A question misread in a way nobody had seen yet went to a lane that could not answer it.
"""

import asyncio
import time

import pytest

from orchestrator.services.agent import first_attempt, loop, one_engine
from orchestrator.services.agent.toolbox import OK
from orchestrator.services.privacy.inference_classes import classify_inference

pytestmark = pytest.mark.unit


@pytest.fixture()
def one(monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FIRST_ENABLED", True)
    monkeypatch.setattr(settings, "ONE_ENGINE_ENABLED", True)
    field = type(settings).model_fields["AGENT_FIRST_LANES"]
    monkeypatch.setattr(settings, "AGENT_FIRST_LANES", field.default)
    return settings


#: (the lane it was read as, the node, the question): asked, and nothing to be done.
QUESTIONS = [
    ("clarification", "response", "Are we safe if lightning hits the roof?"),
    ("clarification", "response", "What data does it use to decide that?"),
    ("automation_capability", "automation_capability_check", "and what about the basement?"),
    ("diagnosis", "diagnosis", "why is that only for new arrivals?"),
    ("maintenance", "maintenance", "Can you check the door log for that entrance?"),
    ("complaint", "complaint", "have there been complaints about noise this month?"),
    ("alert", "alert_mgmt", "Which alarms went off last night?"),
    ("control", "control", "Does the heating go off by itself at weekends?"),
    ("privacy_refusal", "privacy_refusal", "Which rooms are used the most?"),
    ("floor_plan", "floor_plan", "how are conditions in the stairwells?"),
    ("planner", "planner", "How does a sensor know that it is wrong, and who is told?"),
    ("report", "planner", "Is there a report on what is left on overnight?"),
    ("self_description", "self_description", "Can you give people directions?"),
    ("compliance", "sparql", "Does the ventilation meet the standard?"),
]

#: Not a question, or not one that a lookup may settle.
CODE = [
    ("control", "control", "Can you turn off the lights in the empty rooms?"),
    ("control", "control", "turn the heating down"),
    ("maintenance", "maintenance", "The light above my desk keeps flickering."),
    ("maintenance", "maintenance", "Can you fix the glare on the screen?"),
    ("safety_report", "safety_report", "There is smoke in the stairwell, is anybody coming?"),
    ("suggestion", "suggestion", "It would be nice to have a display in the lobby."),
    ("alert", "alert_mgmt", "delete my alert"),
    ("alert", "alert_mgmt", "what are my alerts?"),
    ("privacy_refusal", "privacy_refusal", "Do the cameras link it to the same person?"),
    ("privacy_refusal", "privacy_refusal", "Where is my colleague now?"),
    ("clarification", "response", "What is the light level in this room?"),
    ("clarification", "response", "it does not work"),
    ("floor_plan", "floor_plan", "show me floor 3"),
    ("floor_plan", "floor_plan", "Is there a map of the ground floor?"),
    ("report", "planner", "Write me a report on energy use"),
    ("trend", "sparql", "What will the temperature be tomorrow?"),
    ("preference_management", "preference_management", "What are my preferences?"),
    ("session_recall", "session_recall", "What did I ask first?"),
    ("greeting", "response", "hello"),
    ("self_description", "self_description", "Who are you?"),
    ("general_knowledge", "general_knowledge", "Write me a poem"),
    ("scope_boundary", "scope_boundary", "Should I buy shares?"),
    ("readiness_check", "readiness_check", "Is the lecture theatre ready for my class?"),
]


@pytest.mark.parametrize("lane,node,question", QUESTIONS)
def test_a_question_is_the_loops_whatever_it_was_read_as(one, lane, node, question):
    assert first_attempt.wanted(lane, node, question, {})[0], (lane, question)


@pytest.mark.parametrize("lane,node,question", CODE)
def test_what_is_no_question_stays_with_code(one, lane, node, question):
    ask, why = first_attempt.wanted(lane, node, question, {})
    assert not ask, (lane, question, why)


@pytest.mark.parametrize("lane,node,question", CODE + QUESTIONS)
def test_with_the_setting_off_nothing_moves(one, monkeypatch, lane, node, question):
    before = first_attempt._wanted_in_its_lanes(lane, node, question, {}, False)
    monkeypatch.setattr(one, "ONE_ENGINE_ENABLED", False)
    assert first_attempt.wanted(lane, node, question, {}) == before


@pytest.mark.parametrize(
    "bus",
    [
        {"referent_refusal_result": {"text": "no such room"}},
        {"route_decision": {"overrides_applied": ["report_location_reply"]}},
        {"route_decision": {"overrides_applied": ["locked_capability:bookings"]}},
        {"user_context": {"deliberate_pending": True}},
        {"control_result": {"text": "refused"}},
        {"applied_policies": ["p"]},
        {"disclosure_decision": {"refused": True}},
        {"parse_rules_applied": ["ambiguous_follow_up"]},
    ],
)
def test_what_a_rule_settled_is_not_asked_again(one, bus):
    assert not first_attempt.wanted("clarification", "response", "How warm is it there?", bus)[0]


@pytest.mark.parametrize("lane", ["export", "visualization", "preference_management"])
def test_a_lane_that_makes_or_keeps_something_is_codes(one, lane):
    assert one_engine.decided_by_code(lane, "Which rooms are warm?", {})


def test_it_needs_the_loop_to_answer_first(one, monkeypatch):
    monkeypatch.setattr(one, "AGENT_FIRST_ENABLED", False)
    assert not one_engine.enabled()
    assert not first_attempt.wanted("diagnosis", "diagnosis", "why is it only there?", {})[0]


def test_it_is_off_unless_somebody_turns_it_on():
    from shared.config import Settings

    assert Settings.model_fields["ONE_ENGINE_ENABLED"].default is False


# --- the question is not classified beside the loop ----------------------------------------------


class _State:
    conversation_id = "one-engine"
    intermediate_results = {}


@pytest.mark.parametrize("on,answered", [(True, True), (False, False)])
def test_the_loop_has_the_model_until_it_has_ended(one, monkeypatch, on, answered):
    monkeypatch.setattr(one, "ONE_ENGINE_ENABLED", on)
    monkeypatch.setattr(first_attempt, "ALONE_S", 0.05)

    async def ask():
        async def attempt():
            await asyncio.sleep(0.25)
            return {"accepted": True, "text": "It is 21 °C."}

        first_attempt._EARLY["one-engine"] = asyncio.ensure_future(attempt())
        first_attempt._BEGUN["one-engine"] = time.monotonic()
        try:
            return await first_attempt.answered_alone(_State())
        finally:
            first_attempt.drop_early("one-engine")

    assert asyncio.run(ask()) is answered


# --- a correction, and a remark that answers nothing ----------------------------------------------


class _Tools:
    async def call(self, name, arguments):
        return {"status": OK, "value": 21.0, "unit": "°C", "place": "Room 1"}


def _call():
    fn = {"name": "read_latest", "arguments": '{"place": "Room 1", "quantity": "temperature"}'}
    return {"content": "", "tool_calls": [{"id": "1", "type": "function", "function": fn}]}


def _run(monkeypatch, replies, **how):
    asked = []

    async def generate(messages, tools, force_answer=False, **kw):
        asked.append({"messages": list(messages), **kw})
        return replies[min(len(asked), len(replies)) - 1]

    async def nothing(_):
        return ""

    monkeypatch.setattr(loop, "outline", nothing)
    result = asyncio.run(
        loop.answer("How warm is Room 1?", _Tools(), generate, "Thursday 1 January", **how)
    )
    return result, asked


@pytest.mark.parametrize("on", [True, False])
def test_a_correction_is_written_without_long_thought(one, monkeypatch, on):
    monkeypatch.setattr(one, "ONE_ENGINE_ENABLED", on)
    replies = [_call(), {"content": "It is 25 °C."}, {"content": "It is 21 °C."}]
    check = lambda text, steps: "it states a figure no lookup returned: 25" if "25" in text else ""
    result, asked = _run(monkeypatch, replies, check=check)
    assert result["answer"] == "It is 21 °C."
    assert [bool(a.get("think_less")) for a in asked] == [False, False, on]


@pytest.mark.parametrize(
    "said",
    [
        "I'll check the records for that.",
        "Let me look at the work orders first.",
        "Okay, now I will search the building's documents for it.",
        "I need to find the sensors in that room",
    ],
)
def test_a_remark_on_the_next_step_is_not_the_answer(monkeypatch, said):
    result, asked = _run(monkeypatch, [_call(), {"content": said}, {"content": "It is 21 °C."}])
    assert result["answer"] == "It is 21 °C."
    assert said in str(asked[-1]["messages"])


@pytest.mark.parametrize(
    "said",
    [
        "Let me know if you want another room.",
        "It is 21 °C in Room 1.",
        "I will need the number of the room. Which one do you mean?",
        "I'll check 3 rooms: they are at 21, 22 and 23 °C.",
        "You should check the thermostat.",
    ],
)
def test_an_answer_is_not_taken_for_a_remark(said):
    assert not loop._only_says_what_it_will_do(said)


def test_a_remark_is_answered_back_once_only(monkeypatch):
    result, asked = _run(monkeypatch, [_call(), {"content": "I'll check the records."}])
    assert len(asked) == 3
    assert result["answer"] == "I'll check the records."


# --- the privacy rule -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "Which rooms do people use the most?",
        "Which entrances do most visitors use?",
        "What meeting rooms do staff use most on Mondays?",
    ],
)
def test_the_use_of_places_is_of_nobody_in_particular(question):
    assert classify_inference(question) is None


@pytest.mark.parametrize(
    "question",
    [
        "Which employee uses the most electricity?",
        "Which people use the most power?",
        "Which room does my colleague use the most?",
        "How much energy did I use this month?",
        "Which staff member uses the lift most?",
    ],
)
def test_the_use_of_one_person_is_still_refused(question):
    assert classify_inference(question)
