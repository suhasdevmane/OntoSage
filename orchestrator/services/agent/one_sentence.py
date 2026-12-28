"""Patterns that stay inside one sentence, and do not take "Room 7.31" for the end of it."""

import re
from typing import Pattern

#: A class of "anything but the end of a sentence", as the patterns of this package write it.
_TO_THE_END_RE = re.compile(r"\[\^(?=[^\]]*\.)[^\]]*\]")


def compiled(pattern: str, flags: int = 0) -> Pattern[str]:
    """``re.compile``, where a full stop before a digit ends no sentence.

    "Is it comfortable in Room 7.31?" was understood and "Is Room 7.31 comfortable?" was not:
    the pattern stopped at the stop in the name of the room.
    """
    return re.compile(
        _TO_THE_END_RE.sub(lambda found: rf"(?:{found.group(0)}|\.(?=\d))", pattern), flags
    )
