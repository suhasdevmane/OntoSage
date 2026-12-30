"""INTENT_REASONING_EFFORT reaches the calls that read a question, and no other call.

Plan of 24 December 2026, S5/S7. Unset, every call's settings pass through as they were.
"""

import asyncio
import importlib

import pytest

llm_mod = importlib.import_module("orchestrator.llm_manager")

pytestmark = pytest.mark.unit

TaskType = llm_mod.TaskType


def _manager(provider="hosted"):
    manager = llm_mod.LLMManager.__new__(llm_mod.LLMManager)
    manager.provider = provider
    return manager


@pytest.fixture
def effort(monkeypatch):
    def set_to(value):
        monkeypatch.setattr(llm_mod.settings, "INTENT_REASONING_EFFORT", value, raising=False)

    return set_to


def test_unset_changes_nothing(effort):
    effort("")
    assert _manager()._reading_effort(TaskType.INTENT, None) is None
    given = {"response_format": {"type": "json_object"}}
    assert _manager()._reading_effort(TaskType.INTENT, given) is given


def test_set_it_goes_to_the_two_reading_calls_only(effort):
    effort("low")
    manager = _manager()
    assert manager._reading_effort(TaskType.INTENT, None) == {"reasoning_effort": "low"}
    assert manager._reading_effort(TaskType.REWRITE, {"a": 1}) == {
        "a": 1,
        "reasoning_effort": "low",
    }
    for other in (TaskType.SPARQL, TaskType.ANALYTICS, TaskType.REPORT, None):
        assert manager._reading_effort(other, None) is None


def test_a_callers_own_effort_stands_and_a_provider_without_it_is_not_sent_it(effort):
    effort("low")
    own = {"reasoning_effort": "high"}
    assert _manager()._reading_effort(TaskType.INTENT, own) is own
    assert _manager("openai")._reading_effort(TaskType.INTENT, None) is None


def test_a_local_model_is_told_in_its_own_word_and_a_title_counts_as_reading(effort):
    """A title spent 8,192 tokens of hidden reasoning on a local model (BUG-1816)."""
    effort("low")
    local = _manager("ollama")
    assert local._reading_effort(TaskType.INTENT, {"format": {}}) == {"format": {}, "think": "low"}
    assert local._reading_effort(TaskType.TITLE, None) == {"think": "low"}
    assert local._reading_effort(TaskType.ANALYTICS, None) is None
    effort("")
    assert local._reading_effort(TaskType.TITLE, None) is None


def test_a_word_that_is_no_effort_is_ignored(effort):
    effort("fast")
    assert _manager()._reading_effort(TaskType.INTENT, None) is None


def test_the_loops_calls_have_an_effort_of_their_own(monkeypatch, effort):
    effort("high")  # the reading calls' setting is not the loop's
    monkeypatch.setattr(llm_mod.settings, "AGENT_FIRST_CALL_EFFORT", "", raising=False)
    monkeypatch.setattr(llm_mod.settings, "AGENT_REASONING_EFFORT", "", raising=False)
    assert _manager()._loop_effort() == {}
    monkeypatch.setattr(llm_mod.settings, "AGENT_REASONING_EFFORT", "low", raising=False)
    assert _manager()._loop_effort() == {"reasoning_effort": "low"}
    assert _manager("openai")._loop_effort() == {} == _manager("local")._loop_effort()


def test_the_call_before_the_first_lookup_has_its_own_effort(monkeypatch):
    monkeypatch.setattr(llm_mod.settings, "AGENT_REASONING_EFFORT", "", raising=False)
    monkeypatch.setattr(llm_mod.settings, "AGENT_FIRST_CALL_EFFORT", "low", raising=False)
    asked = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]
    looked = [*asked, {"role": "assistant", "content": ""}, {"role": "tool", "content": "{}"}]
    assert _manager()._loop_effort(asked) == {"reasoning_effort": "low"}
    assert _manager()._loop_effort(looked) == {}
    assert _manager()._loop_effort(asked, told_to_look=True) == {}
    monkeypatch.setattr(llm_mod.settings, "AGENT_FIRST_CALL_EFFORT", "", raising=False)
    monkeypatch.setattr(llm_mod.settings, "AGENT_REASONING_EFFORT", "high", raising=False)
    assert _manager()._loop_effort(asked) == {"reasoning_effort": "high"}


class _Local:
    """A local client that knows only ``think``, and a model that may not think at all."""

    def __init__(self, thinks: bool = True) -> None:
        self.thinks, self.calls = thinks, []

    async def ainvoke(self, _prompt: str, **kwargs: object) -> str:
        self.calls.append(kwargs)
        if "reasoning_effort" in kwargs:
            raise TypeError("AsyncClient.generate() got an unexpected keyword argument")
        if "think" in kwargs and not self.thinks:
            raise RuntimeError('"some-model" does not support thinking (status code: 400)')
        return "said"


@pytest.mark.parametrize(
    "thinks,calls", [(True, [{"think": "low"}]), (False, [{"think": "low"}, {}])]
)
def test_an_effort_named_as_the_hosted_services_do_reaches_a_local_model(thinks, calls):
    client = _Local(thinks)
    said = asyncio.run(
        _manager("ollama")._generate_once(
            "q", client=client, provider_kwargs={"reasoning_effort": "low"}
        )
    )
    assert said == "said" and client.calls == calls


def test_another_fault_of_a_local_model_is_not_hidden():
    class _Broken(_Local):
        async def ainvoke(self, _prompt: str, **kwargs: object) -> str:
            raise ConnectionError("refused")

    with pytest.raises(ConnectionError):
        asyncio.run(
            _manager("ollama")._generate_once(
                "q", client=_Broken(), provider_kwargs={"reasoning_effort": "low"}
            )
        )
