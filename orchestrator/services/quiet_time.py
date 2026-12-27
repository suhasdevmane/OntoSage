"""Whether anybody is waiting for an answer, for work that nobody is waiting for.

The anomaly sweep reads 2,500 series and compares them, for ten minutes of every hour and once
after each start. On one machine it shares the processor, the disk and the heat budget with the
model, and a question asked beside it took up to five times as long (BUG-1901). Such work asks
here before each heavy step and lets the person go first, for a limited time: it must end too.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from typing import Dict

#: Turns under way: a ticket and when it was taken.
_TURNS: Dict[int, float] = {}
_TICKETS = itertools.count(1)
_LAST_END = 0.0

#: A turn older than this ended without saying so, and holds nobody up.
FORGOTTEN_AFTER_S = 600.0
#: A follow-up question comes soon after an answer.
SETTLE_S = 3.0
#: The longest one step of background work waits.
AT_MOST_S = 30.0


def begin() -> int:
    """A turn has begun; the ticket is given back to ``end``."""
    ticket = next(_TICKETS)
    _TURNS[ticket] = time.monotonic()
    return ticket


def end(ticket: int) -> None:
    """The turn with this ticket has ended, however it ended."""
    global _LAST_END
    if _TURNS.pop(ticket, None) is not None:
        _LAST_END = time.monotonic()


def is_quiet() -> bool:
    """Whether no turn is under way and none ended a moment ago."""
    now = time.monotonic()
    if any(now - begun < FORGOTTEN_AFTER_S for begun in list(_TURNS.values())):
        return False
    return not _LAST_END or now - _LAST_END >= SETTLE_S


async def wait(at_most_s: float = AT_MOST_S) -> float:
    """Wait for a quiet moment, never longer than ``at_most_s``; the seconds waited."""
    began = time.monotonic()
    while not is_quiet() and time.monotonic() - began < at_most_s:
        await asyncio.sleep(0.5)
    return time.monotonic() - began


def wait_in_thread(at_most_s: float = AT_MOST_S) -> float:
    """The same, for work that runs in a worker thread and not on the event loop."""
    began = time.monotonic()
    while not is_quiet() and time.monotonic() - began < at_most_s:
        time.sleep(0.5)
    return time.monotonic() - began
