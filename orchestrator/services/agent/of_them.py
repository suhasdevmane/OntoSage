# -*- coding: utf-8 -*-
"""An answer to "which of them ...?" that names things the answer before it did not.

"Show me every contract that has already expired" named one. "Which of them are still marked
active?" was then answered with the six contracts that are in force: the register was filtered on
its state, and nobody asked whether its rows are among those spoken of (BUG-2407).

Only codes are compared (SC-101, RM204, AHU-02), which are written the same in both answers.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence

_OF_THEM_RE = re.compile(
    r"^\W*(?:(?:and|so|ok(?:ay)?|but)\W+)*(?:which|what|how\s+many|(?:is|are|do|does|did|was|were|has|have)\s+any|"
    r"any)\s+(?:(?:one|ones|two|three|\w+)\s+)?(?:of|among)\s+(?:them|those|these)\b",
    re.IGNORECASE,
)
_A_CODE_RE = re.compile(r"\b(?P<kind>[A-Z]{2,6})[-\u2010-\u2013]?(?P<rest>\d[\w\u2010-\u2013-]*)")
#: The answer before did not name them all: one that it left out may be meant.
_NOT_ALL_RE = re.compile(
    r"\b(?:\d+\s+(?:more|others?)|and\s+(?:more|others)|not\s+(?:listed|shown|named)|the\s+(?:first|top)\s+\w+|"
    r"examples?|such\s+as|including|e\.g\.)\b",
    re.IGNORECASE,
)


def _codes(text: str) -> Dict[str, List[str]]:
    """The codes a text names, by the letters they begin with, as they are written without dashes."""
    out: Dict[str, List[str]] = {}
    for found in _A_CODE_RE.finditer(text or ""):
        code = found.group("kind") + re.sub(r"\W", "", found.group("rest"))
        out.setdefault(found.group("kind"), [])
        if code not in out[found.group("kind")]:
            out[found.group("kind")].append(code)
    return out


def objection(question: str, answer: str, history: Sequence[Dict[str, Any]]) -> str:
    """What is wrong with an answer that goes beyond "them", in words to act on, or ""."""
    if not _OF_THEM_RE.search(question or ""):
        return ""
    before = next(
        (
            str(t.get("content") or "")
            for t in reversed(list(history))
            if t.get("role") == "assistant"
        ),
        "",
    )
    if not before or _NOT_ALL_RE.search(before):
        return ""
    named, said = _codes(before), _codes(answer)
    for kind, codes in said.items():
        beyond = [c for c in codes if c not in named.get(kind, [])]
        if named.get(kind) and beyond:
            return (
                f"the question is only of those your last answer named: {', '.join(named[kind][:12])}. "
                f"{', '.join(beyond[:6])} were not among them. Answer for those alone from their "
                "own fields; if none of them is so, say that none is, and what they are instead"
            )
    return ""
