# -*- coding: utf-8 -*-
"""What the chat asks for itself, answered without asking the building.

Open WebUI sends requests of its own beside a person's questions: a title for the conversation,
tags, follow-up questions, the rest of a half-typed line. OntoSage is the only model it knows, so
they arrive here looking like a question. Each took a whole pipeline turn and was remembered as
something the person had said (BUG-1484). With titles switched off instead, the chat called every
new conversation by the first words of its answer, "<details> <summary>Pipeline st...".

A title is the person's first question, shortened. For the others there is nothing to add.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

#: The first words of every such request, and the block all of them end with.
_ITS_OWN = re.compile(r"^\s*### Task:.*<chat_history>", re.S)
_WANTS_A_TITLE = re.compile(r'"title"\s*:')
_FIRST_SAID = re.compile(
    r"<chat_history>\s*USER:\s*(.*?)(?=\n(?:ASSISTANT|USER):|</chat_history>)", re.S
)
_LONGEST = 60


def title_of(question: str) -> str:
    """A question as the name of its conversation: one line, whole words, at most 60 signs."""
    line = " ".join(question.split())
    if len(line) > _LONGEST:
        line = line[:_LONGEST].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"
    return line[:1].upper() + line[1:]


def reply_to(message: Any) -> Optional[str]:
    """The reply to a request of the chat's own, as the JSON it reads; None for a question."""
    text = message if isinstance(message, str) else ""
    if not _ITS_OWN.match(text):
        return None
    said = _FIRST_SAID.search(text) if _WANTS_A_TITLE.search(text) else None
    title = title_of(said[1]) if said else ""
    return json.dumps({"title": title} if title else {}, ensure_ascii=False)
