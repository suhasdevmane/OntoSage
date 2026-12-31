# -*- coding: utf-8 -*-
""" "Which meeting room do you mean?" is asked once.

"How many people are in the meeting room?" was asked back which one. The next turn, "and
upstairs?", names no room and says where to look, and got the same question again (30 December
2026). Somebody who was asked and does not say which one means any of them: all are read.
"""

from __future__ import annotations

import re
from typing import Any, Sequence

_WHICH_KIND_RE = re.compile(
    r"^\W*which\s+(?P<kind>[a-z][a-z -]{2,38}?)\s+do\s+you\s+mean\?", re.IGNORECASE
)
_A_NUMBER_RE = re.compile(r"\d")


def _of(message: Any, name: str) -> str:
    held = message.get(name) if isinstance(message, dict) else getattr(message, name, "")
    return str(held or "")


def kind_asked_about(earlier: Sequence[Any]) -> str:
    """The kind of room the last reply asked about, "meeting room", or "". Newest message last."""
    last = next((m for m in reversed(list(earlier or ())) if _of(m, "role") == "assistant"), None)
    found = _WHICH_KIND_RE.match(_of(last, "content")) if last is not None else None
    kind = found.group("kind").lower() if found else ""
    return "" if kind in ("one", "room") else kind


def context(question: str, earlier: Sequence[Any]) -> str:
    """What the loop is told of a question that was asked back and not answered, or ""."""
    kind = kind_asked_about(earlier)
    if not kind or _A_NUMBER_RE.search(question or ""):
        return ""
    several = kind if kind.endswith("s") else f"{kind}s"
    return (
        f"The reply before asked which {kind} is meant, and the person has not said. Do not ask "
        f"again. Where this turn goes on from that question, look up all of them where it says: "
        f"the place '{several} upstairs', '{several} on floor 2' or '{several}'. Give the whole and "
        "the rooms that stand out, and say that all of them were read."
    )
