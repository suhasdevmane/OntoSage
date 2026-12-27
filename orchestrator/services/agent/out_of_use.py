# -*- coding: utf-8 -*-
"""What an answer says of things that are out of use, set beside what the lookups found.

Two faults of one kind, both of a facility somebody would walk to. "Are there accessible loos up
there?", asked from a wheelchair, was told yes, of the one on that floor that is isolated for works
(BUG-2384). And "the lift outage" was named to an executive, of a building whose lifts all work.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Sequence

_OUT_RE = re.compile(
    r"\bout[\s-]of[\s-](?:service|order|use|action)\b|\bnot\s+(?:working|available|usable|in\s+(?:use|service))\b|"
    r"\b(?:unavailable|isolated|closed|broken|degraded|faulty|suspended|outages?|awaiting\s+repair)\b|"
    r"\b(?:can(?:not|['\u2019]t|\s+not)|do\s+not|don['\u2019]t)\s+(?:be\s+)?used?\b",
    re.IGNORECASE,
)
#: What a building has that people ride, open, drink from or are kept warm by.
_THING = (
    r"lifts?|elevators?|escalators?|boilers?|chillers?|toilets?|loos?|showers?|water\s+(?:points?|"
    r"fountains?)|kitchens?|pumps?|fans?|generators?|barriers?|shutters?|doors?|turnstiles?"
)
_AN_OUTAGE_RE = re.compile(
    rf"\b(?P<a>{_THING})\s+(?:outage|breakdown|failure)\b|\b(?:outage|breakdown|failure)\s+of\s+(?:the\s+|a\s+)?"
    rf"(?P<b>{_THING})\b|\b(?P<c>{_THING})\s+(?:is|are|remains?)\s+(?:currently\s+|still\s+|also\s+)?(?:out\s+of\s+"
    r"(?:service|order)|broken|not\s+working)\b",
    re.IGNORECASE,
)
_NONE_RE = re.compile(r"\b(?:no|not|none|any|never|if|whether|without|nor)\b|n['\u2019]t\b", re.I)
_WORDS_RE = re.compile(r"[a-z]{4,}")
_SAY_LITTLE = frozenset(
    "room floor building facility point area space main first second third".split()
)


def _stem(word: str) -> str:
    low = re.sub(r"\s+", " ", word.lower())
    return low[:-1] if low.endswith("s") else low


def given_though_out_of_use(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """That a facility on the floor asked about is out of service, when the answer leaves it out."""
    text = (answer or "").lower()
    if not text or _OUT_RE.search(text):
        return ""
    for step in steps:
        result = step.get("result")
        broken = result.get("marked_out_of_service") if isinstance(result, dict) else None
        for one in broken or []:
            if not one.get("on_the_floor_asked_about"):
                continue
            label = str(one.get("label") or "")
            named = {_stem(w) for w in _WORDS_RE.findall(label.lower())} - _SAY_LITTLE
            where = str(one.get("location") or "").lower()
            if any(w in text for w in named) or (where and where in text):
                return (
                    f"it leaves out that {label} ({one.get('location') or one.get('on_floor')}) is "
                    "marked out of service. Say that first, then where the nearest one is that can "
                    "be used, by the records of the other floors"
                )
    return ""


def _rows(value: Any, under: str = "") -> Iterator[str]:
    """Every row of a result as one text, with the name of the list it is in."""
    if isinstance(value, dict):
        own = [f"{k} {v}" for k, v in value.items() if not isinstance(v, (dict, list))]
        if own:
            yield f"{under} {' ; '.join(own)}".replace("_", " ").lower()
        for key, inner in value.items():
            if isinstance(inner, (dict, list)):
                yield from _rows(inner, f"{under} {key}")
    elif isinstance(value, list):
        for inner in value:
            yield from _rows(inner, under)
    elif value is not None:
        yield f"{under} {value}".replace("_", " ").lower()


def an_outage_nobody_recorded(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """That the answer names something as out of use which no lookup shows to be, or ""."""
    said: List[str] = []
    for m in _AN_OUTAGE_RE.finditer(answer or ""):
        begins = max((answer or "").rfind(c, 0, m.start()) for c in ".\n;")
        if not _NONE_RE.search((answer or "")[begins + 1 : m.end()]):
            said.append(m.group("a") or m.group("b") or m.group("c"))
    if not said:
        return ""
    rows = [r for s in steps for r in _rows(s.get("result")) if _OUT_RE.search(r)]
    # A person, or a document, may say it in other words: only a thing named nowhere is refused.
    for thing in said:
        if not any(_stem(thing) in r for r in rows):
            return (
                f"it says that the {_stem(thing)} is out of use, and no lookup above shows that. "
                "Leave it out, or look it up with what_is_wrong_now"
            )
    return ""
