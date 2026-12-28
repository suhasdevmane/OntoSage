"""A draft with a fault is sent back once (``agent.reread``).

"How much rubbish do we produce?" was answered with how full the bins are: every figure right,
and not what was asked. The model is scripted here; nothing reaches a provider.
"""

import asyncio

import pytest

from orchestrator.services.agent import loop, reread
from orchestrator.services.agent import toolbox as tb
from shared.config import Settings
from tests.test_agent_loop import Model, Tools, call

pytestmark = pytest.mark.unit

FILL = {"status": tb.OK, "mean": 37.4, "unit": "%"}
RETURNS = {"status": tb.OK, "rows": [{"month": "2031-08", "tonnes": 3.5}]}
MISS = "The person asked how much waste is produced, but the draft says how full the bins are."
NO = f"C: {MISS}"
STEPS = [
    {
        "tool": "read_now",
        "arguments": {"place": "the building", "quantity": "waste fill"},
        "status": tb.OK,
        "result": FILL,
    }
]


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(reread, "on", lambda: True)


def test_it_is_off_unless_it_is_switched_on():
    assert Settings.model_fields["AGENT_REREADS_ITS_ANSWER"].default is False


@pytest.mark.parametrize(
    "said, found",
    [
        (NO, MISS),
        (NO.replace("C:", "**C**:"), MISS),
        (NO.replace("C:", "C. BESIDE:"), MISS),
        ("OK", ""),
        ("OK: the amount is given", ""),
        ("B", ""),  # it cannot say what is wrong
        ("A draft like this has no fault", ""),
        ("Nothing is wrong with it", ""),
        ("", ""),
    ],
)
def test_what_the_reader_says_is_read(said, found):
    assert reread.missed(said) == found


@pytest.mark.parametrize(
    "answer, judged",
    [
        ("The bins are 37 % full on average.", True),
        ("Which room do you mean?", False),
        ("No, the lights cannot be dimmed from here.", True),
        ("The building does not record how accurate its sensors are.", True),
        ("", False),
    ],
)
def test_a_question_back_is_not_judged(answer, judged):
    assert reread.is_for(answer) is judged


def test_the_reader_sees_the_lookups_the_turn_before_and_the_words_in_full(on):
    seen = []

    async def generate(prompt):
        seen.append(prompt)
        return NO

    history = [
        {"role": "user", "content": "Tell me about the waste"},
        {"role": "assistant", "content": "It is collected weekly."},
    ]
    said = "how much waste"
    found = run(reread.read("how much is it", "37 % full", STEPS, history, said, generate))
    assert found == MISS
    assert "waste fill" in seen[0] and "37.4" in seen[0]
    assert "Tell me about the waste" in seen[0] and "collected weekly" in seen[0]
    assert 'said in full: "how much waste"' in seen[0]


def test_a_failure_of_the_reader_sends_the_draft(on):
    async def generate(prompt):
        raise RuntimeError("gateway")

    assert run(reread.read("how much waste", "37 % full", STEPS, generate=generate)) == ""


def test_nothing_is_read_when_nothing_was_looked_up(on):
    async def generate(prompt):  # pragma: no cover - must not be reached
        raise AssertionError("read")

    assert run(reread.read("how much waste", "37 % full", [], generate=generate)) == ""


def _model():
    return Model(
        {"tool_calls": [call("read_now", {"place": "the building", "quantity": "waste fill"})]},
        {"content": "The bins are 37.4 % full."},
        {"content": "3.5 tonnes in August 2031."},
    )


def test_a_draft_about_something_else_is_sent_back_once_with_the_search_beside_it():
    asked = []

    async def reader(text, steps):
        asked.append(text)
        assert [s["tool"] for s in steps] == ["read_now"]
        return MISS

    tools = Tools(read_now=FILL, search_everything=RETURNS)
    model = _model()
    out = run(
        loop.answer(
            "How much rubbish do we produce?",
            tools,
            model,
            "2031-09-11",
            last_look=(("search_everything", {"text": "How much rubbish do we produce?"}),),
            reread=reader,
        )
    )
    assert out["answer"] == "3.5 tonnes in August 2031." and out["another_thing"] == MISS
    assert asked == ["The bins are 37.4 % full."]  # once: the second answer is not judged again
    assert [name for name, _ in tools.calls] == ["read_now", "search_everything"]


def test_a_draft_that_answers_costs_no_further_model_call():
    async def reader(text, steps):
        return ""

    model = _model()
    out = run(
        loop.answer("How full are the bins?", Tools(read_now=FILL), model, "x", reread=reader)
    )
    assert out["answer"] == "The bins are 37.4 % full." and out["model_calls"] == 2


def test_a_draft_already_corrected_is_not_read_again():
    async def reader(text, steps):  # pragma: no cover - must not be reached
        raise AssertionError("read again")

    model = _model()
    out = run(
        loop.answer(
            "How much rubbish?",
            Tools(read_now=FILL),
            model,
            "x",
            check=lambda text, steps: "it states 37.4" if "37.4" in text else "",
            reread=reader,
        )
    )
    assert out["answer"] == "3.5 tonnes in August 2031." and out["told_to_correct"]


def _corrected(second, check=None):
    async def reader(text, steps):
        return MISS

    model = Model(
        {"tool_calls": [call("read_now", {"place": "the building", "quantity": "waste fill"})]},
        {"content": "The bins are 37.4 % full."},
        second,
        {"content": ""},
    )
    return run(
        loop.answer(
            "How much rubbish?", Tools(read_now=FILL), model, "x", check=check, reread=reader
        )
    )


def test_a_correction_that_does_not_pass_leaves_the_draft():
    """A figure nobody read is no better than a draft that had passed the checks."""

    def check(text, steps):
        return "it states 9 tonnes" if "9 tonnes" in text else ""

    out = _corrected({"content": "9 tonnes a year."}, check)
    assert out["answer"] == "The bins are 37.4 % full." and out["outcome"] == loop.ANSWERED
    assert out["another_thing"] == MISS


def test_an_empty_correction_leaves_the_draft():
    out = _corrected({"content": ""})
    assert out["answer"] == "The bins are 37.4 % full." and out["outcome"] == loop.ANSWERED
