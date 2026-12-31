# -*- coding: utf-8 -*-
"""What to do when one way out of the building cannot be used.

"If the main exit is blocked by smoke, what is the alternative route?" was answered with a route
from the register of step-free routes, which ends at a refuge on the first floor: a place to wait
for people who cannot use the stairs. The evacuation procedure and the marked fire exits say what
to do, so both are looked up first, and an answer that sends everybody to a refuge is sent back
(31 December 2026). Nothing here names a building or an exit of one.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from . import one_sentence

_ASKS_RE = one_sentence.compiled(
    r"^(?=.*\b(?:if|when|alternative|another|other|else|instead|what\s+(?:do|should)|how\s+(?:do|should|can|would)|"
    r"where\s+(?:do|should|can))\b).*"
    r"\b(?:exit|way\s+out|stairs?|staircase|stairwell|escape\s+route|route\s+out|doors?)\b[^.?!]*\b(?:blocked|"
    r"(?:full\s+of|filled\s+with)\s+smoke|on\s+fire|cut\s+off|impassable)\b",
    re.IGNORECASE,
)
_AN_EXIT_RE = re.compile(
    r"\b(?:fire|marked|nearest|other|another|alternative|safe|clear|emergency)\s+(?:\w+\s+){0,2}exits?\b",
    re.IGNORECASE,
)
_REFUGE_RE = re.compile(r"\brefuge\b", re.IGNORECASE)
CONTEXT = (
    "One way out cannot be used. What to do is the evacuation procedure below: another marked fire "
    "exit, by the stairs, never through smoke and never by a lift. Name the exits that were found. A "
    "route in a register of step-free routes leads to a refuge for people who cannot use stairs: "
    "give it as that and never as the way out."
)


def asks(question: str) -> bool:
    """Whether a question is about getting out when an exit or the stairs cannot be used."""
    return bool(_ASKS_RE.search(question or ""))


def lookups(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The evacuation procedure and the fire exits, for such a question."""
    if not asks(question):
        return []
    return [
        ("find_facility_or_topic", {"text": "evacuation procedure"}),
        ("find_places", {"text": "fire exit"}),
    ]


def objection(question: str, text: str) -> str:
    """What is wrong with an answer that gives a refuge as the way out, or ""."""
    if not asks(question) or not _REFUGE_RE.search(text or "") or _AN_EXIT_RE.search(text):
        return ""
    return (
        "it gives a refuge as the way out. A refuge is where people who cannot use the stairs wait "
        "for help. Answer from the evacuation procedure: leave by another marked fire exit, name "
        "the fire exits that were found, and mention the refuge only for those who cannot use stairs"
    )
