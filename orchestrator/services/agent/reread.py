# -*- coding: utf-8 -*-
"""The draft answer read beside the question and the lookups, before it is sent.

"How much rubbish do we produce?" was answered with how full the bins are, and every figure in it
was right. "One lift is available: Passenger Lift 1. It is not currently in service" stood beside a
log that says the lift works again. Of 160 answers to questions nobody had seen, graded on 28
December 2026, about six in ten of the weak ones had what was asked in their lookups, or said more
than the lookups do. No check of the figures can object to that.

So the model reads the draft once more, as somebody else would, with the question and what the
lookups returned. When it finds a fault the loop is told of it and may correct the answer or look
again. Reading the question and the draft alone was tried first and acted in 2 turns of 40.

It never writes the answer and never refuses one. Whatever goes wrong here, the draft is sent; and
when the corrected answer does not pass the checks of its figures, the draft is.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence

from shared.utils import get_logger

logger = get_logger(__name__)

#: Seconds it may take. A draft that waits longer is sent as it is.
_TIME_LIMIT_S = 15.0
_MOST_OF_A_DRAFT = 3000
_MOST_OF_THE_ANSWER_BEFORE = 600
#: Characters of one lookup, and of all of them together.
_MOST_OF_A_LOOKUP = 6000
_MOST_OF_THE_LOOKUPS = 24000

_ASK = """You check a reply before it is sent. A person asked the assistant of a building something. The assistant made the lookups below and drafted a reply from them.
{before}
The person's message: {question}

What the lookups returned:
{lookups}

Draft reply:
{answer}

Read the lookups again with the question in mind, then judge the draft. It has a fault only when one of these is true:
A. MISSED: the lookups hold a more direct or more complete answer to the question than the draft gives, or the draft leaves out something in them that changes what the person would do.
B. UNSUPPORTED: the draft states as a fact of this building something the lookups do not say, or says it otherwise than they do (another amount, unit, period, place, cause or condition), or contradicts itself.
C. BESIDE: the draft answers something else than what was asked, though the words are alike.
D. UNLOOKED: the draft says it is not recorded or does not know, or stays general, and an obvious register, reading or document was never looked at.
Style, order, politeness and extra detail are no faults. Most drafts have none.

Reply with one line: OK, or the letter, a colon, and in one sentence what is wrong with the words of the draft and what the lookups say instead."""

Generate = Callable[[str], Awaitable[str]]


def on() -> bool:
    """Whether drafts are read again (``AGENT_REREADS_ITS_ANSWER``)."""
    from shared.config import settings

    return bool(getattr(settings, "AGENT_REREADS_ITS_ANSWER", False))


def is_for(answer: str) -> bool:
    """Whether a draft says something. A question back is judged elsewhere."""
    text = (answer or "").strip()
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return bool(text) and not (first.endswith("?") and len(text) < 300)


def missed(said: str) -> str:
    """What is wrong with the draft, in a sentence, or "" when nothing is."""
    m = re.match(
        r"[\W_]*[ABCD][\W_]*(?:(?:missed|unsupported|beside|unlooked)\b[\W_]*)?[:.)\u2013-][\W_]*(\S.*)",
        (said or "").strip(),
        flags=re.IGNORECASE | re.DOTALL,
    )
    return " ".join(m.group(1).split())[:400] if m else ""


def _before(history: Sequence[Dict[str, Any]]) -> str:
    """The turn before, which a follow-up is read with."""
    asked = [str(t.get("content") or "") for t in history if t.get("role") == "user"]
    told = [str(t.get("content") or "") for t in history if t.get("role") == "assistant"]
    if not asked:
        return ""
    lines = f"\nBefore that the person asked: {' '.join(asked[-1].split())[:400]}\n"
    if told:
        lines += f"and was told: {' '.join(told[-1].split())[:_MOST_OF_THE_ANSWER_BEFORE]}\n"
    return lines


def _of_the_lookups(steps: Sequence[Dict[str, Any]]) -> str:
    """What each lookup was asked and returned, as the model was shown it."""
    from .loop import for_the_model

    told = [
        f"[{n}] {s.get('tool')} {json.dumps(s.get('arguments') or {}, ensure_ascii=False, default=str)}"
        f" -> {for_the_model(s.get('result') or {})[:_MOST_OF_A_LOOKUP]}"
        for n, s in enumerate(steps, 1)
    ]
    return "\n".join(told)[:_MOST_OF_THE_LOOKUPS]


async def _by_the_model(prompt: str) -> str:
    from orchestrator.llm_manager import TaskType, llm_manager

    return str(await llm_manager.generate(prompt, task_type=TaskType.REWRITE) or "")


async def read(
    question: str,
    answer: str,
    steps: Sequence[Dict[str, Any]],
    history: Sequence[Dict[str, Any]] = (),
    full: str = "",
    generate: Optional[Generate] = None,
) -> str:
    """What is wrong with the draft, in a sentence, or "" when nothing is or it was not read."""
    if not on() or not is_for(answer) or not steps:
        return ""
    shown = f'{question}\n(said in full: "{full}")' if full else question
    prompt = _ASK.format(
        before=_before(history),
        question=shown,
        lookups=_of_the_lookups(steps),
        answer=answer[:_MOST_OF_A_DRAFT],
    )
    try:
        said = await asyncio.wait_for((generate or _by_the_model)(prompt), timeout=_TIME_LIMIT_S)
    except Exception as exc:  # a second look, never a reason to lose the first
        logger.warning(f"[agent.reread] not read: {type(exc).__name__}: {str(exc)[:120]}")
        return ""
    found = missed(said)
    if found:
        logger.info(f"[agent.reread] {question!r}: {found}")
    return found
