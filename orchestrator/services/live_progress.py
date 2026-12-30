"""What is being looked up, shown while a person waits, and the panel it is shown in.

Since the tool loop answers first, the panel said "Analyzing your question" for all of the 10 to 60
seconds a turn takes: the lookups happen inside one pipeline step. ``say`` puts each into the
panel as it starts. It works only for a streamed turn that asked for it with ``along``; anywhere
else it does nothing.

The panel is no part of the answer. A chat client sends it back at the head of every earlier
answer, and there it hid the answer itself: the loop cut an earlier message at its first
``<details>`` and saw nothing of what it had said (314 of 413 earlier answers in stored chats), and
the classifier reads 200 characters, of which the panel took 160 (BUG-2059).
"""

import asyncio
import re
from contextlib import suppress
from contextvars import ContextVar
from datetime import datetime
from typing import Any, AsyncIterator, Callable, Dict, Optional, Tuple

from orchestrator.services.pipeline_gate import WAITING_MESSAGE

PANEL_OPEN = "<details>\n<summary>Pipeline steps</summary>\n\n"
PANEL_CLOSE = "\n</details>\n\n"
STEP, SAID = "step", "said"

_END, _FAILED = "end", "failed"
_TELL: "ContextVar[Optional[Callable[[str], None]]]" = ContextVar("live_progress", default=None)
_PANEL_RE = re.compile(
    r"\s*<details>\s*<summary>Pipeline steps</summary>.*?</details>\s*", re.DOTALL
)


def without_the_panel(text: str) -> str:
    """An earlier answer as it was given, without the progress shown above it."""
    said = str(text or "")
    if said.lstrip().startswith(WAITING_MESSAGE):
        said = said.lstrip()[len(WAITING_MESSAGE) :].lstrip()
    found = _PANEL_RE.match(said)
    return said[found.end() :] if found else said


def say(text: str) -> None:
    """Show one line of progress to whoever waits for this turn, if anybody does."""
    tell = _TELL.get()
    if tell and text:
        tell(text)


async def along(steps: AsyncIterator[Any], live: bool) -> AsyncIterator[Tuple[str, Any]]:
    """The pipeline's steps and, when ``live``, what is said within them, in the order they come."""
    if not live:
        async for step in steps:
            yield STEP, step
        return
    queue: "asyncio.Queue[Tuple[str, Any]]" = asyncio.Queue()

    async def run() -> None:
        try:
            async for step in steps:
                queue.put_nowait((STEP, step))
            queue.put_nowait((_END, None))
        except Exception as exc:
            queue.put_nowait((_FAILED, exc))

    token = _TELL.set(lambda text: queue.put_nowait((SAID, text)))
    try:
        task = asyncio.create_task(run())  # it copies this context, and so do the tasks it starts
    finally:
        _TELL.reset(token)
    try:
        while True:
            kind, what = await queue.get()
            if kind == _END:
                return
            if kind == _FAILED:
                raise what
            yield kind, what
    finally:
        if not task.done():  # the reader went away: the turn must not hold the pipeline
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task


_WORDS = {"co2": "CO2", "tvoc": "TVOC", "pm25": "PM2.5", "pm2.5": "PM2.5", "pm10": "PM10"}
#: {what} is the quantity, register, kind or text looked for; {there} the place, with its "in".
_DOING = {
    "read_now": "Reading the latest {what}{there}",
    "read_period": "Reading the {what}{there}",
    "read_over_time": "Reading the {what}{there} over time",
    "compare": "Comparing the {what}",
    "rank_places": "Comparing places by {what}",
    "compare_with_usual": "Comparing the {what}{there} with what is usual",
    "what_is_usual": "Working out the usual {what}{there}",
    "about_this_building": "Reading the facts of the building",
    "find_rooms": "Looking for rooms that fit",
    "find_places": "Finding {what}",
    "find_record": "Finding {what} in the records",
    "query_records": "Reading the records of {what}",
    "query_events": "Reading the log of {what}",
    "query_tables": "Working through the records",
    "do_they_move_together": "Comparing the {what} with another reading",
    "what_else_changed": "Looking for what else changed",
    "find_spikes": "Looking for sudden rises of {what}{there}",
    "is_it_running": "Checking what runs: {what}",
    "what_is_wrong_now": "Checking what is wrong at the moment",
    "what_is_due": "Checking what is due",
    "what_changed": "Checking what has changed",
    "what_can_be_done": "Checking what can be done from here",
    "what_is_measured": "Checking what is measured",
    "find_facility_or_topic": "Looking up {what}",
    "search_documents": "Searching the documents",
    "search_everything": "Searching the building's records",
}


def _plain(value: Any) -> str:
    """An argument as words, with nothing in it that a chat window would render."""
    words = re.sub(r"[^\w\s.,:°%'/-]", " ", str(value or "")).replace("_", " ").split()
    return " ".join(_WORDS.get(w.lower(), w) for w in words)[:60].strip()


def doing(tool: str, arguments: Optional[Dict[str, Any]]) -> str:
    """One lookup in a person's words, as it starts."""
    given = arguments if isinstance(arguments, dict) else {}
    named = ("quantity", "register", "kind", "text", "name", "about", "what")
    what = next((_plain(given[k]) for k in named if given.get(k)), "")
    if given.get("register"):
        what = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", what).lower()  # the class name, "WorkOrder"
    place = _plain(given.get("place"))
    text = _DOING.get(tool, "Looking it up")
    if "{what}" in text and not what:
        return "Looking it up"
    return text.format(what=what, there=f" in {place}" if place else "")


#: What was read, once it has been: the name of the thing, where {what} and {there} are as above.
_READ = {
    "read_now": "the latest {what}{there}",
    "read_period": "{what}{there}",
    "read_over_time": "{what}{there}, step by step",
    "compare": "{what} in each of the places or periods compared",
    "rank_places": "{what}, place by place",
    "compare_with_usual": "{what}{there} beside what is usual",
    "what_is_usual": "the usual {what}{there}",
    "about_this_building": "the facts of the building",
    "find_rooms": "the rooms and what they have",
    "find_places": "places called {what}",
    "find_record": "the record of {what}",
    "query_records": "the {what} records",
    "query_events": "the {what} log",
    "query_tables": "the records of the building, as tables",
    "do_they_move_together": "{what}{there} beside another reading",
    "what_else_changed": "what else changed{there}",
    "find_spikes": "sudden rises of {what}{there}",
    "is_it_running": "what runs: {what}",
    "what_is_wrong_now": "open faults, alerts and limits",
    "what_is_due": "what is due",
    "what_changed": "what has changed",
    "what_can_be_done": "what can be done from here",
    "what_is_measured": "what is measured{there}",
    "find_facility_or_topic": "what the building says about {what}",
    "search_documents": "the documents",
    "search_everything": "the building's records",
}


def _day(value: Any) -> str:
    """A bound as a person writes it ("14 Dec 2026 09:00"), or "" when it is not a date."""
    try:
        at = datetime.fromisoformat(str(value).strip().replace("Z", ""))
    except ValueError:
        return ""
    clock = "" if (at.hour, at.minute) in ((0, 0), (23, 59)) else f" {at:%H:%M}"
    return f"{at.day} {at:%b %Y}{clock}"


def was_read(tool: str, arguments: Optional[Dict[str, Any]]) -> str:
    """One finished lookup as what it read ("temperature in Room 2.02, 14 Dec to …"), or ""."""
    given = arguments if isinstance(arguments, dict) else {}
    text = _READ.get(tool, "")
    named = ("quantity", "register", "kind", "text", "name", "about", "what")
    what = next((_plain(given[k]) for k in named if given.get(k)), "")
    if given.get("register"):
        what = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", what).lower()
    if not text or ("{what}" in text and not what):
        return ""
    place = _plain(given.get("place"))
    said = text.format(what=what, there=f" in {place}" if place else "")
    first = next((_day(given[k]) for k in ("start", "date_from", "since") if given.get(k)), "")
    last = next((_day(given[k]) for k in ("end", "date_to", "until") if given.get(k)), "")
    if first and first == last:
        return f"{said}, {first}"
    if first and last:
        return f"{said}, {first} to {last}"
    return f"{said}, from {first}" if first else f"{said}, up to {last}" if last else said
