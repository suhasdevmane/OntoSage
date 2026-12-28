# -*- coding: utf-8 -*-
"""What a turn of the tool loop looked up and wrote, kept in a file for measuring.

An answer alone does not show why it is wrong: whether the right record was never looked for, or
was before the model and misread. Of 160 answers graded by hand on 28 December 2026 the faults
could only be sorted by asking again, and an answer asked again is another answer.

With ``AGENT_TRANSCRIPTS_TO`` set to a file, each turn adds one JSON line: the question, the
lookups with what the model was shown of them, its answer, and what was decided. The file holds
people's questions, so the setting is empty unless somebody measures, and nothing reads the file
in the running system.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Sequence

from shared.utils import get_logger

logger = get_logger(__name__)


def where() -> str:
    """The file turns are kept in, or "" when none is."""
    from shared.config import settings

    return str(getattr(settings, "AGENT_TRANSCRIPTS_TO", "") or "").strip()


def line(
    question: str,
    full: str,
    history: Sequence[Dict[str, Any]],
    out: Dict[str, Any],
    record: Dict[str, Any],
    told: str = "",
) -> Dict[str, Any]:
    """One turn as it is kept; ``told`` is what the model was told before any lookup."""
    from .loop import for_the_model

    return {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "question": question,
        "full": full,
        "told": told,
        "before": [
            {"role": t.get("role"), "content": str(t.get("content") or "")[:1500]}
            for t in list(history)[-4:]
        ],
        "steps": [
            {
                "tool": s.get("tool"),
                "arguments": s.get("arguments"),
                "status": s.get("status"),
                "shown": for_the_model(s.get("result") or {}),
            }
            for s in out.get("steps") or []
        ],
        "draft": out.get("answer") or "",
        # The draft that was read beside its lookups, and what was found wrong with it.
        "first_draft": out.get("first_draft") or "",
        "found_wrong": out.get("another_thing") or "",
        "answer": record.get("text") or "",
        "accepted": bool(record.get("accepted")),
        "reason": record.get("reason") or "",
        "told_to_correct": record.get("told_to_correct") or "",
        "model_calls": out.get("model_calls"),
        "seconds": out.get("seconds"),
    }


def _add(path: str, row: Dict[str, Any]) -> None:
    to = Path(path)
    to.parent.mkdir(parents=True, exist_ok=True)
    with to.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


async def keep(
    question: str,
    full: str,
    history: Sequence[Dict[str, Any]],
    out: Dict[str, Any],
    record: Dict[str, Any],
    told: str = "",
) -> None:
    """Add the turn to the file, when one is set. An answer never waits on it or fails by it."""
    path = where()
    if not path:
        return
    try:
        row = line(question, full, history, out, record, told)
        await asyncio.get_running_loop().run_in_executor(None, _add, path, row)
    except Exception as exc:  # measuring must not cost anybody an answer
        logger.warning(f"[agent.transcript] not kept: {type(exc).__name__}: {str(exc)[:120]}")
