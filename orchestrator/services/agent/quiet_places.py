# -*- coding: utf-8 -*-
"""Somewhere to sit and work: which places are meant for it, how loud and how full each is now.

"Where can I find the least crowded place to study?" was answered with an academic office that had
one person in it, with "no such room", or with one study area of five, by what the model chose to
look up (28 December 2026). The building lists its study areas, and one lookup reads them all.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from . import one_sentence

_PLACE = r"(?:places?|spots?|spaces?|rooms?|areas?|corners?|zones?|seats?|somewhere|anywhere|where)"
_TO_WORK = r"(?:stud(?:y|ying)|work(?:ing)?|read(?:ing)?|sit(?:ting)?|focus(?:ed|ing)?|concentrat\w+|revis\w+)"
_QUIET = (
    r"(?<!less )(?:quiet(?:er|est)?|silent|peaceful|calm(?:er|est)?|noise[\s-]free|less\s+noisy)"
)
_EMPTY = (
    r"(?:(?:least|less|not(?:\s+(?:too|so|very))?|un)[\s-]?(?:crowded|busy|occupied|full)|empt(?:y|ier|iest)|"
    r"fewe(?:r|st)\s+people)"
)
_A_PLACE_RE = one_sentence.compiled(rf"\b{_PLACE}\b", re.IGNORECASE)
_LIKE_THAT_RE = re.compile(rf"\b(?P<quiet>{_QUIET})\b|\b(?P<empty>{_EMPTY})\b", re.IGNORECASE)
_TO_WORK_RE = re.compile(rf"\b{_TO_WORK}\b", re.IGNORECASE)
_WANTS_ONE_RE = one_sentence.compiled(
    r"\b(?:where|which|what\s+(?:is|are)\s+the|is\s+there|are\s+there|any|find|suggest|recommend|show\s+me|"
    r"looking\s+for|need|want|know\s+of|got|give\s+me)\b",
    re.IGNORECASE,
)
#: One room said by its number, a booking, a rule, or a sensor's own quiet is another question.
_ANOTHER_QUESTION_RE = re.compile(
    r"\d|\b(?:book|reserve\w*|booking|meetings?|people\s+who|why|how|if|when|will|should|sensors?\s+"
    r"(?:detect|hear)|sound|path|route|zones?\s+being|maintained|enforce\w*|rules?|usually|always|"
    r"all\s+the\s+time|supposed|loud|yesterday|tomorrow|last|temperature|lights?|equipment|working\s+properly)\b",
    re.IGNORECASE,
)


#: Several people at one thing, and not a desk to be alone at.
_TOGETHER_RE = re.compile(
    r"\b(?:collaborat\w*|(?:group|team)[\s-]?(?:work\w*|stud(?:y|ies|ying)|projects?|tasks?)|"
    r"brain\s?storm\w*|(?:work|study|sit)(?:ing)?\s+(?:together|(?:in|as|with)\s+(?:a|my|our)\s+"
    r"(?:small\s+)?(?:group|team)))\b",
    re.IGNORECASE,
)


def to_work_together(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What is read first for "which zones are best for collaborative work?", or nothing.

    It was answered with the heating zone of one floor: the search found no place meant for a
    group, and the register of workspaces says of each whether a group can work there
    (30 December 2026).
    """
    text = question or ""
    if not _TOGETHER_RE.search(text) or not _A_PLACE_RE.search(text):
        return []
    if not _WANTS_ONE_RE.search(text) or _ANOTHER_QUESTION_RE.search(text):
        return []
    return [
        ("query_records", {"register": "Workspace profile", "where": {"groupFriendly": "true"}}),
        ("search_everything", {"text": text}),
    ]


def lookups(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What is read first for "is there a quiet place to work?", or nothing."""
    text = question or ""
    together = to_work_together(text)
    if together:
        return together
    like = _LIKE_THAT_RE.search(text)
    if not like or not _A_PLACE_RE.search(text) or not _WANTS_ONE_RE.search(text):
        return []
    if _ANOTHER_QUESTION_RE.search(text):
        return []
    # "Quieter" is than where the person is, and has a lookup of its own.
    of_every_room = like.group("empty") or not re.fullmatch(
        r"quiet|silent|peaceful|calm|noise[\s-]free", like.group("quiet"), re.IGNORECASE
    )
    if of_every_room and not _TO_WORK_RE.search(text):
        return []  # "which rooms are empty?", "which room is the quietest?"
    order = ["people", "noise"] if like.group("empty") else ["noise", "people"]
    readings = [{"quantity": quantity, "best": "lowest"} for quantity in order]
    return [
        ("find_rooms", {"kind": "study area", "readings": readings}),
        ("search_everything", {"text": text}),
    ]
