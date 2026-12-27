# -*- coding: utf-8 -*-
"""A follow-up said in full, before anything is looked up for it.

"Is there another one close by?", after a toilet was reported out of order, was answered with the
next planned closure of the building. "Which are still open?", after the accidents, with one of
six. "How much of it gets recycled?", with how full the bins are. On three sets of conversations
nobody had prepared for, under half of the turns were good, and most of the bad ones were short
follow-ups: the model had to work out what "it" is and choose a lookup in one step, and every
lookup made before it is asked (the known shapes, the search by meaning) saw the few words alone.

The pipeline has always rewritten such a turn for its lanes, but after the loop had looked. Here
the loop gets the same help first. The words in full are used to look things up and are shown to
the model beside the words as typed; they never replace them, so a wrong reading can be seen.

Whatever goes wrong here, the turn goes on with the words as typed.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence

from shared.utils import get_logger

logger = get_logger(__name__)

#: Seconds this may take. A turn is slower by at most this much when the gateway is busy.
_TIME_LIMIT_S = 12.0
#: How much of the answers before is shown. A list is picked from by its place or its words.
_LAST_ANSWER = 1400
_ANSWER_BEFORE = 300
_TURNS = 3

#: Words that stand for something said before. A message of a few words may leave its subject out
#: and hold none of them ("which floor was coldest").
_LEANS_RE = re.compile(
    r"\b(?:it|its|that|those|these|they|them|their|one|ones|another|others?|same|either|neither|"
    r"latter|former|else|then|instead|enough|"
    r"this(?!\s+(?:morning|afternoon|evening|week|weekend|month|term|quarter|year|building)\b)|"
    r"(?<!is\s)(?<!are\s)(?<!was\s)(?<!were\s)there(?!\s+(?:is|are|was|were|any)\b))\b",
    re.IGNORECASE,
)
_FEW_WORDS = 9
#: Words that join a message to the turn before it.
_GOES_ON_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|right|well|yes|no)\W+)?(?:and|but|so|also|what\s+about|how\s+about|what\s+if)\b",
    re.IGNORECASE,
)
#: Asked of the assistant's own answer or work, where the words as typed say it all.
_OF_THE_ANSWER_RE = re.compile(
    r"^\W*(?:thanks?|thank\s+you|ok(?:ay)?|great|cheers|yes|no|hi|hello|bye)\b\W*$"
    r"|\bhow\s+do\s+you\s+know\b|\bare\s+you\s+(?:sure|certain)\b|\bhow\s+(?:sure|certain)\b"
    # "Is anything late from last month?", after the bookings of today, became "late bookings".
    r"|^\W*(?:is|are)\s+(?:there\s+)?(?:anything|something)\s+(?:\w+\s+){0,2}?(?:late|overdue|due|"
    r"behind)\b(?!.*\b(?:there|it|that|those|them|these)\b)",
    re.IGNORECASE,
)

#: The wording of the pipeline's own rewriter (``dialogue_agent.rewrite_to_standalone``). Read
#: side by side on 66 follow-ups, it left about 5 wrong or half said and one written for this step
#: about 17 ("why that building?", "is the coldest floor unusual for the building?"), and it was
#: the faster one (3 s against 4 s; at worst 8 s against 20 s).
_ASK = (
    "You rewrite a user's latest message into a fully self-contained question for a "
    "smart-building assistant.\n\nConversation so far:\n{turns}\n\n"
    'Latest user message: "{question}"\n\n'
    "Rewrite the latest message so it can be understood with NO prior context. Resolve "
    'references such as "there", "that", "it", "those", "the same", "again" to the concrete '
    "entity (room, floor, zone, sensor, system, or time period) mentioned earlier. Preserve the "
    "user's intent and any NEW details they added. Keep time expressions exactly as the "
    'conversation wrote them ("today", "yesterday", "last week", "this morning"): never turn them '
    "into calendar dates and never add a year. If the message is already self-contained, return "
    "it unchanged. Return ONLY the rewritten question - no quotes, labels, or explanation."
)

Generate = Callable[[str], Awaitable[str]]


def on() -> bool:
    """Whether follow-ups are read in full (``AGENT_FOLLOW_UPS_IN_FULL``)."""
    from shared.config import settings

    return bool(getattr(settings, "AGENT_FOLLOW_UPS_IN_FULL", False))


def leans(question: str, history: Sequence[Dict[str, Any]]) -> bool:
    """Whether a message may need the turns before it to be understood."""
    text = (question or "").strip()
    if not text or not any(t.get("role") == "user" for t in history):
        return False
    if _OF_THE_ANSWER_RE.search(text):
        return False
    few = len(text.split()) <= _FEW_WORDS
    return few or bool(_LEANS_RE.search(text) or _GOES_ON_RE.search(text))


def _plain(text: Any) -> str:
    """Text with one kind of space, hyphen and quote, as models write several."""
    out = re.sub(r"[\u00a0\u2000-\u200b\u202f]", " ", str(text or ""))
    out = re.sub(r"[\u2010-\u2014]", "-", out)
    return " ".join(out.replace("\u2019", "'").replace("\u2018", "'").split())


#: Numbers said in words, as people say them. "The second floor" said in full as "floor 2" names
#: the same floor, and was thrown away as a number nobody had given.
_IN_WORDS = {
    word: str(n)
    for n, words in enumerate(
        (
            ("ground", "zero"),
            ("one", "first"),
            ("two", "second", "both", "twice"),
            ("three", "third"),
            ("four", "fourth"),
            ("five", "fifth"),
            ("six", "sixth"),
            ("seven", "seventh"),
            ("eight", "eighth"),
            ("nine", "ninth"),
            ("ten", "tenth"),
        )
    )
    for word in words
}


def _numbers(text: str) -> set:
    return set(re.findall(r"\d+(?:\.\d+)*", _plain(text)))


def _numbers_told(text: str) -> set:
    """The numbers in a text, those said in words among them."""
    words = re.findall(r"[a-z]+", _plain(text).lower())
    return _numbers(text) | {_IN_WORDS[w] for w in words if w in _IN_WORDS}


def usable(question: str, full: str, history: Sequence[Dict[str, Any]]) -> str:
    """The message in full, or "" when it says what nobody said or is no message at all."""
    said = _plain(full).strip("\"'` ")
    said = re.sub(r"^(?:last\s+)?message\s*:\s*", "", said, flags=re.IGNORECASE)
    if not said or len(said) > 60 + 3 * max(len(question), 80):
        return ""
    if said.rstrip("?.! ").lower() == _plain(question).rstrip("?.! ").lower():
        return ""
    told = " ".join([question, *(str(t.get("content") or "") for t in history)])
    if not _numbers(said) <= _numbers_told(told):
        return ""  # a year, a room or a limit that stands nowhere in the conversation
    if not _numbers(question) <= _numbers_told(said):
        return ""  # the room the person named was changed for another
    return said


def _turns(history: Sequence[Dict[str, Any]]) -> str:
    """The last few turns, the newest answer at more length than those before it."""
    kept = list(history)[-2 * _TURNS :]
    answers = [i for i, t in enumerate(kept) if t.get("role") == "assistant"]
    lines = []
    for i, turn in enumerate(kept):
        text = _plain(turn.get("content"))
        if turn.get("role") == "user":
            lines.append(f"User: {text[:400]}")
        else:
            most = _LAST_ANSWER if answers and i == answers[-1] else _ANSWER_BEFORE
            lines.append(f"Assistant: {text[:most]}")
    return "\n".join(lines)


async def _by_the_model(prompt: str) -> str:
    from orchestrator.llm_manager import TaskType, llm_manager

    return str(await llm_manager.generate(prompt, task_type=TaskType.REWRITE) or "")


async def read(
    question: str,
    history: Sequence[Dict[str, Any]],
    generate: Optional[Generate] = None,
) -> str:
    """The message in full, or "" when it stands by itself or could not be read."""
    if not on() or not leans(question, history):
        return ""
    prompt = _ASK.format(turns=_turns(history), question=_plain(question))
    try:
        said = await asyncio.wait_for((generate or _by_the_model)(prompt), timeout=_TIME_LIMIT_S)
    except Exception as exc:  # a help, never a reason to fail a turn
        logger.warning(f"[agent.in_full] not read: {type(exc).__name__}: {str(exc)[:120]}")
        return ""
    full = usable(question, said, history)
    refused = "" if full else f" (the model said {_plain(said)[:160]!r})"
    logger.info(f"[agent.in_full] {question!r} -> {full or 'as typed'!r}{refused}")
    return full


def in_words(full: str) -> str:
    """What the model is told of it."""
    if not full:
        return ""
    return (
        f'With the turns before it, this message most likely asks: "{full}". Look up and answer '
        "that, unless the conversation plainly says otherwise."
    )
