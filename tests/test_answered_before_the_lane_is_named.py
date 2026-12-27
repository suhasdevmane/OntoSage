"""The loop's answer sent without waiting for the classifier (``AGENT_FIRST_NO_WAIT``).

Plan of 24 December 2026, step S5. On a traced turn the loop had its answer at 11 s and the
classifier named the lane at 35 s; the lane it named was one the loop answers first for, so the
wait changed nothing. The routing rules still run, and a rule that claims the question for a
report, an action or a privacy refusal makes the turn wait as before.
"""

import asyncio
import inspect
import json
import time
from types import SimpleNamespace

import pytest

from orchestrator.agents import dialogue_agent as da
from orchestrator.services.agent import first_attempt as fa
from orchestrator.workflow._orchestrator import WorkflowOrchestrator

pytestmark = pytest.mark.unit

ASKED = "What was the average temperature in Room 7.31 on 11 August 2026 from 9am to 12pm?"
FOUND = {"accepted": True, "text": "22.61 °C"}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    from shared.config import settings as s

    for name in ("AGENT_FIRST_ENABLED", "AGENT_FIRST_EARLY", "AGENT_FIRST_NO_WAIT"):
        monkeypatch.setattr(s, name, True)
    monkeypatch.setattr(s, "AGENT_FIRST_LANES", type(s).model_fields["AGENT_FIRST_LANES"].default)
    fa._EARLY.clear()
    yield s
    fa._EARLY.clear()


def turn(text=ASKED):
    return SimpleNamespace(
        user_message=text,
        messages=[SimpleNamespace(role="user", content=text)],
        intermediate_results={},
        conversation_id="c-1",
    )


async def _after(seconds, result):
    await asyncio.sleep(seconds)
    if isinstance(result, Exception):
        raise result
    return result


def race(loop_s=0.0, reading_s=5.0, attempt=FOUND, begun=True):
    """answered_before, with an attempt and a reading that take the given times."""

    async def go():
        fa._EARLY.clear()
        if begun:
            fa._EARLY["c-1"] = asyncio.ensure_future(_after(loop_s, attempt))
        reading = asyncio.ensure_future(_after(reading_s, "{}"))
        try:
            return await fa.answered_before(reading, turn())
        finally:
            reading.cancel()

    return asyncio.run(go())


def allowed(text=ASKED):
    async def go():
        fa._EARLY["c-1"] = asyncio.ensure_future(_after(0, FOUND))
        return fa.may_answer_alone(turn(text))

    return asyncio.run(go())


def test_it_is_off_by_default_and_needs_an_attempt_under_way(settings, monkeypatch):
    assert type(settings).model_fields["AGENT_FIRST_NO_WAIT"].default is False
    assert allowed() is True
    fa._EARLY.clear()
    assert fa.may_answer_alone(turn()) is False
    monkeypatch.setattr(settings, "AGENT_FIRST_NO_WAIT", False)
    assert allowed() is False


def test_an_accepted_answer_that_comes_first_is_not_kept_waiting():
    assert race() is True
    assert race(loop_s=5.0, reading_s=0.0) is False  # the lane was named first: use it
    assert race(begun=False) is False


@pytest.mark.parametrize(
    "attempt", [{"accepted": False, "text": "no"}, {"accepted": True}, RuntimeError("no model")]
)
def test_an_attempt_that_ends_without_an_answer_leaves_the_reading_to_finish(attempt):
    assert race(attempt=attempt) is False


def test_the_head_start_is_counted_from_the_start_of_the_attempt(monkeypatch):
    """A follow-up waits before its rewrite and is not made to wait again before its reading."""

    async def go(ran_for):
        fa._EARLY["c-1"] = asyncio.ensure_future(_after(5.0, FOUND))
        fa._BEGUN["c-1"] = time.monotonic() - ran_for
        t0 = time.monotonic()
        said = await fa.answered_alone(turn())
        return said, time.monotonic() - t0

    monkeypatch.setattr(fa, "ALONE_S", 0.2)
    said, waited = asyncio.run(go(0.0))
    assert said is False and 0.1 < waited < 2.0
    said, waited = asyncio.run(go(60.0))
    assert said is False and waited < 0.1


@pytest.mark.parametrize(
    "text, asks",
    [
        ("and the light level there?", True),
        ("Okay, and show me the humidity too", True),
        ("Count the service schedules held", True),
        ("It is freezing in Room 7.31", False),
        ("The toilet on floor 2 is leaking.", False),
        ("Turn the heating up in Room 7.31", False),
        ("Can someone fix the tap on floor 2?", False),
        ("Can I report that the tap in the toilet is broken?", False),
        ("Can you tell me the CO2 in Room 7.31?", True),
        ("Where is Room 7.31?", False),  # answered with its floor plan
        ("Can you show me floor 7?", False),
        ("Which room on floor 7 is warmest?", True),
        ("Could I also see the humidity there?", True),
    ],
)
def test_only_a_question_is_answered_before_it_is_classified(text, asks):
    assert allowed(text) is asks


# ------------------------------------------------------------------ what the rules still decide


@pytest.fixture
def agent():
    return da.DialogueAgent()


@pytest.mark.parametrize(
    "text, at_once",
    [
        (ASKED, True),
        ("What is the temperature in Room 7.31 right now?", True),
        ("How many people are named Smith and which room are they in now?", None),
        ("Can you turn off the lights in Room 7.31?", False),
        ("Can you email the energy figures to my manager?", False),
    ],
)
def test_a_rule_that_claims_the_question_makes_it_wait(agent, monkeypatch, text, at_once):
    monkeypatch.setattr(fa, "may_answer_alone", lambda _state: True)
    result = agent.lane_unread(text, turn(text))
    if at_once is None:
        assert result is None or result["intent"] in fa.lanes()
    else:
        assert (result is not None) is at_once
    if result:
        assert result["classified_by"].startswith("rules")


def detect(agent, monkeypatch, loop_s, reading_s, text=ASKED, attempt=FOUND, alone_s=0.2):
    """(the result, whether the model's reading was begun and ended, what was cached)."""
    from shared.models import ConversationState, Message

    seen = {"begun": False, "read": False, "cached": []}

    async def name_the_lane(state, query, persona):
        seen["begun"] = True
        await asyncio.sleep(reading_s)
        seen["read"] = True
        return json.dumps({"intent": "analytics", "entities": ["Room 7.31"]})

    async def nothing(*_a, **_k):
        return None

    async def keep(key, value, ttl=0):
        seen["cached"].append(value)

    monkeypatch.setattr(fa, "ALONE_S", alone_s)
    monkeypatch.setattr(agent, "_name_the_lane", name_the_lane)
    monkeypatch.setattr(agent, "_promote_to_capability_from_documents", nothing)
    monkeypatch.setattr(da.redis_manager, "get_cache", nothing)
    monkeypatch.setattr(da.redis_manager, "set_cache", keep)

    async def go():
        state = ConversationState(
            conversation_id="c-1", user_id="u", user_message=text,
            messages=[Message(role="user", content=text)],
        )  # fmt: skip
        fa._EARLY["c-1"] = asyncio.ensure_future(_after(loop_s, attempt))
        fa._BEGUN["c-1"] = time.monotonic()
        return await agent.detect_intent(state)

    return asyncio.run(go()), seen


def test_the_question_is_not_classified_when_the_loop_answers_in_its_head_start(agent, monkeypatch):
    result, seen = detect(agent, monkeypatch, loop_s=0.0, reading_s=30.0)
    assert result["intent"] in fa.lanes() and result["classified_by"].startswith("rules")
    assert seen == {"begun": False, "read": False, "cached": []}


def test_a_slower_loop_still_wins_against_a_slower_reading(agent, monkeypatch):
    result, seen = detect(agent, monkeypatch, loop_s=0.4, reading_s=30.0)
    assert result["classified_by"].startswith("rules")
    assert seen == {"begun": True, "read": False, "cached": []}  # not the model's, so not kept


def test_the_classifier_decides_when_it_was_first_or_the_loop_found_nothing(agent, monkeypatch):
    for loop_s, attempt in ((30.0, FOUND), (0.0, {"accepted": False})):
        result, seen = detect(agent, monkeypatch, loop_s=loop_s, reading_s=0.05, attempt=attempt)
        assert result["intent"] == "analytics" and "classified_by" not in result
        assert seen["read"] and len(seen["cached"]) == 1


def test_a_follow_up_the_loop_answers_is_not_rewritten():
    """Its words are read beside what the turn before looked up; the rewrite cost 5 to 7 s."""
    source = inspect.getsource(WorkflowOrchestrator._dialogue_node)
    asked = source.index("first_attempt.follows_its_own_answer(state)")
    rewritten = source.index("self.dialogue_agent.rewrite_to_standalone(state)")
    assert asked < rewritten
    assert "if not _affirm_fired and _unread is None:" in source[asked:rewritten]
    assert "_unread or await self.dialogue_agent.detect_intent(state)" in source[rewritten:]


def test_work_nobody_waits_for_is_done_after_the_attempt():
    async def go(attempt):
        fa._EARLY.clear()
        if attempt is not None:
            fa._EARLY["c-1"] = asyncio.ensure_future(_after(0.2, attempt))
        t0 = time.monotonic()
        await fa.settled(turn())
        return time.monotonic() - t0

    assert asyncio.run(go(FOUND)) > 0.1
    assert asyncio.run(go(None)) < 0.1  # with the loop off nothing is put off
    source = inspect.getsource(WorkflowOrchestrator._generate_title_bg)
    assert source.index("first_attempt.settled(state)") < source.index("generate_title(")


def test_a_correction_of_a_question_the_loop_answered_is_asked_again_at_once():
    async def go(text, earlier):
        fa._EARLY["c-1"] = asyncio.ensure_future(_after(0, FOUND))
        state = turn(text)
        state.intermediate_results.update(
            {fa.EARLIER_KEY: [{"tool": "read_period"}]} if earlier else {}
        )
        return fa.may_answer_alone(state)

    correction = "I should have said Room 3.56, not that room."
    assert asyncio.run(go(correction, True)) is True
    assert asyncio.run(go(correction, False)) is False
    assert asyncio.run(go("It is freezing in there", True)) is False


def test_an_answered_turn_skips_what_asks_the_model_and_keeps_what_checks():
    """Preparing a lane nobody runs took 10 to 20 s after the answer was ready (BUG-1815)."""
    source = inspect.getsource(WorkflowOrchestrator._dialogue_node)
    known = source.index('_answered_already = bool(intent_result.get("classified_by"))')
    rest = source[known:]
    assert "resolve(_concept_query, ask_model=not _answered_already)" in rest
    assert rest.count("and not _answered_already") == 2  # the register check and the split
    assert 'stage="concept"' in rest and "await self._gate_referent_once(state)" in rest
