# -*- coding: utf-8 -*-
"""The draft answer read beside the question, before it is sent.

"How much rubbish do we produce?" was answered with how full the bins are, "how accurate are the
sensors?" with what they read, and "is there another toilet close by?" with when the building is
closed. Each was built from real lookups and every figure in it was right, so no check of the
figures could object. What was wrong shows as soon as the answer is read beside the question.

So the model reads it once more, as somebody else would. When it says that something else was
asked for, the loop is told so and may look again. Tried on 179 answers graded before: of those it
is asked about it objected to 18 of 27 bad ones and 12 of 65 good ones. An objection costs a second
look, so the good ones are at some risk and the flag is judged by whole answers, not by this.

It never writes the answer and never refuses one. Whatever goes wrong here, the draft is sent.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence

from shared.utils import get_logger

logger = get_logger(__name__)

#: Seconds it may take. A draft that waits longer is sent as it is.
_TIME_LIMIT_S = 15.0
_MOST_OF_A_DRAFT = 3000
_MOST_OF_THE_ANSWER_BEFORE = 600

_ASK = """A person asked the assistant of a building something, and the assistant has drafted a reply.
{before}
The person's message: {question}

Draft reply:
{answer}

Say whether the draft gives the person what they asked for. You cannot check its facts, so do not doubt them. Look only at this:
- Is it about the thing, the place and the period that were asked about, and not about something near them?
- Is it the kind of answer that was asked for: an amount where an amount was asked, a yes or no, a name, a reason, how to do something? A measure of something else is not an answer.
- Does what it concludes follow from what it says?
A draft that says plainly that the building does not hold what was asked is an answer. Extra detail, or a missing nicety, is no fault.

Write one line: YES, or NO: and in one sentence what was asked for and what the draft gives instead."""

#: "No, it cannot" is an answer; the reader took "no" for "does not answer" in five good ones.
_SAYS_NO_RE = re.compile(
    r"^\W*(?:no\b|i\s+(?:cannot|can['\u2019]?t|am\s+not\s+able|do\s+not|don['\u2019]?t)\b)",
    re.IGNORECASE,
)

Generate = Callable[[str], Awaitable[str]]


def on() -> bool:
    """Whether drafts are read again (``AGENT_REREADS_ITS_ANSWER``)."""
    from shared.config import settings

    return bool(getattr(settings, "AGENT_REREADS_ITS_ANSWER", False))


def is_for(answer: str) -> bool:
    """Whether a draft says something that can miss the question.

    A question back is judged elsewhere, and a plain "no" or "not recorded" is an answer, though
    the reader takes each for a miss.
    """
    from orchestrator.services.agent.loop import _says_not_recorded

    text = (answer or "").strip()
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    if not text or first.endswith("?") and len(text) < 300 or _SAYS_NO_RE.match(text):
        return False
    return not _says_not_recorded(text)


def missed(said: str) -> str:
    """What was asked for and what was given instead, in a sentence, or "" when it answers."""
    m = re.match(r"\W*NO\W*[:.,-]\W*(\S.*)", (said or "").strip(), flags=re.IGNORECASE | re.DOTALL)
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


async def _by_the_model(prompt: str) -> str:
    from orchestrator.llm_manager import TaskType, llm_manager

    return str(await llm_manager.generate(prompt, task_type=TaskType.REWRITE) or "")


async def read(
    question: str,
    answer: str,
    history: Sequence[Dict[str, Any]] = (),
    full: str = "",
    generate: Optional[Generate] = None,
) -> str:
    """What the draft misses, in a sentence, or "" when it answers or was not read."""
    if not on() or not is_for(answer):
        return ""
    shown = f'{question}\n(said in full: "{full}")' if full else question
    prompt = _ASK.format(before=_before(history), question=shown, answer=answer[:_MOST_OF_A_DRAFT])
    try:
        said = await asyncio.wait_for((generate or _by_the_model)(prompt), timeout=_TIME_LIMIT_S)
    except Exception as exc:  # a second look, never a reason to lose the first
        logger.warning(f"[agent.reread] not read: {type(exc).__name__}: {str(exc)[:120]}")
        return ""
    found = missed(said)
    if found:
        logger.info(f"[agent.reread] {question!r}: {found}")
    return found
