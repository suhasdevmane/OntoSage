# -*- coding: utf-8 -*-
"""Solved examples: the lookups that answered questions most like this one.

A small model that is given twenty-two lookups and a question takes the wrong one, or none, for a
third to a half of plain questions nobody prepared for (sets A to D, 26 December 2026). What each
lookup is for stands in its description; which of them a question in everyday words needs is
easier to see from a question like it. So the few nearest of ``config/agent_lookups.yaml`` are
put beside the question. They are about no building, and they decide nothing: the model chooses,
and every check of its answer stands as it was.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

import yaml

from shared.utils import get_logger

logger = get_logger(__name__)

_FILE = Path(__file__).resolve().parents[3] / "config" / "agent_lookups.yaml"
_SHOWN = 3
#: Less alike than this, an example is mostly about something else. Read off the nearest examples
#: of the 80 spent questions of sets C and D with bge-large-en-v1.5; another model needs its own look.
_LIKE_ENOUGH = 0.62
#: And one this much less alike than the best is a different kind of question.
_MUCH_LESS = 0.15

Embed = Callable[[List[str]], Awaitable[List[List[float]]]]

_KEPT: Dict[str, Any] = {}
_LOCK: Optional[asyncio.Lock] = None


def load(path: Path = _FILE) -> List[Dict[str, Any]]:
    """The examples of the file: what is asked, and the lookups that answer it."""
    try:
        held = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    except (OSError, yaml.YAMLError) as exc:
        logger.warning(f"[agent.examples] not read: {type(exc).__name__}: {exc}")
        return []
    return [e for e in held if isinstance(e, dict) and e.get("ask") and e.get("use")]


def plain(question: str) -> str:
    """A question without its numbers and names of days, which say nothing of its kind."""
    said = re.sub(r"\b\d+\.\d+\w?\b", "this room", question or "")
    said = re.sub(r"\b(?:floor|level)\s+\d+\b", "this floor", said, flags=re.IGNORECASE)
    return " ".join(said.split())


def _length(vector: Sequence[float]) -> float:
    return math.sqrt(sum(x * x for x in vector)) or 1.0


def nearest(
    asked: Sequence[float], held: Sequence[Sequence[float]], most: int = _SHOWN
) -> List[Tuple[int, float]]:
    """(which, how alike) of the vectors nearest to one, best first, those too far left out."""
    size = _length(asked)
    alike = [(i, sum(a * b for a, b in zip(asked, v)) / (size * _length(v))) for i, v in enumerate(held)]  # fmt: skip
    alike.sort(key=lambda x: -x[1])
    least = max(_LIKE_ENOUGH, alike[0][1] - _MUCH_LESS) if alike else 0.0
    return [(i, round(s, 3)) for i, s in alike[:most] if s >= least]


def _call(lookup: Dict[str, Any]) -> str:
    [(tool, args)] = lookup.items()
    return f"{tool} {json.dumps(args or {}, ensure_ascii=False)}"


def said(example: Dict[str, Any]) -> str:
    """One example in a line."""
    line = f'- "{example["ask"]}" -> {_call(example["use"])}'
    if example.get("then"):
        line += f", then {_call(example['then'])}"
    return line + (f" ({example['note']})" if example.get("note") else "")


async def _vectors(embed: Embed, examples: Sequence[Dict[str, Any]]) -> List[List[float]]:
    """The examples' vectors, worked out once for each process and state of the file."""
    global _LOCK
    if _LOCK is None:
        _LOCK = asyncio.Lock()
    key = json.dumps([e["ask"] for e in examples])
    async with _LOCK:
        if _KEPT.get("key") != key:
            _KEPT.update(key=key, vectors=await embed([plain(e["ask"]) for e in examples]))
    return _KEPT["vectors"]


async def in_words(question: str, embed: Optional[Embed]) -> str:
    """The examples most like a question, for the model, or "" when none is or none can be found."""
    if embed is None or len((question or "").split()) < 3:
        return ""
    examples = load()
    if not examples:
        return ""
    try:
        held = await _vectors(embed, examples)
        [asked] = await embed([plain(question)])
    except Exception as exc:  # a help, never a reason to fail a turn
        logger.warning(f"[agent.examples] none given: {type(exc).__name__}: {exc}")
        return ""
    like = nearest(asked, held)
    if not like:
        return ""
    logger.info(f"[agent.examples] {[(examples[i]['ask'][:40], s) for i, s in like]}")
    return (
        "How questions like this one are looked up here. Where one asks the same kind of thing, "
        "make its lookup with this question's own place, quantity and dates; pass over the "
        "others:\n" + "\n".join(said(examples[i]) for i, _ in like)
    )
