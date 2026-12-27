"""A greeting, a thank-you or a goodbye and nothing else, answered without a model call.

Measured on 25 December 2026: "Hi there" took 17 s, because the whole classifier prompt was read
to learn that nothing was asked. Off unless ``AGENT_FIRST_NO_WAIT``.

Only a text that is a pleasantry from start to end is taken. "Hi, is 7.31 free?" and "Thanks, and
the humidity?" ask something and go on as they are.
"""

from __future__ import annotations

import re
from typing import Optional

_GREETING = (
    r"(?:hi+|hiya|hello+|hey+|howdy|greetings|good\s+(?:morning|afternoon|evening|day))"
    r"(?:\s+(?:there|again|all|everyone|ontosage))?"
)
_HOW_ARE_YOU = r"how\s+(?:are\s+you(?:\s+(?:doing|today))*|is\s+it\s+going)|how['’]?s\s+it\s+going"
_THANKS = (
    r"(?:(?:ok(?:ay)?|great|perfect|lovely|brilliant|cool|got\s+it)[\s,.!]*)?"
    r"(?:thanks|thank\s+you|thx|cheers|much\s+appreciated)"
    r"(?:\s+(?:a\s+lot|very\s+much|so\s+much|again|for\s+(?:that|your\s+help|the\s+help)))*"
)
_PLEASED = (
    r"that(?:['’]?s|\s+is|\s+was)\s+(?:all(?:\s+(?:for\s+now|i\s+need(?:ed)?))?|great|perfect|"
    r"helpful|very\s+helpful|(?:really\s+)?useful|good\s+to\s+know)|"
    r"that\s+(?:really\s+)?help(?:s|ed)(?:\s+a\s+lot)?"
)
_BYE = r"(?:good\s*)?bye(?:\s*bye)?|see\s+you(?:\s+(?:later|soon))?|have\s+a\s+(?:good|nice)\s+\w+"
_GAP = r"[\s,.!?:;)(\-]*"


def _only(*parts: str) -> "re.Pattern[str]":
    one = "|".join(f"(?:{p})" for p in parts)
    return re.compile(rf"^{_GAP}(?:(?:{one}){_GAP})+$", re.IGNORECASE)


_GREETING_RE = _only(_GREETING, _HOW_ARE_YOU)
_THANKS_RE = _only(_THANKS, _PLEASED)
_BYE_RE = _only(_BYE, _THANKS, _PLEASED)


def reply(text: str, building: str = "") -> Optional[str]:
    """What to answer to a pleasantry, or None when the text says anything else."""
    said = str(text or "").strip()
    if not said or len(said) > 60:
        return None
    if _GREETING_RE.match(said):
        place = building or "this building"
        return (
            f"Hello! I'm OntoSage. Ask me about {place} in your own words: how a room is right "
            "now, where something is, what is booked, or which room would suit you."
        )
    if _THANKS_RE.match(said):
        return "You're welcome. Ask me anything else about the building."
    if _BYE_RE.match(said):
        return "Goodbye! Come back whenever you have a question about the building."
    return None


def enabled() -> bool:
    """Whether a pleasantry is answered at once (``AGENT_FIRST_NO_WAIT``)."""
    from shared.config import settings

    return bool(getattr(settings, "AGENT_FIRST_NO_WAIT", False))
