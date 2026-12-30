# -*- coding: utf-8 -*-
"""Settings changed in the console, put to work by a restart.

A container is given the values of ``.env`` when it is MADE, and keeps them through every restart.
So a setting changed in the console did nothing until somebody typed ``docker compose up -d`` on the
machine itself, which is what the console is there to spare them (CAVEAT-178). The console now notes
which settings it changed; at the next start those are read from ``.env`` again, before anything
else reads a setting.

A note is dropped as soon as the container is made anew: it then has the value already, or was given
another on purpose. Addresses and passwords that the other containers were started with are left
alone, since this process alone with a new one would be shut out.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional

#: Beside the other things this building's containers keep between restarts.
NOTE = Path("/app/volumes/artifacts/settings_changed_in_console.json")
ENV = Path("/app/.env")

#: What other containers were started with, or what Docker Compose sets for this one.
_OTHERS_TOO = re.compile(
    r"^(?:(?:REDIS|RAG_SERVICE|CODE_EXECUTOR|WHISPER_STT|GRAPHDB|QDRANT|MONGO|MONGODB|POSTGRES"
    r"|POSTGRES_USER)_(?:HOST|PORT|URL|URI|USER|USERNAME|PASSWORD|DB|DATABASE|REPOSITORY)"
    r"|(?:MCP|WEBUI|COMPOSE|EMBEDDING)_\w+|\w*(?:_DIR|_PATH|_FILE|_MEM_LIMIT|_PORT_HOST)"
    r"|PIPELINE_API_KEY|BUILDING_ID|GIT_SHA|BUILD_TIME)$"
)
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


def needs_new_containers(keys: Iterable[str]) -> List[str]:
    """Of these settings, the ones a restart cannot apply: ``docker compose up -d`` does."""
    return sorted(k for k in keys if _OTHERS_TOO.match(k))


def _mark(value: Optional[str]) -> str:
    """A value as it can be compared later, without keeping it: some are passwords."""
    return "" if value is None else hashlib.sha256(value.encode("utf-8")).hexdigest()


def value_of(raw: str) -> str:
    """One value as Docker Compose reads it from the file."""
    text = raw.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return re.split(r"\s+#", text, maxsplit=1)[0].strip()


def _read(note: Path) -> Dict[str, str]:
    try:
        held = json.loads(note.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in held.items()} if isinstance(held, dict) else {}
    except (OSError, ValueError):
        return {}


def _keep(note: Path, held: Dict[str, str]) -> None:
    try:
        note.write_text(json.dumps(held, indent=1), encoding="utf-8")
    except OSError:
        pass  # no such folder outside the container; a restart then applies nothing, as before


def changed(keys: Iterable[str], note: Path = NOTE) -> None:
    """Note that the console changed these settings, with what this container was given for each."""
    held = _read(note)
    for key in keys:
        if not _OTHERS_TOO.match(key):
            held.setdefault(key, _mark(os.environ.get(key)))
    _keep(note, held)


def apply(note: Path = NOTE, env: Path = ENV) -> List[str]:
    """Take the noted settings from ``.env`` into this process. Returns their names."""
    held = _read(note)
    if not held or not env.is_file():
        return []
    lines = env.read_text(encoding="utf-8", errors="replace").splitlines()
    now = {m[1]: value_of(m[2]) for m in map(_LINE.match, lines) if m}
    done, left = [], {}
    for key, given in held.items():
        if _mark(os.environ.get(key)) != given:
            continue  # the container was made anew since, with a value of its own
        left[key] = given
        if key in now:
            os.environ[key] = now[key]
            done.append(key)
    if left != held:
        _keep(note, left)
    return done
