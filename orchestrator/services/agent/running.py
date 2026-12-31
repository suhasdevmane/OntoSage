# -*- coding: utf-8 -*-
"""Whether a machine runs now, from what is measured on it.

"Is the boiler active?" was answered "its service plan is active, and no sensor says whether it
runs", with the temperature of its water going in and coming out stored every ten minutes (28
December 2026). Few machines have a status of their own. What they do shows it: a boiler that runs
warms its water, a chiller cools it, a fan moves air, and all of them draw power. Which of these
is measured is read from the building's model, and the answer says which one it rests on.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import alike, by_meaning, one_sentence

_SHOW = 14
#: Older than this, a reading says how it was and not how it is.
_STILL_NOW = timedelta(hours=2)
_LOOK_BACK = timedelta(days=30)
#: Water that changes by less than this has gone through a machine that does nothing to it.
_CHANGES_BY = 1.0
_DRAWS_KW = 0.05

_MACHINE = (
    r"boilers?|chillers?|(?:heat\s+)?pumps?|fans?|ahus?|air[\s-]handl(?:ing|er)s?(?:\s+units?)?|hvac|"
    r"air[\s-]con(?:ditioning|ditioners?)?|a/?c|ventilation|heating|cooling|generators?|ups|"
    r"compressors?|(?:water\s+)?heaters?|radiators?|extractors?|solar\s+panels?|cooling\s+towers?"
)
#: "Is the lift working?" is answered from the logs alone; its status is that and what it draws.
_LIFT = r"(?:passenger\s+|goods\s+|main\s+)?(?:lifts?|elevators?|escalators?)"
_RUNS = (
    r"(?:(?:turned|switched)\s+)?(?:on|off|active|running|working|operating|operational|functioning|"
    r"functional|idle|on-?line|off-?line|in\s+(?:operation|use|standby))"
)
_ASKED_RE = one_sentence.compiled(
    rf"^\W*(?:(?:and|so|hi|hello|please|but)\W+)*(?:is|are)\s+(?:(?:any|all|both|each)\s+(?:of\s+)?)?"
    rf"(?:(?:the|our|your|my|this|that|these)\s+)?(?P<what>(?:(?!(?:there|it|they|you|we)\b)[\w-]+\s+){{0,2}}?"
    rf"(?:{_MACHINE})(?:\s+(?:and|or)\s+(?:the\s+)?(?:{_MACHINE}))?)(?:\s+(?:system|unit|plant|equipment|set)s?)?"
    r"(?:\s+(?:of|on|in|for|at)\s+(?P<where>(?:the\s+)?(?:[\w.]+\s+){0,2}?[\w.]+))?"
    r"\s+(?:(?:currently|still|now|actually|even|all|fully|properly|correctly|right\s+now)\s+)*"
    rf"{_RUNS}\b(?P<rest>[^.?!]*)",
    re.IGNORECASE,
)
#: "What is the current HVAC status?" was told that no status is recorded, with the state of
#: every air handler's fan stored each minute (30 December 2026).
_STATUS_RE = one_sentence.compiled(
    r"^\W*(?:(?:and|so|hi|hello|please|but)\W+)*(?:(?:what|how)(?:['\u2019]?s|\s+is|\s+are)\s+|"
    r"(?:tell|show|give)\s+me\s+)?(?:(?:the|our|your)\s+)?(?:(?:current|present|live|latest|overall|"
    r"operating|operational|running)\s+)*"
    rf"(?:(?P<what>{_MACHINE}|{_LIFT})(?:\s+(?:system|unit|plant|equipment|set)s?)?\s+"
    r"(?:(?:operating|operational|operation|running)\s+)?(?:status|state)"
    rf"|(?:status|state)\s+of\s+(?:(?:the|our|your|all)\s+)*(?P<of>{_MACHINE}|{_LIFT})"
    r"(?:\s+(?:system|unit|plant|equipment|set)s?)?)\b(?P<rest>[^.?!]*)",
    re.IGNORECASE,
)
#: How well, how long, by what rule or when is not whether it runs now.
_ANOTHER_QUESTION_RE = re.compile(
    r"\b(?:efficien\w+|inefficien\w+|schedul\w+|longer|unnecessar\w+|based|adjust\w*|night|nights|"
    r"overnight|weekends?|optimi\w+|when|if|usually|normally|yesterday|last|tomorrow|during|"
    r"hours?|automatic\w*|than|more|less|because|why|protect\w*|sensors?|too|enough|by)\b",
    re.IGNORECASE,
)

#: "Is the ventilation working on floor 3?": where, said after what it does.
_A_FLOOR_RE = re.compile(
    r"\b(?:floor|level)\s+\d{1,2}\b|\b(?:(?:top|ground|first|second|third|fourth|fifth|sixth|seventh|"
    r"eighth|ninth|tenth)|\d{1,2}(?:st|nd|rd|th))\s+(?:floor|level)\b|\bbasement\b|\broof\b",
    re.IGNORECASE,
)

_IS_ON_RE = re.compile(
    r"(?:run|on[_ ]?off|start[_ ]?stop|fan|enable|operating|motor)\w*[_ ](?:status|state|command)|"
    r"(?:fan|run)[_ ]state",
    re.IGNORECASE,
)
_WARMS_RE = re.compile(r"boil|heater|heat.?pump|calorif|hot.?water", re.IGNORECASE)
_COOLS_RE = re.compile(r"chill|cooling.?tower|cooler", re.IGNORECASE)
_PUSHES_RE = re.compile(
    r"(?:supply|discharge)\s+air\s+(?:static\s+)?pressure|static\s+pressure", re.IGNORECASE
)
#: The box in a room's ceiling, of which there are as many as rooms: the unit behind them is meant.
_A_ROOMS_OWN_RE = re.compile(r"\bvav|terminal|fan\s*coil|\bfcu|radiator", re.IGNORECASE)
_MOVES_RE = re.compile(r"\bflow\b|speed|frequency", re.IGNORECASE)


def asked(question: str) -> str:
    """The machine a question asks about, when it asks whether that machine runs now, or ""."""
    state = _STATUS_RE.match(question or "")
    if state and not _ANOTHER_QUESTION_RE.search(state.group("rest") or ""):
        if re.search(r"\d\.\d", question):
            return ""
        there = _A_FLOOR_RE.search(state.group("rest") or "")
        what = state.group("what") or state.group("of")
        return f"{what} {there.group(0)}" if there else what
    found = _ASKED_RE.match(question or "")
    if not found or _ANOTHER_QUESTION_RE.search(found.group("rest") or ""):
        return ""
    where = found.group("where") or ""
    if _ANOTHER_QUESTION_RE.search(where) or re.search(r"\d\.\d", question[found.end("what") :]):
        return ""  # one room's air is read in the room
    if not where:
        there = _A_FLOOR_RE.search(found.group("rest") or "")
        where = there.group(0) if there else ""
    return " ".join(f"{found.group('what')} {where}".split())


def _is_named(words: str, place: Any) -> bool:
    wanted = {w for w in by_meaning.stems(words) if w not in _NO_NAME}
    said = by_meaning.stems(" ".join([place.label, *place.types]).replace("_", " "))
    return bool(wanted) and alike.fitting(wanted, said) == len(wanted)


_NO_NAME = by_meaning.stems(
    "system systems unit units plant equipment set machine machines building floor level air "
    "ground first second third fourth fifth sixth seventh eighth top basement water gas panel panels"
)


def machines(book: Any, words: str) -> List[Any]:
    """The machines of the building's model that a few words name."""
    from . import catalogue as cat

    match = book.resolve(words)
    named = [match.main] if match.status == cat.FOUND and match.main else list(match.candidates)
    named = [p for p in named if p.kind == "equipment"]
    if not named:
        every = [p for p in (*book.places.values(), *book.silent.values()) if p.kind == "equipment"]
        # A damper is a part of its unit, whose own state says more.
        named = [p for p in every if _is_named(words, p) and not re.search("damper", p.said, re.I)]
    if not _A_ROOMS_OWN_RE.search(words):
        of_rooms = [p for p in named if _A_ROOMS_OWN_RE.search(" ".join([p.said, *p.types]))]
        named = [p for p in named if p not in of_rooms] or named
    floor = cat.floor_number(words)
    if floor is not None:
        named = [p for p in named if p.floor == floor] or named
    return list({p.iri: p for p in named}.values())


def _points(book: Any, place: Any) -> List[Any]:
    from . import catalogue as cat

    have = [p for p, _ in book.points_of(cat.Match(cat.FOUND, place.said, [place]))]
    have += book.attached.get(place.iri, [])
    named = place.label or place.said
    if named:
        # The second of two boilers has its points on the roof they both stand on.
        have += [p for p in book.points.values() if p.label.startswith(named)]
    return list({p.iri: p for p in have if p.uuid}.values())


def verdict(
    machine: str, read: Sequence[Tuple[str, float]], hour: Optional[int] = None
) -> Tuple[str, str]:
    """("running", "not running" or "", what shows it), from (what is measured, value) pairs."""
    states = [v for what, v in read if _IS_ON_RE.search(what) and v in (0.0, 1.0)]
    if states:
        return ("running" if states[0] else "not running"), "its own on/off status"
    into = next((v for what, v in read if re.search("entering|return water", what, re.I)), None)
    out = next((v for what, v in read if re.search("leaving|supply water", what, re.I)), None)
    if into is not None and out is not None:
        by = round(out - into, 1)
        said = f"water goes in at {into:g} °C and comes out at {out:g} °C"
        warms, cools = _WARMS_RE.search(machine), _COOLS_RE.search(machine)
        if abs(by) < _CHANGES_BY:
            return "not running", f"{said}, which is no change to speak of"
        if (warms and by > 0) or (cools and by < 0) or not (warms or cools):
            return "running", f"{said}, {abs(by):g} °C {'warmer' if by > 0 else 'colder'}"
        return "", f"{said}, which is not what such a machine does to it"
    power = next((v for what, v in read if re.search("power", what, re.I)), None)
    if power is not None:
        return ("running" if power > _DRAWS_KW else "not running"), f"it draws {power:g} kW"
    moves = next(((w, v) for w, v in read if _MOVES_RE.search(w)), None)
    if moves:
        return ("running" if moves[1] > 0 else "not running"), f"{moves[0]} reads {moves[1]:g}"
    pushes = next(((w, v) for w, v in read if _PUSHES_RE.search(w)), None)
    if pushes:
        # A fan at rest holds no pressure: 370 Pa stand behind one that turns.
        least = 0.1 if re.search(r"in\W*h2o|in\W*w\W*g|psi|kpa", pushes[0], re.I) else 20.0
        now = "running" if pushes[1] > least else "not running"
        return now, f"the air pressure behind its fan reads {pushes[1]:g}"
    return "", ""


def _what(book: Any, point: Any) -> str:
    kinds = " ".join(sorted(book.quantities_of(point))).replace("_", " ")
    unit = str(getattr(point, "unit", "") or "")
    return f"{kinds} {point.label} {' '.join(point.classes)} {unit}".replace("_", " ")


async def look(tools: Any, what: str) -> Dict[str, Any]:
    """Whether the machines that ``what`` names run now, one by one, and how it is known."""
    from orchestrator.services.agent import toolbox as tb

    book = await tools._map()
    found = machines(book, str(what or ""))
    if not found:
        return {
            "status": tb.NOTHING_MATCHED,
            "asked_about": what,
            "note": f"the building model names no machine called '{what}'",
        }
    now: datetime = tools._now()
    of_each = {p.iri: _points(book, p) for p in found[:_SHOW]}
    points = list({x.uuid: x for its in of_each.values() for x in its}.values())
    newest, _failed = (
        await tools._reader.newest(points, now - _LOOK_BACK, now) if points else ({}, {})
    )
    rows, counts = [], {"running": 0, "not running": 0, "not known": 0}
    for place in found[:_SHOW]:
        have = [(x, newest[x.uuid]) for x in of_each[place.iri] if x.uuid in newest]
        fresh = [(x, n) for x, n in have if n.possible and now - n.at <= _STILL_NOW]
        name = place.label or place.said
        kind = f"{name} {' '.join(place.types)}"
        said, shown_by = verdict(kind, [(_what(book, x), float(n.value)) for x, n in fresh])
        row: Dict[str, Any] = {"machine": name, "now": said or "not known"}
        if shown_by:
            row["shown_by"] = shown_by
        if fresh and said:
            row["read_at"] = tools._to_local(max(n.at for _x, n in fresh))[:16]
        elif have:
            row["last_reading"] = tools._to_local(max(n.at for _x, n in have))[:16]
        elif not said:
            row["why"] = "nothing measured on it is stored"
        counts[said or "not known"] += 1
        rows.append(row)
    known = counts["running"] + counts["not running"]
    return {
        "status": tb.OK if known else tb.NO_ROWS,
        "at": tools._to_local(now)[:16],
        "asked_about": what,
        "in_all": {k: n for k, n in counts.items() if n},
        "machines": rows,
        **({"more_of_them": len(found) - _SHOW} if len(found) > _SHOW else {}),
        "read_this": "'now' is worked out from what is measured on the machine, as 'shown_by' says: "
        "give both. It says that it runs and not that it runs well. A service plan or an asset "
        "record marked 'active' says nothing of whether it is on",
    }


def lookups(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What is read first for "is the boiler on?", or nothing."""
    what = asked(question)
    if not what:
        return []
    known: List[Tuple[str, Dict[str, Any]]] = [("is_it_running", {"what": what})]
    if re.search(r"\b(?:work|function|operational|status|state)\w*", question or "", re.IGNORECASE):
        # Whether it works is also what the logs say of it.
        known.append(("what_is_wrong_now", {"about": what}))
    return known
