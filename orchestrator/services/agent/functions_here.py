# -*- coding: utf-8 -*-
"""What a building's records say it does not do, told as something it does.

"How do you manage standby load?" was answered "all sockets are switched off automatically when a
room is unoccupied (BF-033)". That row says that the building does not switch its sockets, and the
question was put to the model with the row's name alone (30 December 2026).
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Sequence, Tuple

from . import registers as reg

_NEGATED_RE = re.compile(
    r"\b(?:no|not|never|none|nobody|nothing|neither|nor|without|lacks?|cannot|absent|missing|instead|"
    r"rather\s+than)\b|n['\u2019]t\b",
    re.IGNORECASE,
)
_SENTENCE_RE = re.compile(r"[^.!?\n]+(?:[.!?](?!\s|$)[^.!?\n]*)*")
_STEM_ENDS_RE = re.compile(r"(?:ings?|ed|es|s)$")
#: Words of a name that say little of what is done.
_SAY_LITTLE = frozenset(
    "when nobody there that with from into after before their them this".split()
)


def _stems(text: str) -> set:
    words = re.findall(r"[a-z]{4,}", (text or "").lower())
    return {_STEM_ENDS_RE.sub("", w) for w in words if w not in _SAY_LITTLE}


def _not_here(value: Any) -> Iterator[Tuple[str, str, str]]:
    """The id, the name and the explanation of each row of a result that is not in the building."""
    if isinstance(value, dict):
        if reg.in_this_building(value) == reg.NOT_HERE:
            name = str(reg.without_that(value.get("name") or ""))
            yield str(value.get("id") or ""), name, str(value.get("howItWorks") or "")
        for inner in value.values():
            yield from _not_here(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _not_here(inner)


def _in_the_notes(before: str) -> List[Tuple[str, str, str]]:
    """The same from the notes that are given with a question, one row in a line."""
    found = re.findall(rf"(\S+) {re.escape(reg.NOT_HERE)}([^\n]+)", before or "")
    return [(row, name.strip(), "") for row, name in found]


def told_as_done(answer: str, steps: Sequence[Dict[str, Any]], before: str = "") -> str:
    """That the answer tells as done what a record says is not in this building, or ""."""
    rows = [r for s in steps for r in _not_here(s.get("result"))] + _in_the_notes(before)
    if not rows:
        return ""
    for sentence in _SENTENCE_RE.findall(answer or ""):
        if _NEGATED_RE.search(sentence):
            continue
        said = _stems(sentence)
        for row, name, how in rows:
            words = _stems(name)
            by_id = bool(row) and re.search(rf"(?<![\w-]){re.escape(row)}(?![\w-])", sentence)
            if by_id or (len(words) >= 2 and words <= said):
                return (
                    f"it tells '{name}' ({row}) as something the building does, and that record "
                    f"says it is NOT in this building{': ' + how if how else ''}. Say plainly that "
                    "the building does not do it, and then what it does"
                )
    return ""
