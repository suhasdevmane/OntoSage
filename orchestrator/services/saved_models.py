# -*- coding: utf-8 -*-
"""The language models an owner has set up, and which of them answers.

A model is a service, an address, a name and, for most services, a key. The owner sets one up once
on the AI & Models page and then changes between them with one press, there and back. Each is kept in
``.env`` as ``SAVED_MODEL_<n>_...``, so its key lies where every other key lies, a new building on
the same computer takes them over (``scripts/new_building.py``) and nothing else has to be backed up.

The model in use is not a note of its own that could be wrong: it is the saved model whose address
and name stand in the settings the system reads (``MODEL_PROVIDER``, ``HOSTED_LLM_*``,
``OLLAMA_*``). ``SAVED_MODEL_STAND_IN`` names the one that answers while the chosen one cannot be
reached (``LLMManager``).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import yaml

_FIELDS = ("NAME", "SERVICE", "URL", "MODEL", "API_KEY", "AT_ONCE")
_KEY = re.compile(r"^SAVED_MODEL_(\d+)_(NAME|SERVICE|URL|MODEL|API_KEY|AT_ONCE)$")
STAND_IN = "SAVED_MODEL_STAND_IN"
#: Sent where a service asks for no key; the OpenAI client refuses an empty one.
NO_KEY = "no-key-needed"
_PLACES = (Path("/app/config"), Path(__file__).resolve().parents[2] / "config")


@dataclass(frozen=True)
class SavedModel:
    """One model that can answer. ``number`` is its place in .env, 0 for one that is not saved."""

    number: int
    name: str
    service: str
    url: str
    model: str
    api_key: str = ""
    at_once: int = 2

    def shown(self) -> Dict[str, Any]:
        """What the console may know: everything but the key itself."""
        held = asdict(self)
        held["key_set"] = held.pop("api_key") not in ("", NO_KEY)
        return held


@lru_cache(maxsize=1)
def services() -> List[Dict[str, Any]]:
    """The services a model can be taken from (config/model_services.yaml)."""
    path = next(
        (p / "model_services.yaml" for p in _PLACES if (p / "model_services.yaml").is_file())
    )
    return list(yaml.safe_load(path.read_text(encoding="utf-8"))["services"])


def _service(service_id: str) -> Dict[str, Any]:
    return next((s for s in services() if s["id"] == service_id), {})


def _is_ollama(service_id: str) -> bool:
    return _service(service_id).get("protocol") == "ollama"


def _number(value: Any, otherwise: int) -> int:
    try:
        return max(1, min(64, int(str(value).strip())))
    except ValueError:
        return otherwise


def saved(env: Mapping[str, str]) -> List[SavedModel]:
    """Every saved model, in order. One without a model name has been taken away."""
    rows: Dict[int, Dict[str, str]] = {}
    for key, value in env.items():
        found = _KEY.match(key)
        if found:
            rows.setdefault(int(found[1]), {})[found[2]] = str(value or "").strip()
    return [
        SavedModel(
            number=n,
            name=row.get("NAME") or row["MODEL"],
            service=row.get("SERVICE") or "own_server",
            url=row.get("URL", "").rstrip("/"),
            model=row["MODEL"],
            api_key=row.get("API_KEY", ""),
            at_once=_number(row.get("AT_ONCE"), 2),
        )
        for n, row in sorted(rows.items())
        if row.get("MODEL")
    ]


def _bare(url: str) -> str:
    """An address without its last part, to compare: Ollama's two routes are one server."""
    url = (url or "").strip().rstrip("/").lower()
    return url[: -len("/v1")] if url.endswith("/v1") else url


def _service_at(url: str, among: str = "own_server") -> str:
    return next(
        (s["id"] for s in services() if s["address"] and _bare(s["address"]) == _bare(url)), among
    )


def in_use(env: Mapping[str, str]) -> SavedModel:
    """The model that the settings name, as the saved one it is, or with number 0."""

    def held(key: str) -> str:
        return str(env.get(key) or "").strip()

    provider = held("MODEL_PROVIDER") or "local"
    if provider == "hosted":
        url, model, key = (
            held("HOSTED_LLM_BASE_URL"),
            held("HOSTED_LLM_MODEL"),
            held("HOSTED_LLM_API_KEY"),
        )
        service, at_once = _service_at(url), _number(held("HOSTED_LLM_MAX_CONCURRENCY"), 4)
    elif provider == "cloud":
        url, model, key = (
            held("OLLAMA_CLOUD_BASE_URL"),
            held("OLLAMA_CLOUD_MODEL"),
            held("OLLAMA_CLOUD_API_KEY"),
        )
        service, at_once = "ollama_cloud", 1
    elif provider == "openai":
        url, model, key = "https://api.openai.com/v1", held("OPENAI_MODEL"), held("OPENAI_API_KEY")
        service, at_once = "openai", 1
    else:
        url, model, key = held("OLLAMA_BASE_URL"), held("OLLAMA_MODEL"), ""
        service, at_once = "ollama", 1
    for one in saved(env):
        if (_bare(one.url), one.model) == (_bare(url), model):
            return one
    return SavedModel(0, model, service, url.rstrip("/"), model, key, at_once)


def stand_in(env: Mapping[str, str]) -> Optional[SavedModel]:
    """The model that answers while the chosen one cannot be reached; none when it is that one."""
    wanted = str(env.get(STAND_IN) or "").strip()
    one = next((m for m in saved(env) if str(m.number) == wanted), None)
    chosen = in_use(env)
    if one is None or (_bare(one.url), one.model) == (_bare(chosen.url), chosen.model):
        return None
    return one


def problems(one: SavedModel) -> List[str]:
    """What is missing before this can be saved, in words for the form."""
    service = _service(one.service)
    said = []
    if not service:
        said.append("choose where the model is")
    if not re.match(r"^https?://[^\s/]+", one.url):
        said.append("the address must begin with http:// or https://")
    if not one.model or re.search(r"\s", one.model):
        said.append("give the model's name as the service writes it, without spaces")
    if service.get("key") == "yes" and not one.api_key:
        said.append(f"{service['name']} asks for a key")
    if service.get("leaves") and one.url.lower().startswith("http://"):
        said.append("a key is only sent to an address that begins with https://")
    return said


def to_save(one: SavedModel, env: Mapping[str, str]) -> Dict[str, str]:
    """The settings that keep this model; a new one takes the first free number."""
    number = one.number
    if not number:
        taken = {m.number for m in saved(env)}
        number = next(n for n in range(1, 1000) if n not in taken)
    values = {
        "NAME": one.name or one.model,
        "SERVICE": one.service,
        "URL": one.url.rstrip("/"),
        "MODEL": one.model,
        "API_KEY": one.api_key,
        "AT_ONCE": str(one.at_once),
    }
    return {f"SAVED_MODEL_{number}_{field}": values[field] for field in _FIELDS}


def to_remove(number: int, env: Mapping[str, str]) -> Dict[str, str]:
    """The settings that take a saved model away, its key with it."""
    changes = {f"SAVED_MODEL_{number}_{field}": "" for field in _FIELDS}
    if str(env.get(STAND_IN) or "").strip() == str(number):
        changes[STAND_IN] = ""
    return changes


def to_use(one: SavedModel, env: Mapping[str, str]) -> Dict[str, str]:
    """The settings that make this model the one that answers.

    A model in use that was never saved is saved first: without that, the way back would be to type
    its address and key again.
    """
    changes: Dict[str, str] = {}
    before = in_use(env)
    if not before.number and before.model and before.url:
        changes.update(to_save(before, env))
    if one.number and str(env.get(STAND_IN) or "").strip() == str(one.number):
        # The two change places: a model cannot stand in for itself.
        saved_as = next((_KEY.match(k)[1] for k in changes if _KEY.match(k)), "")
        changes[STAND_IN] = str(before.number or saved_as)
    if _is_ollama(one.service):
        base = one.url[: -len("/v1")] if one.url.endswith("/v1") else one.url
        return {
            **changes,
            "MODEL_PROVIDER": "local",
            "OLLAMA_BASE_URL": base,
            "OLLAMA_MODEL": one.model,
        }
    return {
        **changes,
        "MODEL_PROVIDER": "hosted",
        "HOSTED_LLM_BASE_URL": one.url,
        "HOSTED_LLM_MODEL": one.model,
        "HOSTED_LLM_API_KEY": one.api_key or NO_KEY,
        # The rest wait here, where the wait is told, and not in the server's own queue.
        "HOSTED_LLM_MAX_CONCURRENCY": str(one.at_once),
        "HOSTED_PIPELINE_CONCURRENCY": str(one.at_once),
    }


def as_config(one: SavedModel, temperature: float) -> Dict[str, Any]:
    """The same, in the shape ``LLMManager`` is started with (``shared.config.get_llm_config``)."""
    if _is_ollama(one.service):
        base = one.url[: -len("/v1")] if one.url.endswith("/v1") else one.url
        return {
            "provider": "ollama",
            "base_url": base,
            "model": one.model,
            "model_fast": one.model,
            "temperature": temperature,
        }
    return {
        "provider": "hosted",
        "base_url": one.url,
        "model": one.model,
        "model_fast": one.model,
        "api_key": one.api_key or NO_KEY,
        "temperature": temperature,
        "at_once": one.at_once,
    }


def with_key_of(one: SavedModel, held: Optional[SavedModel]) -> SavedModel:
    """A form never gets the key back, so an empty one means the key that is kept.

    Only for the same address: a key must not follow a changed address to another server.
    """
    if one.api_key or held is None or _bare(held.url) != _bare(one.url):
        return one
    return replace(one, api_key=held.api_key)
