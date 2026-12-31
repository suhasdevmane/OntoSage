# -*- coding: utf-8 -*-
"""Which kind of thing a question asks about when it asks what is wrong with it.

"Any issues with the elevators?" and "have you had any HVAC problems?" were left to the model,
which looked for a record with that name and said that there were none (28 December 2026). What is
wrong with a kind of thing is one lookup, ``what_is_wrong_now``, told which kind.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from . import by_meaning, one_sentence

_WRONG = (
    r"(?:issues?|problems?|faults?|troubles?|defects?|outages?|breakdowns?|failures?|malfunctions?)"
)
_WHEN = (
    r"(?:right\s+now|now|today|at\s+the\s+moment|currently|recently|lately|at\s+present|"
    r"this\s+(?:week|month)|in\s+(?:the|this)\s+building|here|nearby|yet|before)"
)
_WITH_RE = one_sentence.compiled(
    rf"\b(?:{_WRONG}|(?:any|some)thing\s+(?:is\s+)?(?:wrong|broken|faulty)|what(?:['\u2019]s|\s+is)\s+wrong)"
    rf"\s+with\s+(?:any\s+(?:of\s+)?)?(?:(?:the|our|your|this|that|these)\s+)?"
    rf"(?P<what>[a-z][\w/&-]*(?:\s+[\w/&-]+){{0,3}}?)(?:\s+{_WHEN})*\s*(?:[?.!,;]|$)",
    re.IGNORECASE,
)
_ANY_RE = one_sentence.compiled(
    rf"\b(?:any|ever\s+had(?:\s+any)?)\s+(?:(?:major|recent|current|known|serious|big|other|real|"
    rf"recurring|common)\s+)*(?P<what>[a-z][\w/&-]*(?:\s+[\w/&-]+)?)\s+{_WRONG}\b",
    re.IGNORECASE,
)
#: "Any warnings related to equipment overheating nearby?" took seven lookups, and the alarms of
#: four months were read out as the active ones.
_ALARMS_ABOUT_RE = one_sentence.compiled(
    r"\b(?:any|(?:is|are)\s+there(?:\s+an?)?)\s+(?:(?:active|current|open|new|live)\s+)*"
    r"(?:warnings?|alarms?|alerts?)\s+(?:(?:that\s+(?:is|are)\s+)?relat(?:ed|ing)\s+to|about|regarding|"
    rf"concerning|for|of|on)\s+(?:(?:the|our|any)\s+)?(?P<what>[a-z][\w/&-]*(?:\s+[\w/&-]+){{0,2}}?)"
    rf"(?:\s+{_WHEN})*\s*(?:[?.!,;]|$)",
    re.IGNORECASE,
)
#: What to do about one, who mends it, why and what if are other questions.
_ANOTHER_QUESTION_RE = re.compile(
    r"\b(?:can|could|how|if|when|will|would|should|why|who|whom|report\w*|fix\w*|tell|happens?|"
    r"log|raise|notif\w+|alert\w*|detect\w*|predict\w*|prevent\w*|handle[sd]?|track\w*|"
    r"yesterday|last|caus\w+|comfort\w*)\b",
    re.IGNORECASE,
)
#: A reading says more of these than a log does, or it is no thing that breaks.
_NO_THING_RE = re.compile(
    r"^(?:air|co2|carbon|pm\s?\d|particul\w+|dust|temperature|humidity|noise|sound|light\s+level|comfort|security|safety|"
    r"accessib\w+|privacy|health|data|energy|occupancy|parking|crowd\w*|cleanliness|compliance|"
    r"my|me|it|that|this|them|us|being|using|getting|having)\b",
    re.IGNORECASE,
)
#: Words that choose nothing: all of what is wrong is then asked for.
_ALL_OF_IT = by_meaning.stems(
    "maintenance technical system systems safety building equipment open current other major known "
    "ongoing structural operational infrastructure facility facilities outstanding thing things general"
)


def asked(question: str) -> Tuple[bool, str]:
    """(whether it asks what is wrong with a kind of thing, that kind or "" for all of it)."""
    text = question or ""
    alarms = _ALARMS_ABOUT_RE.search(text)
    found = alarms or _WITH_RE.search(text) or _ANY_RE.search(text)
    rest = text.replace(alarms.group(0), "") if alarms else text
    if not found or _ANOTHER_QUESTION_RE.search(rest):
        return False, ""
    what = " ".join(found.group("what").split())
    if alarms:
        what = " ".join(w for w in what.split() if by_meaning.stems(w) - _ALL_OF_IT)
    if _NO_THING_RE.match(what) or re.search(r"\d", what):
        return False, ""
    return True, what if by_meaning.stems(what) - _ALL_OF_IT else ""


def lookups(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What is read first for "any issues with the lifts?", or nothing."""
    yes, what = asked(question)
    if not yes:
        return []
    return [
        ("what_is_wrong_now", {"about": what} if what else {}),
        ("search_everything", {"text": question}),
    ]
