"""`llm_manager.generate_with_tools` sends one request shape to whichever provider is configured.

Plan of 24 December 2026, W2. The transport is a fake; no test reaches a provider. The hosted
gateway and local Ollama have been exercised live, outside the suite.
"""

import asyncio
import importlib
from typing import Any, Dict, List

import httpx
import pytest

pytestmark = pytest.mark.unit

#: The MODULE. `from orchestrator import llm_manager` gives the manager instance, which the
#: package exports under the module's own name.
lm = importlib.import_module("orchestrator.llm_manager")


class Breaker:
    recovery_timeout = 30.0

    def __init__(self, allow=True):
        self.allow, self.ok, self.failed = allow, 0, 0

    def allow_request(self):
        return self.allow

    def record_success(self):
        self.ok += 1

    def record_failure(self):
        self.failed += 1


CALL = {"id": "c1", "function": {"name": "find_spaces", "arguments": "{}"}}


class Reply:
    def __init__(self, status=200, message=None, finish="stop", text=""):
        self.status_code, self.text = status, text
        self._body = {"choices": [{"message": message or {}, "finish_reason": finish}]}

    def json(self):
        return self._body


def manager(provider: str, config: Dict[str, Any], breaker=None):
    """A manager with no client behind it: this method never touches the langchain clients."""
    m = object.__new__(lm.LLMManager)
    m.provider, m.config, m._breaker = provider, {"model": "m1", **config}, breaker or Breaker()
    return m


@pytest.fixture
def transport(monkeypatch):
    """Scripted replies; records each request's url, headers and body."""
    sent: List[Dict[str, Any]] = []
    script: List[Any] = []

    class Client:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None, headers=None):
            sent.append({"url": url, "json": json, "headers": headers})
            step = script.pop(0) if script else Reply(message={"content": "ok"})
            if isinstance(step, Exception):
                raise step
            return step

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setattr(lm, "LLM_BACKOFF_BASE_S", 0.0)
    return sent, script


TOOLS = [{"type": "function", "function": {"name": "find_spaces", "parameters": {}}}]
MESSAGES = [
    {"role": "system", "content": "Use the tools."},
    {"role": "user", "content": "How warm is Room 7.31?"},
]


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize(
    "provider, config, url",
    [
        ("openai", {"api_key": "k"}, "https://api.openai.com/v1/chat/completions"),
        ("ollama_cloud", {"base_url": "https://c.example/v1", "api_key": "k"},
         "https://c.example/v1/chat/completions"),
    ],
)  # fmt: skip
def test_each_provider_is_sent_the_same_request_at_its_own_route(transport, provider, config, url):
    sent, script = transport
    script.append(Reply(message={"content": "", "tool_calls": [CALL]}, finish="tool_calls"))
    out = run(manager(provider, config).generate_with_tools(MESSAGES, TOOLS))
    assert sent[0]["url"] == url
    body = sent[0]["json"]
    assert (body["model"], body["temperature"], body["tool_choice"]) == ("m1", 0.0, "auto")
    assert body["tools"] == TOOLS and body["messages"] == MESSAGES
    assert out == {"content": "", "tool_calls": [CALL], "finish_reason": "tool_calls"}


def test_forcing_an_answer_forbids_a_further_call(transport):
    sent, _ = transport
    run(manager("openai", {"api_key": "k"}).generate_with_tools(MESSAGES, TOOLS, force_answer=True))
    assert sent[0]["json"]["tool_choice"] == "none"


def test_the_key_travels_in_the_header_and_never_in_the_body(transport):
    sent, _ = transport
    run(manager("openai", {"api_key": "secret-key"}).generate_with_tools(MESSAGES, TOOLS))
    assert sent[0]["headers"] == {"Authorization": "Bearer secret-key"}
    assert "secret-key" not in str(sent[0]["json"])


def test_a_budget_spent_on_reasoning_is_retried_once_at_double(transport):
    sent, script = transport
    script.extend(
        [Reply(message={"content": ""}, finish="length"), Reply(message={"content": "22 °C"})]
    )
    out = run(
        manager("openai", {"api_key": "k"}).generate_with_tools(MESSAGES, TOOLS, max_tokens=500)
    )
    assert [s["json"]["max_tokens"] for s in sent] == [500, 1000]
    assert out["content"] == "22 °C"


@pytest.mark.parametrize("half", ["", "Room 7.31 is at 2"])
def test_a_call_that_thinks_too_long_is_stopped_and_asked_to_think_less(
    transport, monkeypatch, half
):
    """BUG-2068: 2,308 tokens of thought in 83 s, for an answer of two sentences."""
    monkeypatch.setattr(lm.settings, "AGENT_CALL_TOKEN_LIMIT", 900)
    monkeypatch.setattr(lm.settings, "AGENT_REASONING_EFFORT", "")
    monkeypatch.setattr(lm.settings, "AGENT_FIRST_CALL_EFFORT", "")
    sent, script = transport
    script.extend(
        [Reply(message={"content": half}, finish="length"), Reply(message={"content": "22 °C"})]
    )
    cloud = manager("ollama_cloud", {"base_url": "https://c.example/v1", "api_key": "k"})
    out = run(cloud.generate_with_tools(MESSAGES, TOOLS))
    assert [s["json"]["max_tokens"] for s in sent] == [900, 4096]
    assert "reasoning_effort" not in sent[0]["json"]
    assert sent[1]["json"]["reasoning_effort"] == "low" and out["content"] == "22 °C"


def test_a_call_that_ends_in_time_is_sent_once(transport, monkeypatch):
    monkeypatch.setattr(lm.settings, "AGENT_CALL_TOKEN_LIMIT", 900)
    sent, script = transport
    script.append(Reply(message={"content": "22 °C"}))
    cloud = manager("ollama_cloud", {"base_url": "https://c.example/v1", "api_key": "k"})
    assert run(cloud.generate_with_tools(MESSAGES, TOOLS))["content"] == "22 °C"
    assert len(sent) == 1


def test_a_refused_request_is_retried_once_and_then_raised_with_its_status(transport):
    sent, script = transport
    script.extend([Reply(status=500, text="upstream error"), Reply(status=500, text="again")])
    breaker = Breaker()
    with pytest.raises(RuntimeError, match="HTTP 500"):
        run(manager("openai", {"api_key": "k"}, breaker).generate_with_tools(MESSAGES, TOOLS))
    assert len(sent) == 2 and breaker.failed == 2 and breaker.ok == 0


def test_one_transient_failure_is_recovered(transport):
    sent, script = transport
    script.extend([httpx.ReadTimeout("slow"), Reply(message={"content": "ok"})])
    breaker = Breaker()
    out = run(manager("openai", {"api_key": "k"}, breaker).generate_with_tools(MESSAGES, TOOLS))
    assert out["content"] == "ok" and len(sent) == 2 and breaker.ok == 1


def test_an_open_breaker_refuses_without_sending(transport):
    sent, _ = transport
    with pytest.raises(RuntimeError, match="circuit breaker is OPEN"):
        run(
            manager("openai", {"api_key": "k"}, Breaker(allow=False)).generate_with_tools(
                MESSAGES, TOOLS
            )
        )
    assert sent == []


def test_a_developers_tracker_id_never_reaches_the_model(transport):
    sent, _ = transport
    messages = [{"role": "system", "content": "Give the value and stop (BUG-606)."}]
    run(manager("openai", {"api_key": "k"}).generate_with_tools(messages, TOOLS))
    assert "BUG-606" not in sent[0]["json"]["messages"][0]["content"]
    assert messages[0]["content"].endswith("(BUG-606).")  # the caller's list is not edited


def test_a_call_the_model_wrote_badly_is_not_a_provider_outage(transport):
    """BUG-1773: HTTP 500 for broken JSON. No identical retry, and the breaker is not charged."""
    sent, script = transport
    script.append(Reply(status=500, text="{'error': 'error parsing tool call: raw=...'}"))
    breaker = Breaker()
    with pytest.raises(lm.MalformedToolCallError):
        run(manager("openai", {"api_key": "k"}, breaker).generate_with_tools(MESSAGES, TOOLS))
    assert len(sent) == 1 and breaker.failed == 0


def test_a_model_that_repeats_one_token_is_asked_differently_and_not_the_same_again(transport):
    sent, script = transport
    script.append(
        Reply(status=500, text='{"error":"prediction aborted, token repeat limit reached"}')
    )
    breaker = Breaker()
    with pytest.raises(lm.MalformedToolCallError):
        run(manager("openai", {"api_key": "k"}, breaker).generate_with_tools(MESSAGES, TOOLS))
    assert len(sent) == 1 and breaker.failed == 0


def named(name):
    body = {"id": "c1", "function": {"name": name, "arguments": "{}"}}
    return {
        "choices": [{"message": {"content": "", "tool_calls": [body]}, "finish_reason": "stop"}]
    }


@pytest.mark.parametrize(
    "written, read",
    [
        ("find_rooms", "find_rooms"),
        ("find_rooms<|channel|>commentary", "find_rooms"),
        ("find_rooms?\u2026???\u2026" + "\u2026" * 600, None),
        ("", None),
    ],
)
def test_an_unreadable_tool_name_is_not_a_call(transport, written, read):
    """BUG-1871: it stood in the history as a call that was made, and the turn was lost."""
    _, script = transport
    reply = Reply()
    reply._body = named(written)
    script.append(reply)
    asked = manager("openai", {"api_key": "k"}).generate_with_tools(MESSAGES, TOOLS)
    if read is None:
        with pytest.raises(lm.MalformedToolCallError):
            run(asked)
    else:
        assert run(asked)["tool_calls"][0]["function"]["name"] == read


# ── local Ollama: its own chat route ─────────────────────────────────────────────


class OllamaReply(Reply):
    def __init__(self, message, done_reason="stop"):
        super().__init__()
        self._body = {"message": message, "done_reason": done_reason, "done": True}


CALLED = [
    *MESSAGES,
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "c1", "function": {"name": "find_spaces", "arguments": '{"name": "7.31"}'}}
        ],
    },
    {"role": "tool", "tool_call_id": "c1", "content": '{"status": "ok"}'},
]


@pytest.mark.parametrize("base", ["http://ollama:11434", "http://ollama:11434/v1/"])
def test_local_ollama_is_given_the_window_the_other_calls_use(transport, monkeypatch, base):
    """Its OpenAI route takes no context size, so the model would load again with a small one."""
    monkeypatch.setenv("OLLAMA_NUM_CTX", "16384")
    sent, script = transport
    script.append(
        OllamaReply(
            {"content": "", "tool_calls": [{"function": {"name": "f", "arguments": {"a": 1}}}]}
        )
    )
    out = run(manager("ollama", {"base_url": base}).generate_with_tools(CALLED, TOOLS))
    assert sent[0]["url"] == "http://ollama:11434/api/chat"
    body = sent[0]["json"]
    assert body["options"]["num_ctx"] == 16384 and body["stream"] is False
    assert body["tools"] == TOOLS
    asked, answered = body["messages"][2:]
    assert asked["tool_calls"] == [
        {"function": {"name": "find_spaces", "arguments": {"name": "7.31"}}}
    ]
    assert answered == {"role": "tool", "content": '{"status": "ok"}', "tool_name": "find_spaces"}
    (call,) = out["tool_calls"]
    assert out["finish_reason"] == "tool_calls" and call["id"]
    assert call["function"] == {"name": "f", "arguments": '{"a": 1}'}


def test_local_ollama_answers_when_no_tool_is_offered(transport):
    sent, script = transport
    script.append(OllamaReply({"content": "21 degrees."}))
    m = manager("ollama", {"base_url": "http://ollama:11434"})
    out = run(m.generate_with_tools(CALLED, TOOLS, force_answer=True))
    assert "tools" not in sent[0]["json"]
    assert out == {"content": "21 degrees.", "tool_calls": [], "finish_reason": "stop"}


def test_a_conversation_that_fits_is_left_alone():
    assert lm.fit_messages(CALLED, TOOLS, 10_000) is CALLED


def test_the_oldest_results_give_way_first_then_the_earlier_turns():
    """The instructions, the question and the newest result are never shortened."""

    def result(i):
        return {"role": "tool", "tool_call_id": f"c{i}", "content": f"status {i} " + "x" * 5000}

    def call(i):
        return {"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}"}]}

    earlier = [
        {"role": "user", "content": "earlier question " + "q" * 600},
        {"role": "assistant", "content": "earlier answer " + "a" * 600},
    ]
    system, question = MESSAGES
    chat = [system, *earlier, question, call(1), result(1), call(2), result(2), call(3), result(3)]

    some = lm.fit_messages(chat, [], 13_000)
    assert some[5]["content"].startswith("status 1 ") and len(some[5]["content"]) < 500
    assert some[7] == result(2) and some[9] == result(3) and some[1:3] == earlier

    tight = lm.fit_messages(chat, [], 6_300)
    assert tight[:2] == [system, question]
    assert tight[-1] == result(3)
    assert chat[5] == result(1), "the caller's own list must not change"
