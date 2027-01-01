# -*- coding: utf-8 -*-
"""Which language model answers is the owner's choice, made in the console and taken back there.

Offline. The model services below are small servers in this process, so what is tested is what goes
over the wire: the setting a service refuses, the key it refuses, the server that is gone.
"""

import importlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from orchestrator import admin_models
from orchestrator.llm_manager import LLMManager
from orchestrator.services import (
    admin_config,
    circuit_breaker,
    model_check,
    model_dialect,
)
from orchestrator.services import saved_models as sm

pytestmark = pytest.mark.unit

llm = importlib.import_module("orchestrator.llm_manager")
ROOT = Path(__file__).resolve().parents[1]

OURS = {
    "MODEL_PROVIDER": "hosted",
    "HOSTED_LLM_BASE_URL": "http://first:8000/v1",
    "HOSTED_LLM_MODEL": "small:20b",
    "HOSTED_LLM_API_KEY": "key-of-first",
}
LARGE = {
    "SAVED_MODEL_1_NAME": "The large one",
    "SAVED_MODEL_1_SERVICE": "own_server",
    "SAVED_MODEL_1_URL": "http://second:18100/v1",
    "SAVED_MODEL_1_MODEL": "large:27b",
    "SAVED_MODEL_1_API_KEY": "key-of-second",
    "SAVED_MODEL_1_AT_ONCE": "2",
}


class _Service:
    """A model service that speaks the OpenAI protocol, with refusals of its own."""

    def __init__(self, refuses=(), status=0, says="ready", calls=True, error="no"):
        self.refuses, self.status, self.says, self.calls = tuple(refuses), status, says, calls
        self.got, self.error = [], error
        service = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code, body):
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._send(200, {"data": [{"id": "a-model"}, {"id": "b-model"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                service.got.append((body, self.headers.get("Authorization")))
                if service.status:
                    return self._send(service.status, {"error": {"message": service.error}})
                for name in service.refuses:
                    if name in body:
                        text = f"Unsupported parameter: '{name}' is not supported with this model."
                        return self._send(400, {"error": {"message": text}})
                return self._send(200, service.reply(body))

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def reply(self, body):
        message, finish = {"role": "assistant", "content": self.says}, "stop"
        if self.calls and body.get("tools") and body.get("tool_choice") != "none":
            call = {
                "name": "latest_reading",
                "arguments": '{"room": "4.01", "kind": "temperature"}',
            }
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c1", "type": "function", "function": call}],
            }
            finish = "tool_calls"
        return {
            "id": "x",
            "object": "chat.completion",
            "created": 0,
            "model": body["model"],
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def service(monkeypatch):
    """Make services; they are closed, and what was learnt of them forgotten, afterwards."""
    made = []
    model_dialect.forget()
    monkeypatch.setattr(llm, "OPENAI_RATE_LIMIT_DELAY", 0)
    monkeypatch.setattr(llm, "LLM_BACKOFF_BASE_S", 0.01)
    monkeypatch.setattr(llm, "OPENAI_RETRY_DELAY_S", 0.01)

    def make(**how):
        made.append(_Service(**how))
        return made[-1]

    yield make
    for one in made:
        one.close()
    model_dialect.forget()
    circuit_breaker.note_another_answers(0)


def _manager(url, name="test", model="a-model"):
    one = sm.SavedModel(0, model, "own_server", url, model, "a-key", 2)
    manager = LLMManager(sm.as_config(one, 0.1), f"{name} {url}")
    manager._breaker.reset()
    return manager


# ── Kept in .env, changed there and back ──────────────────────────────────────────────────────


def test_changing_the_model_and_back_gives_the_settings_that_were_there():
    env = {**OURS, **LARGE}
    env.update(sm.to_use(sm.saved(env)[0], env))
    assert (env["HOSTED_LLM_MODEL"], env["HOSTED_LLM_API_KEY"]) == ("large:27b", "key-of-second")
    assert env["HOSTED_PIPELINE_CONCURRENCY"] == env["HOSTED_LLM_MAX_CONCURRENCY"] == "2"
    assert sm.in_use(env).number == 1

    first = next(m for m in sm.saved(env) if m.model == "small:20b")  # saved by itself
    env.update(sm.to_use(first, env))
    assert {k: env[k] for k in OURS} == OURS
    assert sm.in_use(env).number == first.number


def test_a_model_that_is_in_use_is_not_saved_twice():
    env = {**OURS, **LARGE}
    for _ in range(3):
        for number in (1, 2):
            one = next((m for m in sm.saved(env) if m.number == number), None)
            env.update(sm.to_use(one or sm.saved(env)[0], env))
    assert len(sm.saved(env)) == 2


def test_ollama_on_this_computer_is_asked_in_its_own_way():
    one = sm.SavedModel(3, "x", "ollama", "http://host.docker.internal:11434/v1", "small:20b")
    changes = sm.to_use(one, {})
    assert changes["MODEL_PROVIDER"] == "local"
    assert changes["OLLAMA_BASE_URL"] == "http://host.docker.internal:11434"
    assert sm.as_config(one, 0.1)["provider"] == "ollama"


def test_the_stand_in_is_never_the_chosen_model_itself():
    env = {**OURS, **LARGE, sm.STAND_IN: "1"}
    assert sm.stand_in(env).model == "large:27b"
    assert sm.stand_in({**env, **sm.to_use(sm.saved(env)[0], env), sm.STAND_IN: "1"}) is None
    assert sm.stand_in({**env, sm.STAND_IN: "9"}) is None


def test_a_stand_in_that_is_chosen_changes_places_with_the_one_before():
    env = {**OURS, **LARGE, sm.STAND_IN: "1"}
    env.update(sm.to_use(sm.saved(env)[0], env))
    assert (sm.in_use(env).model, sm.stand_in(env).model) == ("large:27b", "small:20b")
    env.update(sm.to_use(sm.stand_in(env), env))
    assert (sm.in_use(env).model, sm.stand_in(env).model) == ("small:20b", "large:27b")


def test_a_kept_key_does_not_follow_a_changed_address():
    held = sm.saved(LARGE)[0]
    same = sm.SavedModel(1, "n", "own_server", "http://second:18100/v1", "other")
    assert sm.with_key_of(same, held).api_key == "key-of-second"
    moved = sm.SavedModel(1, "n", "own_server", "http://elsewhere/v1", "other")
    assert sm.with_key_of(moved, held).api_key == ""


@pytest.mark.parametrize(
    "service_id,url,model,key,word",
    [
        ("openai", "https://api.openai.com/v1", "m", "", "asks for a key"),
        ("openai", "http://api.openai.com/v1", "m", "k", "https://"),
        ("own_server", "model-server:8000", "m", "", "must begin with"),
        ("own_server", "http://model-server:8000/v1", "two words", "", "without spaces"),
        ("own_server", "http://model-server:8000/v1", "m", "", None),
        ("nobody", "http://model-server:8000/v1", "m", "", "choose where"),
    ],
)
def test_the_form_says_what_is_missing(service_id, url, model, key, word):
    said = "; ".join(sm.problems(sm.SavedModel(0, "", service_id, url, model, key)))
    assert (word in said) if word else (said == "")


def test_every_service_of_the_list_can_be_shown_and_used():
    ids = [s["id"] for s in sm.services()]
    assert len(ids) == len(set(ids)) and {"own_server", "ollama", "openai", "ollama_cloud"} <= set(
        ids
    )
    for s in sm.services():
        assert s["name"] and s["says"] and s["key"] in ("yes", "maybe", "no")
        assert s["address"] or s["example"]
        if s["leaves"]:
            assert (s["address"] or s["example"]).startswith("https://") and s["key"] == "yes"


# ── A service that does not take every setting ────────────────────────────────────────────────


async def test_a_refused_setting_is_sent_otherwise_and_only_once_refused(service):
    s = service(refuses=("max_tokens", "temperature"))
    m = _manager(s.url)
    first = await m.generate_with_tools(model_check._ASKED, [model_check._LOOKUP])
    assert first["tool_calls"]
    asked = len(s.got)
    await m.generate_with_tools(model_check._ASKED, [model_check._LOOKUP])
    assert len(s.got) == asked + 1  # sent right the first time from now on
    last = s.got[-1][0]
    assert "max_tokens" not in last and "temperature" not in last and last["max_completion_tokens"]


async def test_plain_writing_gets_past_the_same_refusals(service):
    s = service(refuses=("temperature", "reasoning_effort"))
    m = _manager(s.url)
    assert await m.generate("Say it", temperature=0.0) == "ready"
    assert await m.generate("Say it", temperature=0.0) == "ready"
    assert "temperature" not in s.got[-1][0]


def test_only_a_refusal_that_names_a_setting_is_learnt():
    model_dialect.forget()
    body = {"max_tokens": 5, "messages": []}
    no = model_dialect.learn
    assert not no("u", "m", 400, "the prompt is too long for max_tokens", body)
    assert not no("u", "m", 500, "Unsupported parameter: 'max_tokens'", body)
    assert not no("u", "m", 400, "Unsupported parameter: 'messages'", body)
    assert no(
        "u", "m", 400, "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens'", body
    )
    assert model_dialect.spoken("u", "m", body) == {"max_completion_tokens": 5, "messages": []}
    model_dialect.forget()


# ── Another model answers while the chosen one is gone ────────────────────────────────────────


async def test_the_stand_in_answers_when_the_server_is_gone(service):
    s = service(says="from the second")
    m = _manager("http://127.0.0.1:9/v1", "gone")
    m.stand_in = _manager(s.url, "second", "b-model")
    assert await m.generate("Say it") == "from the second"
    reply = await m.generate_with_tools(model_check._ASKED, [model_check._LOOKUP])
    assert reply["tool_calls"]
    assert not circuit_breaker.model_is_unavailable()  # the reader is not told that nobody answers


async def test_the_stand_in_answers_when_the_server_is_up_and_cannot_write(service):
    broken, s = service(status=500), service(says="from the second")
    m = _manager(broken.url, "broken")
    m.stand_in = _manager(s.url, "second")
    assert await m.generate("Say it") == "from the second"


async def test_an_empty_account_is_not_asked_again_before_the_stand_in(service, monkeypatch):
    monkeypatch.setattr(llm, "OPENAI_RETRY_DELAY_S", 30)
    broke, s = service(status=429, error="You have no credits remaining."), service(says="second")
    m = _manager(broke.url, "broke")
    m.stand_in = _manager(s.url, "second")
    assert await m.generate("Say it") == "second"
    assert (await m.generate_with_tools(model_check._ASKED, [model_check._LOOKUP]))["tool_calls"]
    assert len(broke.got) <= 6  # the client library's own quick repeats, and none of ours


async def test_the_chosen_model_answers_as_long_as_it_can(service):
    mine, other = service(says="mine"), service(says="other")
    m = _manager(mine.url, "mine")
    m.stand_in = _manager(other.url, "other")
    assert await m.generate("Say it") == "mine"
    assert other.got == []


async def test_without_a_stand_in_a_failure_stays_a_failure(service):
    m = _manager(service(status=500).url, "alone")
    with pytest.raises(Exception):
        await m.generate("Say it")


# ── Trying a model before it is used ──────────────────────────────────────────────────────────


async def test_a_model_is_tried_the_way_a_question_goes(service):
    s = service(says="It is 21.7 °C in room 4.01.", refuses=("temperature",))
    r = await model_check.check(sm.SavedModel(0, "", "own_server", s.url, "a-model", "k"))
    assert r["ok"] and [x["ok"] for x in r["steps"]] == [True] * 4
    assert r["left_out"] == ["temperature"] and r["models"] == ["a-model", "b-model"]


@pytest.mark.parametrize(
    "how,model,steps,word",
    [
        ({"calls": False}, "a-model", 3, "call tools"),
        ({"status": 401}, "a-model", 2, "refused the key"),
        ({"status": 402}, "a-model", 2, "no credit left"),
        ({}, "no-such-model", 1, "no model called"),
        ({"says": "It is warm."}, "a-model", 4, "did not give the figure"),
    ],
)
async def test_a_model_that_cannot_do_it_is_told_why(service, how, model, steps, word):
    s = service(**how)
    r = await model_check.check(sm.SavedModel(0, "", "own_server", s.url, model, "k"))
    assert not r["ok"] and len(r["steps"]) == steps and word in r["steps"][-1]["said"]


# ── The console's routes ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def console(monkeypatch, tmp_path):
    """The routes over a .env of their own; ``client.dropped`` counts forgotten answers."""
    env = tmp_path / ".env"
    env.write_text("".join(f"{k}={v}\n" for k, v in {**OURS, **LARGE}.items()), encoding="utf-8")
    monkeypatch.setattr(admin_config, "_ENV_SEARCH_PATHS", [env])
    dropped = []

    async def forget():
        dropped.append(1)

    app = FastAPI()
    app.include_router(admin_models.router(lambda perm: (lambda: perm), forget))
    client = TestClient(app)
    client.env, client.dropped = env, dropped
    return client


BASE = "/api/v1/admin/models"


def test_no_route_gives_a_key_back(console):
    said = console.get(BASE).text
    assert "key-of" not in said and '"key_set":true' in said.replace(" ", "")


def test_a_model_is_chosen_and_kept_answers_go(console):
    assert console.post(f"{BASE}/use", json={"number": 1}).json()["data"]["restart_required"]
    data = console.get(BASE).json()["data"]
    assert data["chosen"]["number"] == 1 and len(data["saved"]) == 2 and console.dropped == [1]


def test_an_edit_without_a_key_keeps_the_one_that_is_held(console):
    body = {
        "number": 1,
        "service": "own_server",
        "url": "http://second:18100/v1",
        "model": "large:27b",
        "name": "New name",
        "at_once": 3,
    }
    assert console.put(BASE, json=body).json()["success"]
    env = admin_config.env_values()
    assert env["SAVED_MODEL_1_API_KEY"] == "key-of-second" and env["SAVED_MODEL_1_AT_ONCE"] == "3"


def test_the_model_in_use_is_not_removed_and_a_removed_one_takes_its_key(console):
    console.post(f"{BASE}/use", json={"number": 1})
    assert not console.delete(f"{BASE}/1").json()["success"]
    assert console.delete(f"{BASE}/2").json()["success"]
    assert "key-of-first" not in console.env.read_text(encoding="utf-8")


def test_the_routes_ask_for_an_administrator():
    asked = []

    def require(permission):
        asked.append(permission)

        def nobody():
            raise HTTPException(status_code=401)

        return nobody

    app = FastAPI()
    app.include_router(admin_models.router(require, None))
    client = TestClient(app)
    assert set(asked) == {"system:admin"}
    assert client.get(BASE).status_code == 401
    assert client.post(f"{BASE}/use", json={"number": 1}).status_code == 401
    assert client.delete(f"{BASE}/1").status_code == 401


def test_every_button_of_the_page_does_something():
    page = (ROOT / "config-panel/html/models.js").read_text(encoding="utf-8")
    actions = page[page.index("const M_ACTIONS") :]
    for name in set(re.findall(r'data-m="(\w+)"', page)):
        assert re.search(rf"^  {name}: ", actions, re.MULTILINE), name
    assert "models.js" in (ROOT / "config-panel/html/index.html").read_text(encoding="utf-8")
