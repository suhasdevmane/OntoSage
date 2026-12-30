# -*- coding: utf-8 -*-
"""The hours a building is normally open, read from the words they are recorded in.

"Which rooms are free this afternoon?", asked on a Sunday, was answered with thirteen rooms of a
building whose own record gives no hours for Sunday. The hours are one sentence a manager wrote,
"Open 06:30-20:00 Monday to Friday, 09:00-13:00 Saturday", and working out from it whether a
building is open at a moment was left to the model.

Only what is surely understood is used. A sentence that is not read whole gives no hours at all,
and the question is answered as it was before.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from shared.utils import get_logger

from .catalogue import Kept, RunQuery, bindings

logger = get_logger(__name__)

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
#: Weekday (Monday is 0) -> the spans it is open, in minutes from midnight. A day the record says
#: is closed, or leaves out, has none.
Week = Dict[int, List[Tuple[int, int]]]

_DAY = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*"
_TIME = r"(?:\d{1,2}(?:[:.]\d\d)?\s*(?:[ap]\.?m\.?)|\d{1,2}[:.]\d\d|midnight|noon|midday)"
_SPAN_RE = re.compile(rf"({_TIME})\s*(?:-|to|until|till)\s*({_TIME})", re.IGNORECASE)
_DAYS_RE = re.compile(
    rf"\b(?:(?P<a>{_DAY})\s*(?:-|to|through)\s*(?P<b>{_DAY})|(?P<one>{_DAY})|(?P<week>week\s?days|"
    r"working\s+days)|(?P<end>week\s?ends?)|(?P<all>daily|every\s+day|(?:7|seven)\s+days(?:\s+a\s+"
    r"week)?|all\s+week))\b",
    re.IGNORECASE,
)
_ALL_DAY_RE = re.compile(r"\b(?:24\s*(?:/\s*7|h(?:ou)?rs?)|round\s+the\s+clock)\b", re.IGNORECASE)
_SHUT_RE = re.compile(r"\b(?:closed|shut|not\s+open)\b", re.IGNORECASE)
#: What a record of opening hours may say besides days and times without changing them.
_PASSED_OVER_RE = re.compile(
    r"\b(?:the|building|is|are|it|we|open(?:s|ing)?|hours?|from|on|and|normally|usually|during|"
    r"term[\s-]?time|only|a|day|public|bank|national|federal|holidays?)\b|[&/()]",
    re.IGNORECASE,
)


def _minutes(said: str) -> Optional[int]:
    """A time of day in minutes from midnight."""
    text = said.lower().replace(".", ":", 1) if re.match(r"\d+\.\d\d", said) else said.lower()
    text = re.sub(r"[.\s]", "", text)
    if text in ("noon", "midday"):
        return 12 * 60
    if text == "midnight":
        return 24 * 60
    got = re.fullmatch(r"(\d{1,2})(?::(\d\d))?([ap]m)?", text)
    if not got:
        return None
    hour, minute, half = int(got.group(1)), int(got.group(2) or 0), got.group(3)
    if half:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if half == "pm" else 0)
    return hour * 60 + minute if hour * 60 + minute <= 24 * 60 and minute < 60 else None


def _days(clause: str) -> List[int]:
    """The weekdays a clause names."""
    out: List[int] = []
    names = [d[:3].lower() for d in DAYS]
    for m in _DAYS_RE.finditer(clause):
        if m.group("a"):
            first, last = (names.index(m.group(g)[:3].lower()) for g in ("a", "b"))
            out += [(first + i) % 7 for i in range((last - first) % 7 + 1)]
        elif m.group("one"):
            out.append(names.index(m.group("one")[:3].lower()))
        else:
            out += [5, 6] if m.group("end") else range(5) if m.group("week") else range(7)
    return sorted(set(out))


def read(text: str) -> Optional[Week]:
    """The week a sentence of opening hours describes, or None when it is not surely understood."""
    said = re.sub(r"[\u2010-\u2015\u2212]", "-", str(text or ""))
    # The full stop of "9.30" and of "p.m." ends no clause.
    clauses = [c for c in re.split(r"[;,\n]|\.(?=\s|$)(?<![ap]\.m\.)", said) if c.strip()]
    week: Week = {}
    held: List[int] = []
    for clause in clauses:
        days = _days(clause)
        spans = [(_minutes(a), _minutes(b)) for a, b in _SPAN_RE.findall(clause)]
        rest = clause
        for known in (_ALL_DAY_RE, _SPAN_RE, _DAYS_RE, _SHUT_RE, _PASSED_OVER_RE):
            rest = known.sub(" ", rest)
        if re.search(r"\w", rest):
            return None
        if _SHUT_RE.search(clause):
            if spans:
                return None
            week.update({d: [] for d in days})
            continue
        if _ALL_DAY_RE.search(clause):
            week.update({d: [(0, 24 * 60)] for d in (days or range(7))})
            continue
        if not spans:
            held += days  # "Monday, Tuesday and Thursday 09:00-17:00"
            continue
        if any(a is None or b is None or a >= b for a, b in spans):
            return None  # hours that go past midnight are not read
        days = sorted({*held, *days}) or (list(range(7)) if len(clauses) == 1 else [])
        if not days:
            return None
        held = []
        for d in days:
            week[d] = [
                *week.get(d, []),
                *((int(a), int(b)) for a, b in spans if a is not None and b),
            ]
    if held or not any(week.values()):
        return None
    return {d: sorted(week.get(d, [])) for d in range(7)}


@dataclass
class Hours:
    """What the active building records of its opening hours."""

    text: str = ""
    week: Optional[Week] = None
    loaded_at: float = field(default_factory=time.monotonic)

    @classmethod
    async def load(cls, run: RunQuery, namespace: str) -> "Hours":
        """The hours stated of the building itself, else those of its topic of that name."""
        rows = bindings(
            await run(
                "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> "
                "PREFIX brick: <https://brickschema.org/schema/Brick#> "
                "PREFIX ontosage: <http://ontosage.org/capabilities#> "
                "SELECT DISTINCT ?s ?of ?hours WHERE { "
                "{ ?s a brick:Building ; ontosage:openingHours ?hours . BIND('building' AS ?of) } "
                "UNION { ?s a ontosage:KnowledgeTopic ; rdfs:label ?label ; "
                "ontosage:answerText ?hours . BIND('topic' AS ?of) "
                "FILTER(REGEX(STR(?label), '^(building )?(opening )?(hours|times)$', 'i')) } "
                "} LIMIT 50"
            )
        )
        ours = [r for r in rows if r.get("s", "").startswith(namespace)]
        for of in ("building", "topic"):
            said = sorted({r["hours"].strip() for r in ours if r.get("of") == of})
            if said:
                # Two records of the building's hours that differ settle nothing.
                return cls(said[0], read(said[0]) if len(said) == 1 else None)
        return cls()


_HOURS = Kept("opening hours", lambda h: True)


def invalidate() -> None:
    """Forget the hours, after the graph was changed."""
    _HOURS.forget()


async def of_the_building(tools: Any) -> Hours:
    """The active building's hours; nothing when it records none or they cannot be read."""
    try:
        space = tools.namespace
        return await _HOURS.get(space, lambda: Hours.load(tools._sparql, space))
    except Exception as exc:
        logger.debug(f"[agent.opening] not read: {type(exc).__name__}: {exc}")
        return Hours()


def _clock(minutes: int) -> str:
    return "midnight" if minutes == 24 * 60 else f"{minutes // 60:02d}:{minutes % 60:02d}"


def open_then(week: Week, start: datetime, end: datetime) -> List[Tuple[datetime, datetime]]:
    """The parts of a period, in the building's own time, in which it is open."""
    out = []
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day < end:
        for a, b in week[day.weekday()]:
            first = max(start, day + timedelta(minutes=a))
            last = min(end, day + timedelta(minutes=b))
            if first < last or (first == last == start == end):
                out.append((first, last))
        day += timedelta(days=1)
    return out


def next_open(week: Week, after: datetime) -> str:
    """The next moment the building opens, in words."""
    day = after.replace(hour=0, minute=0, second=0, microsecond=0)
    for i in range(8):
        on = day + timedelta(days=i)
        for a, _b in week[on.weekday()]:
            at = on + timedelta(minutes=a)
            if at > after:
                return f"{DAYS[at.weekday()]} {at:%Y-%m-%d} at {_clock(a)}"
    return ""


_AT_RE = re.compile(rf"\b(?:at|by|before|after|around|until|till)\s+({_TIME})", re.IGNORECASE)
_ISO_RE = re.compile(r"\b(\d{4}-\d\d-\d\d)\b")
#: More days than this and the week in words says it.
_DAYS_SAID = 3


def days_asked(question: str, now: datetime) -> List[datetime]:
    """The days a question names, from today on; today when it names none."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    asked = question or ""
    found = {datetime.fromisoformat(d) for d in _ISO_RE.findall(asked)}
    if re.search(r"\btomorrow\b", asked, re.IGNORECASE):
        found.add(today + timedelta(days=1))
    for m in _DAYS_RE.finditer(asked):
        if m.group("one"):
            on = [d.lower() for d in DAYS].index(_whole_name(m.group("one")))
            found.add(today + timedelta(days=(on - today.weekday()) % 7))
    if re.search(r"\b(?:today|now|tonight|this\s+\w+)\b", asked, re.IGNORECASE) or not found:
        found.add(today)
    return sorted(d for d in found if d >= today)[:_DAYS_SAID]


def moments_asked(question: str, now: datetime) -> List[Tuple[datetime, datetime]]:
    """The times a question names, as (from, to): a moment, or a whole day; [] when it names none."""
    asked = question or ""
    named = _ISO_RE.search(asked) or re.search(r"\btomorrow\b", asked, re.IGNORECASE)
    if not named and not any(m.group("one") for m in _DAYS_RE.finditer(asked)):
        return []
    clocks = {_minutes(c) for c in _AT_RE.findall(asked)} - {None}
    out = []
    for day in days_asked(asked, now):
        at = day + timedelta(minutes=next(iter(clocks))) if len(clocks) == 1 else None
        out.append((at, at) if at else (day, day + timedelta(days=1)))
    return out


def _whole_name(day: str) -> str:
    return next(d.lower() for d in DAYS if d.lower().startswith(day[:3].lower()))


def at_the_time_asked(
    hours: Hours,
    question: str,
    now: datetime,
    but_not: Callable[[datetime], bool] = lambda d: False,
) -> List[str]:
    """A sentence for each day a question is about, with the moment when it names one.

    "What about Tuesday evening at 9pm?" was told that the building is closed on Sunday.
    ``but_not`` leaves out the days that something else decides, a closure for one.
    """
    if hours.week is None:
        return []
    clocks = {_minutes(c) for c in _AT_RE.findall(question or "")} - {None}
    out = []
    for day in [d for d in days_asked(question, now) if not but_not(d)]:
        of_day = hours.week[day.weekday()]
        spans = " and ".join(span_in_words(s) for s in of_day)
        is_today = day.date() == now.date()
        name = f"{DAYS[day.weekday()]} {day:%Y-%m-%d}{' (today)' if is_today else ''}"
        said = f"{name}: {'open ' + spans if spans else 'not open at all'}"
        at = next(iter(clocks)) if len(clocks) == 1 else None
        moment = day + timedelta(minutes=at) if at is not None else now if is_today else None
        if moment is not None and spans:
            shut = shut_in(hours, moment, moment)
            said += f"; at {moment:%H:%M} it is {'CLOSED' if shut else 'open'}"
        if not spans or (moment is not None and shut_in(hours, moment, moment)):
            again = next_open(hours.week, moment or day)
            said += f"; it next opens on {again}" if again else ""
        out.append(said + ".")
    return out


def shut_in(hours: Hours, start: datetime, end: datetime) -> str:
    """What the recorded hours leave out of a period of a day or less, in words, or "".

    A longer period has a night in it, which nobody needs to be told of.
    """
    if hours.week is None or end < start or end - start > timedelta(days=1, minutes=1):
        return ""
    end = max(end, start + timedelta(minutes=1))
    spans = open_then(hours.week, start, end)
    of_day = hours.week[start.weekday()]
    name = DAYS[start.weekday()]
    whole_day = end - start > timedelta(hours=20)
    if spans and (whole_day or sum((b - a for a, b in spans), timedelta()) >= end - start):
        return ""
    if not of_day:
        said = f"the building's recorded opening hours have none for {name} {start:%Y-%m-%d}"
    elif not spans:
        said = f"this is outside the building's recorded opening hours for {name}, " + " and ".join(
            f"{_clock(a)} to {_clock(b)}" for a, b in of_day
        )
    else:
        said = (
            "by its recorded hours the building is open for a part of this only: "
            + " and ".join(f"{a:%H:%M} to {b:%H:%M}" for a, b in spans)
        )
    again = "" if spans else next_open(hours.week, start)
    return said + (f"; it next opens on {again}" if again else "")


def span_in_words(span: Tuple[int, int]) -> str:
    """ "06:30 to 20:00", or that it is open all day."""
    return "all day" if span == (0, 24 * 60) else f"{_clock(span[0])} to {_clock(span[1])}"


def in_words(week: Week) -> str:
    """The week in a line, days with the same hours together."""
    groups: List[Tuple[List[int], str]] = []
    for d in range(7):
        said = " and ".join(span_in_words(s) for s in week[d]) or "closed"
        if groups and groups[-1][1] == said:
            groups[-1][0].append(d)
        else:
            groups.append(([d], said))
    return "; ".join(
        f"{DAYS[of[0]]}{f' to {DAYS[of[-1]]}' if len(of) > 1 else ''} {said}" for of, said in groups
    )
