# -*- coding: utf-8 -*-
"""Whether a language model can do what OntoSage asks of one, tried and not looked up.

A service that lists its models may still refuse the key for writing, and a model that writes well
may be unable to look anything up, which is most of what is asked of it here. So the check goes the
way of a real question, with the code that answers one (``LLMManager``): reach the service, get a
word from the model, have it call a lookup, and have it answer from what the lookup gave.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Dict, List, Tuple

import httpx

from orchestrator.services import model_dialect, saved_models
from orchestrator.services.saved_models import SavedModel

#: Longest that one step may take. A model that is loaded from disk first needs most of it.
STEP_S = 90.0
_ROOM, _READING = "4.01", "21.7"
_LOOKUP = {
    "type": "function",
    "function": {
        "name": "latest_reading",
        "description": "The latest reading of one kind of sensor in one room of the building.",
        "parameters": {
            "type": "object",
            "properties": {
                "room": {"type": "string", "description": "The room's number"},
                "kind": {"type": "string", "description": "temperature, humidity or CO2"},
            },
            "required": ["room", "kind"],
        },
    },
}
_ASKED = [
    {
        "role": "system",
        "content": "You answer questions about a building. Look every figure up; never guess one.",
    },
    {"role": "user", "content": f"What is the temperature in room {_ROOM} now?"},
]


def why(exc: BaseException) -> str:
    """Why a model service did not answer, in words; a timeout had none at all."""
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
        return "it did not answer in time"
    if isinstance(exc, httpx.HTTPStatusError):
        refused = exc.response.status_code
        return (
            "it refused the key" if refused in (401, 403) else f"it answered with error {refused}"
        )
    if isinstance(exc, httpx.ConnectError):
        return "nothing answers at its address"
    from orchestrator.llm_manager import out_of_credit

    said = str(exc)
    found = re.search(r"(?:HTTP|Error code:) (\d{3})", said)
    code = int(found[1]) if found else 0
    if code in (401, 403):
        return "it refused the key"
    if out_of_credit(exc):
        return "the key is right, but the account has no credit left"
    if code == 429:
        return "it says that it is asked too often"
    return said[:300] or type(exc).__name__


async def models_of(one: SavedModel, seconds: float = 8.0) -> List[str]:
    """The names of the models a service has. Raises when it cannot be reached or refuses."""
    if one.service == "ollama":
        base = one.url[: -len("/v1")] if one.url.endswith("/v1") else one.url
        url, listed, name = f"{base}/api/tags", "models", "name"
    else:
        url, listed, name = f"{one.url}/models", "data", "id"
    headers = {"Authorization": f"Bearer {one.api_key}"} if one.api_key else {}
    async with httpx.AsyncClient(timeout=seconds, follow_redirects=False) as client:
        response = await client.get(url, headers=headers)
        response.raise_for_status()
        held = response.json()
    rows = held.get(listed) if isinstance(held, dict) else None
    return sorted({str(r.get(name)) for r in rows or [] if isinstance(r, dict) and r.get(name)})


def _has(names: List[str], model: str) -> bool:
    """Whether a list has the model; some services put a folder or a tag round its name."""
    plain = {n.split("/", 1)[1] if n.startswith("models/") else n for n in names}
    return bool({model, f"{model}:latest"} & (plain | set(names)))


async def _writes(manager: Any) -> str:
    text = await manager.generate("Reply with the one word: ready", temperature=0.0)
    return f"It wrote: {str(text).strip()[:60]}"


async def _looks_up(manager: Any) -> Tuple[str, Dict[str, Any]]:
    reply = await manager.generate_with_tools(_ASKED, [_LOOKUP])
    calls = reply.get("tool_calls") or []
    asked_for = str(((calls or [{}])[0].get("function") or {}).get("arguments") or "")
    if _ROOM not in asked_for:
        raise ValueError(
            "it answered without looking the figure up. OntoSage needs a model that can call tools"
        )
    return "It asked for the reading of the right room", calls[0]


async def _answers_from(manager: Any, call: Dict[str, Any]) -> str:
    held = [
        *_ASKED,
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {
            "role": "tool",
            "tool_call_id": call.get("id") or "call_1",
            "content": f'{{"room": "{_ROOM}", "kind": "temperature", "value": {_READING}, "unit": "°C"}}',
        },
    ]
    reply = await manager.generate_with_tools(held, [_LOOKUP], force_answer=True)
    text = str(reply.get("content") or "").strip()
    if _READING not in text:
        raise ValueError(f"it did not give the figure it was handed. It wrote: {text[:120]}")
    return f"It wrote: {text[:120]}"


async def check(one: SavedModel, temperature: float = 0.1) -> Dict[str, Any]:
    """Try a model. ``{ok, steps: [{name, ok, said, seconds}], models, left_out}``."""
    from orchestrator.llm_manager import LLMManager

    steps: List[Dict[str, Any]] = []
    names: List[str] = []

    async def step(name: str, work: Any) -> Any:
        started = time.monotonic()
        try:
            got = await asyncio.wait_for(work, STEP_S)
            said, ok = (got[0] if isinstance(got, tuple) else got), True
        except Exception as exc:
            got, said, ok = None, why(exc), False
        steps.append(
            {"name": name, "ok": ok, "said": said, "seconds": round(time.monotonic() - started, 1)}
        )
        return got

    async def reach() -> str:
        names.extend(await models_of(one))
        if names and not _has(names, one.model):
            raise ValueError(f"it has no model called {one.model}")
        return f"It has {len(names)} model{'' if len(names) == 1 else 's'}, this one among them"

    if await step("Reach the service", reach()):
        manager = LLMManager(saved_models.as_config(one, temperature), f"check {one.url}")
        manager._breaker.reset()
        if await step("Write a word", _writes(manager)):
            called = await step("Look something up", _looks_up(manager))
            if called:
                await step("Answer from what it found", _answers_from(manager, called[1]))
    route = one.url if one.service != "ollama" else ""
    return {
        "ok": len(steps) == 4 and all(s["ok"] for s in steps),
        "steps": steps,
        "models": names,
        # What it refused and is now sent without, or under another name.
        "left_out": sorted(model_dialect.known(route, one.model)),
    }
