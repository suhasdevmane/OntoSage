# -*- coding: utf-8 -*-
"""An alert of one's own: set, listed, changed and stopped in the chat, checked, and told.

"Alert me when the CO2 in Room 12 goes above 1000 ppm" was saved with whatever the first word of
the lay-term map meant ("system capability", BUG-958), watched one arbitrary sensor of its class
anywhere in the building (BUG-645), was checked only in a building that has a rules file of its
own (BUG-705), went on firing after it was deleted, and ended "I'll notify you" where nobody was
ever told.

What it does now:

* The words are read by one model call that can only name what the person said: a quantity, a
  place, a limit. A limit nobody gave is never made up. It is asked for, or it is the recommended
  one, with its source, when that is what was asked for ("too high", "over the limit").
* Place and quantity mean what they mean to every lookup (``toolbox``), and the sensors are fixed
  when the alert is set. A place without such a sensor gets no alert, and is told what it has.
* ``check`` reads the newest reading of every watched sensor in one go. It runs in any building.
* The person is told at the next answer they get here (``told``), and on the building's message
  channel when there is one. The confirmation says which.

Nothing here is written for one building.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from shared.utils import get_logger

from . import catalogue as cat
from . import judgement, metered, upstairs

logger = get_logger(__name__)

#: On the turn's bus: the orders already read from this message.
ORDERS_KEY = "alert_orders"

_KEPT_S = 60 * 60 * 24 * 90
_NOTICES_KEPT_S = 60 * 60 * 24 * 14
_MOST_ALERTS = 20
_SHOW_PLACES = 5
#: A value that goes to and fro over its limit is told of once in this time.
_NOT_AGAIN_WITHIN = timedelta(hours=1)
#: A newest reading older than this is not what is measured now.
_OLD = timedelta(hours=2)
_READ_LIMIT_S = 40.0
#: How long after an answer about an alert a short reply may still go on with it.
_TALK_KEPT_S = 60 * 60 * 6

Ask = Callable[..., Awaitable[Dict[str, Any]]]


def enabled() -> bool:
    """Whether personal alerts are handled here (they go with the tool loop)."""
    from . import first_attempt

    return first_attempt.enabled()


# --------------------------------------------------------------------------- reading the words

_SETS_ONE_RE = re.compile(
    r"\b(?:alert|notify|warn|ping|message)\s+(?:me|us)\b.{0,80}?\b(?:when(?:ever)?|if|once|as\s+soon\s+"
    r"as|above|below|over|under|exceeds?)\b"
    r"|\b(?:set|create|add|make|put)\s+(?:up\s+|on\s+)?(?:me\s+)?(?:an?|another|one\s+more)\s+"
    r"(?:\w+\s+){0,3}(?:alert|notification|warning)\b"
    r"|\b(?:let\s+(?:me|us)\s+know|(?:text|email|e-mail|phone|buzz)\s+(?:me|us)|give\s+(?:me|us)\s+a\s+"
    r"(?:shout|nudge|heads[- ]?up))\s+(?:when(?:ever)?|if|once|as\s+soon\s+as)\b.{0,80}?\b(?:goes|"
    r"gets|rises|falls|drops|climbs|exceeds?|reaches|hits|passes|(?:is|are)\s+(?:above|below|over|"
    r"under))\b"
    # "Tell me if it is above 25" asks how it is now; "tell me when it goes above 25" is an order.
    r"|\b(?:tell\s+(?:me|us)|(?:want|like)\s+to\s+(?:know|be\s+told))\s+(?:when(?:ever)?|once|as\s+soon"
    r"\s+as|if)\b.{0,80}?\b(?:goes|gets|rises|falls|drops|climbs|exceeds|reaches|hits|passes)\b"
    r"(?=.{0,30}\d)",
    re.IGNORECASE | re.DOTALL,
)
_ABOUT_MINE_RE = re.compile(
    r"\b(?:delete|remove|cancel|stop|clear|switch\s+off|turn\s+off|change|edit|update)\s+"
    r"(?:(?:that|this|the|my|all|both|every|of|those|these|last|first|second)\s+){1,3}(?:\w+\s+){0,3}"
    r"(?:alerts?|notifications?)\b"
    r"|\b(?:my|own|personal)\s+(?:\w+\s+)?(?:alerts?|notifications?)\b"
    r"|\b(?:what|which|how\s+many|any)\s+(?:\w+\s+)?(?:alerts?|notifications?)\s+(?:do|have|did)\s+I\b"
    r"|\b(?:do|have|did)\s+I\s+(?:\w+\s+){1,3}(?:alerts?|notifications?)\b"
    r"|\balerts?\s+(?:that\s+)?I(?:['’]ve|\s+have)?\s+set\b",
    re.IGNORECASE,
)


#: Said after an alert was set or shown, with nothing else that "it" could be.
_STOP_IT_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|no|and|now|please|can\s+you|could\s+you)\W+)*(?:delete|remove|cancel|stop|drop|"
    r"clear|get\s+rid\s+of|turn\s+off|switch\s+off)\s+(?:it|that|this|that\s+one|this\s+one|(?:the|that|my)\s+"
    r"alert)(?:\s+(?:please|now|again|for\s+me|off|thanks?|thank\s+you))*\W*$",
    re.IGNORECASE,
)


def ordered(text: str) -> bool:
    """Whether the words set an alert of one's own, or ask for those already set."""
    said = str(text or "")
    return bool(_SETS_ONE_RE.search(said) or _ABOUT_MINE_RE.search(said))


def _tool(name: str, what: str, properties: Dict[str, Any], required: Sequence[str] = ()) -> Dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": what,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(required),
            },
        },
    }


# The fields are flat on purpose: a served model is shown the names inside a list of objects by some
# servers and not by others, and one that is not shown them makes its own up.
TOOLS: List[Dict[str, Any]] = [
    _tool(
        "set_alert",
        "Set an alert, or change one. Call it once for each quantity they want to be told of.",
        {
            "quantity": {
                "type": "string",
                "description": "What is measured, such as CO2 or temperature. Stuffy air is CO2, "
                "too hot or cold is temperature, too dark is light level, too loud is noise. "
                "Empty when nothing of the kind was said.",
            },
            "places": {
                "type": "array",
                "items": {"type": "string"},
                "description": "The rooms, floors, kinds of room or equipment, as they were named "
                "in the conversation. Empty when none was named, or for anywhere in the building.",
            },
            "above": {
                "type": "number",
                "description": "Tell them when it goes above this value. Only a number they gave.",
            },
            "below": {
                "type": "number",
                "description": "Tell them when it goes below this value. Only a number they gave.",
            },
            "no_number": {
                "type": "string",
                "enum": ["too_high", "too_low", "not_said"],
                "description": "When they gave no number. too_high: they said too high, too hot, "
                "too humid, stuffy, unhealthy, unsafe, bad, poor or over the limit. too_low: too "
                "cold, too dry, too dark. not_said: neither.",
            },
            "unit": {"type": "string", "description": "The unit of the number, if they said one."},
            "for_minutes": {
                "type": "integer",
                "description": "How long it must last, if they said so.",
            },
            "instead_of": {
                "type": "string",
                "description": "The id of the alert of theirs that this one changes. Empty for a "
                "new one.",
            },
        },
        ["quantity"],
    ),
    _tool("show_alerts", "They ask which alerts they have, or whether one was met.", {}),
    _tool(
        "stop_alerts",
        "Delete alerts of theirs.",
        {
            "ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "The ids of the ones they mean, from the list of their alerts. "
                "Empty when none in the list is what they described.",
            },
            "all": {"type": "boolean", "description": "True when they want all of them gone."},
        },
    ),
    _tool(
        "not_a_measured_value",
        "They want to be told of something no sensor measures as a value, or at a set time: a "
        "reminder, a booking, a person, a delivery.",
        {"what": {"type": "string", "description": "What they want to be told of, in few words."}},
    ),
    _tool(
        "something_else",
        "The message is not about setting, listing, changing or stopping an alert of theirs: a "
        "question about a reading or a record, or about the building's own alarms.",
        {},
    ),
]

_SYSTEM = (
    "You read what somebody tells a building's assistant about their own alerts, and make exactly "
    "one call. An alert tells that person when a measured value goes above or below a limit.\n"
    "Use only what was said in the conversation. Never supply a number, a place or a quantity "
    "that nobody said, and never answer in words: a value that is missing is asked for by the "
    "assistant when you call set_alert without it. A short reply goes on with what was talked "
    "about: after a question for the value, '900' is that value for the same quantity and place; "
    "'and for Room B too' is the same alert for another place, and a new one; 'make it 900' "
    "changes the alert just set."
)


def _in_words(docs: Sequence[Dict[str, Any]]) -> str:
    if not docs:
        return "They have no alert."
    return "Their alerts, oldest first: " + "; ".join(
        f"[{d.get('id')}] {_name_of(d)}" for d in docs
    )


async def read(
    message: str,
    history: Sequence[Dict[str, str]],
    docs: Sequence[Dict[str, Any]],
    known: str = "",
    ask: Optional[Ask] = None,
) -> List[Tuple[str, Dict[str, Any]]]:
    """What the message orders, as (what to do, with what). Raises when no model answered."""
    if ask is None:
        from orchestrator.llm_manager import llm_manager

        ask = llm_manager.generate_with_tools
    told = "\n\n".join(x for x in (_in_words(docs), known) if x)
    messages: List[Dict[str, Any]] = [{"role": "system", "content": f"{_SYSTEM}\n\n{told}"}]
    messages += [{"role": t["role"], "content": str(t["content"])[:900]} for t in history[-6:]]
    messages.append({"role": "user", "content": message})
    orders: List[Tuple[str, Dict[str, Any]]] = []
    for again in (False, True):
        if again:  # in words, or with fields of its own making
            messages.append({"role": "user", "content": _CALL_IT})
        reply = await asyncio.wait_for(ask(messages, TOOLS, must_call=True), _READ_LIMIT_S)
        orders = _orders_in(reply)
        if orders:
            break
    # "When CO2 is over 1000 or it is under 18 degrees" is two alerts, and a model that makes one
    # call at a time sets the first.
    while orders and orders[-1][0] == "set" and _AND_RE.search(message) and len(orders) < _AT_ONCE:
        calls = reply.get("tool_calls") or []
        messages.append({"role": "assistant", "content": "", "tool_calls": calls})
        messages += [
            {"role": "tool", "tool_call_id": str(c.get("id") or ""), "content": _NOTED}
            for c in calls
        ]
        reply = await asyncio.wait_for(ask(messages, [*TOOLS, _NO_MORE], must_call=True), 40.0)
        more = [o for o in _orders_in(reply) if o[0] == "set" and o not in orders]
        if not more:
            break
        orders += more
    return orders


_AT_ONCE = 6
_AND_RE = re.compile(r"\b(?:and|or|also|plus|both|as\s+well)\b|[&;]", re.IGNORECASE)
_NOTED = (
    "Noted. If the last message orders an alert for another quantity as well, call set_alert for "
    "that one; if not, call no_more."
)
_NO_MORE = _tool("no_more", "Everything the message orders has been noted.", {})


_CALL_IT = (
    "That was not one of the calls. Read the message above again and make the one call that fits, "
    "with the fields it lists and no others."
)
_FIELDS = {t["function"]["name"]: set(t["function"]["parameters"]["properties"]) for t in TOOLS}


def _orders_in(reply: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """The orders a reply makes, in order; a call with fields nobody asked for is none."""
    orders: List[Tuple[str, Dict[str, Any]]] = []
    for call in reply.get("tool_calls") or []:
        fn = call.get("function") or {}
        try:
            given = json.loads(fn.get("arguments") or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(given, dict):
            continue
        name = str(fn.get("name") or "")
        if name not in _FIELDS or (given and not _FIELDS[name] & set(given)):
            continue
        orders += _one_for_each(given) if name == "set_alert" else [(name, given)]
    return orders


def _one_for_each(given: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """One order for each place and each limit of a call."""
    places = given.get("places")
    places = [places] if isinstance(places, str) else places if isinstance(places, list) else []
    places = list(dict.fromkeys(" ".join(str(p).split()) for p in places if str(p).strip()))
    same = {k: given.get(k) for k in ("quantity", "unit", "for_minutes", "instead_of")}
    limits: List[Dict[str, Any]] = [
        {"direction": way, "limit": "a_number", "value": given[way]}
        for way in ("above", "below")
        if isinstance(given.get(way), (int, float)) and not isinstance(given.get(way), bool)
    ]
    if not limits:
        said = str(given.get("no_number") or "")
        limits = [
            {
                "direction": "below" if said == "too_low" else "above",
                "limit": "recommended" if said in ("too_high", "too_low") else "not_said",
            }
        ]
    return [("set", {**same, "place": p, **limit}) for p in places or [""] for limit in limits]


# --------------------------------------------------------------------------- the limit

_MANY_RE = re.compile(r"\b(?:hundreds?|thousands?|half|quarter|dozen)\b|\d\s*k\b", re.IGNORECASE)


def _was_said(value: float, texts: Sequence[str]) -> bool:
    """Whether a number is in what was said, in figures or in words."""
    from .in_full import _numbers_told

    for text in texts:
        plain = re.sub(r"(?<=\d),(?=\d{3}\b)", "", str(text or ""))
        if any(float(n) == value for n in _numbers_told(plain) if n.count(".") < 2):
            return True
        if _MANY_RE.search(plain):
            return True
    return False


def _figure(value: float, unit: str = "") -> str:
    shown = f"{value:,.2f}".rstrip("0").rstrip(".") if abs(value) < 100 else f"{value:,.0f}"
    if not unit:
        return shown
    return f"{shown}{unit}" if unit.startswith(("°", "%")) else f"{shown} {unit}"


def _recommended(names: Sequence[str], unit: str) -> Optional[Dict[str, Any]]:
    held = (judgement.recommended(str(name), unit, {}) for name in names)
    return next((h for h in held if h), None)


def _range_in_words(limits: Dict[str, Any]) -> str:
    unit = str(limits.get("unit") or "")
    if limits.get("to") is None:  # noise: how loud is too loud depends on what a room is for
        use = "up_to_for_"
        span = ", ".join(
            f"up to {_figure(float(v), unit)} for {k[len(use):].replace('_', ' ')}"
            for k, v in limits.items()
            if k.startswith(use)
        )
    elif limits.get("from") is not None:
        span = f"{_figure(limits['from'], unit)} to {_figure(limits['to'], unit)}"
    else:
        span = f"up to {_figure(limits['to'], unit)}"
    source = str(limits.get("source") or "")
    return span + (f" ({source})" if source else "")


# --------------------------------------------------------------------------- the sensors

_ANY_RE = re.compile(r"\b(?:any|all|every|each|one\s+of)\b", re.IGNORECASE)


async def _sensors(tools: Any, place: str, quantity: str, message: str) -> Any:
    """(what the place is called, [(where, its points, the first answers first)]), or a refusal."""
    specs = await tools._specs(quantity)
    book = await tools._map()
    if not book.measuring(specs):
        return {"status": NOT_HERE}
    together = await upstairs.as_floors(tools, place)
    if together:
        each = [await _sensors(tools, one, quantity, message) for one in together[1]]
        with_one = [got for got in each if not isinstance(got, dict)]
        if not with_one:
            return each[0]
        return together[0], [group for got in with_one for group in got[1]], with_one[0][2]
    book, match, stop = await tools._place(place or "the building")
    several = list(match.candidates) if stop and match.status == cat.SEVERAL else []
    if several and (_ANY_RE.search(f"{place} {message}") or re.search(r"s\s*$", place)):
        stop, said, rooms = None, place, several
    elif stop:
        return stop
    else:
        said, rooms = match.said, tools._rooms_of(book, match)

    def _at(some: cat.Match) -> List[cat.Point]:
        return [c.point for c in book.choose(some, specs)][:3]

    # Any room of a floor or of the building may go over its limit, and is what is watched.
    found = [(r.said, _at(cat.Match(cat.FOUND, r.said, [r]))) for r in rooms]
    found = [(where, points) for where, points in found if points]
    if not found and not several:
        here = _at(match) or [c.point for c in book.choose_attached(match, specs)][:3]
        found = [(match.said, here)] if here else []
    if not found and match.main is not None and match.main.kind == "building":
        floors = [cat.Match(cat.FOUND, f.said, [f]) for f in book.floors()]
        found = [(f.said, _at(f)) for f in floors]
        found = [(where, points) for where, points in found if points]
        # "When the boiler flow is above 80": the building has none of its own, its boilers have.
        machines = [] if found else book.measuring(specs, "equipment")
        found = found or [(m.said, _at(cat.Match(cat.FOUND, m.said, [m]))) for m in machines]
        found = [(where, points) for where, points in found if points]
    if not found:
        return await tools._absent(book, match, quantity)
    return said, found, specs


#: No sensor of the building measures it.
NOT_HERE = "not_measured_here"


def _not_there(stop: Dict[str, Any], place: str, quantity: str) -> str:
    """Why no alert was set, said to the person."""
    from . import toolbox as tb

    status = stop.get("status")
    if status == NOT_HERE:
        return f"I have set nothing: no sensor here measures {quantity}. {_NOT_MEASURED}"
    if status == tb.AMBIGUOUS:
        names = [str(c.get("name")) for c in stop.get("candidates") or []]
        return (
            f"I have set nothing yet: '{place}' fits several places. Which one do you mean? "
            + "; ".join(names[:8])
            + (", or any of them" if len(names) > 1 else "")
            + "."
        )
    if status == tb.NOT_FOUND:
        near = stop.get("rooms_with_the_nearest_numbers") or []
        return (
            f"I have set nothing: I find no room or area called '{place}' with a reading to watch."
            + (f" The nearest numbers are {', '.join(map(str, near[:4]))}." if near else "")
            + " Which place should I watch?"
        )
    if status == tb.NOTHING_MATCHED:
        there = [str(q).replace("_", " ") for q in stop.get("measured_there") or []]
        also = [str(q) for q in stop.get("measured_at") or []]
        return (
            f"I have set nothing: {stop.get('place') or place} has no sensor for {quantity}."
            + (f" What is measured there: {', '.join(there)}." if there else "")
            + (f" It is measured at {', '.join(also[:6])}." if also and not there else "")
        )
    return "I have set nothing: " + str(stop.get("note") or stop.get("error") or "it was not read")


# --------------------------------------------------------------------------- setting one


def _name_of(doc: Dict[str, Any]) -> str:
    """What an alert is called; one set before this module keeps the name it was given."""
    trigger = doc.get("trigger") or {}
    return str(doc.get("name") or "") or (
        f"{trigger.get('concept') or 'sensor'} {trigger.get('op', '>')} {trigger.get('threshold')}"
    )


def _title(watch: Dict[str, Any], above: bool, limit: float, minutes: int) -> str:
    return (
        f"{watch['quantity']} {'above' if above else 'below'} {_figure(limit, watch['unit'])}"
        + (f" for {minutes} minutes" if minutes else "")
        + f" in {watch['place']}"
    )


def _beyond(value: float, limit: float, above: bool) -> bool:
    return value > limit if above else value < limit


def _when(at: datetime, tz: str, now: Optional[datetime] = None) -> str:
    """A store's moment (naive UTC) as the building's clock shows it, the day said if not today."""
    zone = ZoneInfo(tz or "UTC")
    here = at.replace(tzinfo=timezone.utc).astimezone(zone)
    today = (now or _utc()).replace(tzinfo=timezone.utc).astimezone(zone).date()
    if here.date() == today:
        return f"at {here:%H:%M}"
    if here.date() == today - timedelta(days=1):
        return f"yesterday at {here:%H:%M}"
    return f"on {here.day} {here:%B} at {here:%H:%M}"


def _utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _how_told(building_id: str) -> str:
    from .abilities import _reaches_somebody

    try:
        channel = _reaches_somebody(building_id)
    except Exception as exc:  # not read: promise only what is sure
        logger.warning(f"[agent.watch] channels not read: {type(exc).__name__}: {exc}")
        channel = False
    return (
        "I check it every minute and tell you here, with the next answer I give you"
        + (", and it goes out on the building's message channel." if channel else ".")
        + ("" if channel else " No message is sent outside this chat.")
    )


async def _set(
    tools: Any,
    store: Any,
    user_id: str,
    message: str,
    said_before: Sequence[str],
    order: Dict[str, Any],
    docs: Sequence[Dict[str, Any]],
) -> Tuple[str, bool]:
    """(what to tell the person, whether something is still to be said by them)."""
    from . import toolbox as tb

    quantity = " ".join(str(order.get("quantity") or "").split())[:60]
    if quantity[:1].isupper() and quantity[1:2].islower():
        quantity = quantity[0].lower() + quantity[1:]
    place = " ".join(str(order.get("place") or "").split())[:80]
    above = str(order.get("direction") or "above") != "below"
    if not quantity:
        names = sorted(q.name.replace("_", " ") for q in (await tools._map()).quantities)
        return (
            "I haven't created an alert yet. What should I watch, and at what value? "
            + (f"Measured here: {', '.join(names[:14])}." if names else ""),
            True,
        )
    found = await _sensors(tools, place, quantity, message)
    if isinstance(found, dict):
        over = (tb.NOTHING_MATCHED, NOT_HERE)
        return _not_there(found, place, quantity), found.get("status") not in over
    said, groups, specs = found
    points = [p for _, ps in groups for p in ps]
    refused = await tools._refused_by_policy(points, 0.0)
    if refused:
        return _not_there(refused, place, quantity), False

    units = Counter(tools._unit(ps[0], specs) for _, ps in groups)
    unit = next((u for u, _ in units.most_common() if u), "")
    if metered.kind_of(unit) in metered.AMOUNTS:
        return (
            f"I have set nothing: {quantity} is recorded in {said} as an amount for each interval "
            f"({unit}), and an alert compares one reading with a limit. Ask me for the total of a "
            "day or a week instead.",
            False,
        )
    now = tools._now()
    newest, _failed = await tools._reader.newest(
        points, now - timedelta(hours=tb.LATEST_WITHIN_HOURS), now
    )
    held: List[Dict[str, Any]] = []  # one sensor of each place, with its limit in its own unit
    for where, ps in groups:
        point = next((p for p in ps if p.uuid in newest and newest[p.uuid].possible), ps[0])
        there = tb._to_unit(tools._unit(point, specs), unit)
        if there is not None:
            held.append({"uuid": point.uuid, "where": where, "to": there, "point": point})
    readings = [
        (h["to"](newest[h["uuid"]].value), newest[h["uuid"]].at, h["where"], h["uuid"])
        for h in held
        if h["uuid"] in newest and newest[h["uuid"]].possible
    ]
    # The words may find a "tvoc_level", and the limit is held under the building's own "tvoc".
    book = await tools._map()
    own = sorted({n for p in points[:20] for n in book.quantities_of(p)})
    limits = _recommended([*(str(getattr(s, "name", "")) for s in specs), *own], unit)
    limit, whose = _the_limit(order, unit, limits, above, [message, *said_before])
    if limit is None:
        return _asks_for_the_value(quantity, said, unit, whose, limits, readings, tools.tz), True

    minutes = order.get("for_minutes")
    minutes = min(max(int(minutes), 0), 24 * 60) if isinstance(minutes, (int, float)) else 0
    watch = {
        "quantity": quantity[0].upper() + quantity[1:],
        "place": said if len(held) == 1 else _any_of(said, len(held)),
        "unit": unit,
        "points": [
            {
                "uuid": h["uuid"],
                "where": h["where"],
                "limit": limit if h["to"] is tb._AS_IT_IS else h["to"].back(limit),
                "unit": tools._unit(h["point"], specs) or unit,
            }
            for h in held
        ],
    }
    name = _title(watch, above, limit, minutes)
    if any(_name_of(d) == name for d in docs):
        return f"You already have that alert: {name}. {_how_told(tools.building_id)}", False
    changes = str(order.get("instead_of") or "").strip("[] ")
    changed = next((d for d in docs if d.get("id") == changes), None)
    if changed is None and len(docs) >= _MOST_ALERTS:
        return f"You have {len(docs)} alerts, which is the most I keep. Stop one first.", False
    trigger = {"op": ">" if above else "<", "threshold": limit, "duration_min": minutes}
    action = {"type": "notify", "message": name, "severity": "warning"}
    rule_id = await store.create_alert(
        user_id, tools.building_id, trigger, action, name=name, watch=watch
    )
    if changed is not None:
        await store.delete_alert(user_id, tools.building_id, changes)
        await _forget_state(tools.building_id, changes)
    over = [r for r in readings if _beyond(r[0], limit, above)]
    # What is over its limit already is told now, and not again a minute later.
    await _keep_state(
        tools.building_id,
        rule_id,
        {r[3]: {"since": r[1].isoformat(), "told_at": now.isoformat(), "over": True} for r in over},
    )
    lines = [
        ("Changed" if changed is not None else "Done")
        + f". I am watching {quantity} in {watch['place']}, and will tell you when it goes "
        f"{'above' if above else 'below'} **{_figure(limit, unit)}**"
        + (f" for {minutes} minutes" if minutes else "")
        + f"{whose}. {_how_told(tools.building_id)}",
        _as_it_is_now(readings, over, unit, above, len(held), tools.tz, now),
        _HOW_TO_GO_ON,
    ]
    return "\n\n".join(x for x in lines if x), False


_HOW_TO_GO_ON = "Say *show my alerts* to see them, or *stop that alert*."


def _any_of(said: str, n: int) -> str:
    return f"any of the {n} places with a sensor for it ({said})"


#: Quantities whose reading is a number of people.
_COUNTED_RE = re.compile(
    r"\b(?:occup\w*|people|persons?|crowd\w*|head\s?count|busy|full)\b|_count\b", re.I
)


def _the_limit(
    order: Dict[str, Any],
    unit: str,
    limits: Optional[Dict[str, Any]],
    above: bool,
    texts: Sequence[str],
) -> Tuple[Optional[float], str]:
    """(the limit in the sensors' unit, whose it is); (None, why) when it is still to be said."""
    from orchestrator.services import units

    value = order.get("value")
    given = order.get("limit") != "recommended" and isinstance(value, (int, float))
    if given and not isinstance(value, bool) and _was_said(float(value), texts):
        frm = _spelt(str(order.get("unit") or ""), unit)
        share = frm == "%" or bool(
            re.search(rf"\b{float(value):g}\s*(?:%|per\s?cent)", texts[0], re.I)
        )
        if share and unit != "%" and _COUNTED_RE.search(str(order.get("quantity") or "")):
            # "Less than 20 % occupied" would be watched as fewer than 20 people.
            return None, "People are counted there, and I cannot turn a percentage into a number. "
        if not frm or not unit or frm == unit:
            return float(value), ""
        got = units.convert(float(value), frm, unit)
        if got.ok:
            return round(float(got.value), 2), f" ({_figure(float(value), frm)})"
        theirs, ours = units.quantity_kind(frm), units.quantity_kind(unit)
        if theirs is None or theirs == ours:
            return float(value), ""  # a unit spelt in a way nobody knows is the sensors' own
        return None, f"It is measured in {unit}, and I cannot turn {order.get('unit')} into that. "
    if order.get("limit") == "recommended" and limits:
        end = limits.get("to") if above else limits.get("from")
        if end is not None:
            source = f", {limits['source']}" if limits.get("source") else ""
            return float(end), f", the recommended {'maximum' if above else 'minimum'}{source}"
    return None, ""


def _spelt(said: str, unit: str) -> str:
    """The unit a person wrote, as the sensors' units are written."""
    word = said.strip().lower().rstrip(".")
    if not word or word == unit.lower():
        return unit if word else ""
    if word in ("c", "°c", "degc", "celsius", "degrees c", "degrees celsius"):
        return "°C"
    if word in ("f", "°f", "degf", "fahrenheit", "degrees f", "degrees fahrenheit"):
        return "°F"
    if word in ("%", "percent", "per cent", "%rh", "rh"):
        return "%"
    if word in ("degrees", "degree", "°", "deg", "people", "persons", "person"):
        return ""  # the sensors' own
    return said.strip()


def _asks_for_the_value(
    quantity: str,
    said: str,
    unit: str,
    why: str,
    limits: Optional[Dict[str, Any]],
    readings: Sequence[Tuple[float, datetime, str, str]],
    tz: str,
) -> str:
    now = ""
    if len(readings) == 1:
        now = f" It is {_figure(readings[0][0], unit)} there {_when(readings[0][1], tz)}."
    elif readings:
        now = (
            f" It is between {_figure(min(r[0] for r in readings), unit)} and "
            f"{_figure(max(r[0] for r in readings), unit)} there now."
        )
    return (
        f"I haven't created an alert yet. {why}At what value of {quantity} in {said} should I tell "
        f"you{f', in {unit}' if unit else ''}?{now}"
        + (f" The recommended range is {_range_in_words(limits)}." if limits else "")
    )


def _as_it_is_now(
    readings: Sequence[Tuple[float, datetime, str, str]],
    over: Sequence[Tuple[float, datetime, str, str]],
    unit: str,
    above: bool,
    watched: int,
    tz: str,
    now: datetime,
) -> str:
    """What is measured as the alert is set, so that it is seen to watch the right thing."""
    if not readings:
        return (
            f"There is no reading there in the last day, so it will stay quiet until readings "
            f"arrive{'' if watched == 1 else ' from those sensors'}."
        )
    latest = max(r[1] for r in readings)
    old = (
        " That is the newest reading there is: nothing newer has arrived since."
        if now - latest > _OLD
        else ""
    )
    way = "above" if above else "below"
    if watched == 1:
        value, at, _where, _ = readings[0]
        already = f", so it is already {way}: I will tell you the next time it goes {way}"
        return (
            f"It reads {_figure(value, unit)} {_when(at, tz, now)}{already if over else ''}.{old}"
        )
    ends = sorted(readings, key=lambda r: -r[0] if above else r[0])
    text = (
        f"The {'highest' if above else 'lowest'} now is {ends[0][2]} with "
        f"{_figure(ends[0][0], unit)}."
    )
    if over:
        names = [r[2] for r in sorted(over, key=lambda r: -r[0] if above else r[0])]
        text = (
            f"{len(names)} {'is' if len(names) == 1 else 'are'} {way} it already: "
            f"{', '.join(names[:_SHOW_PLACES])}"
            + (f" and {len(names) - _SHOW_PLACES} more" if len(names) > _SHOW_PLACES else "")
            + f". I will tell you of {'it' if len(names) == 1 else 'those'} the next time."
        )
    return text + old


# --------------------------------------------------------------------------- listing and stopping


async def _show(tools: Any, docs: Sequence[Dict[str, Any]]) -> str:
    if not docs:
        return (
            "You have no alerts. Say, for example, *alert me when CO2 goes above 1000 ppm in* and "
            "a room, to set one."
        )
    points = await _points_now(tools, docs)
    lines = [f"You have {len(docs)} alert{'s' * (len(docs) != 1)}:"]
    for n, doc in enumerate(docs, 1):
        lines.append(f"{n}. {_name_of(doc)}{_state_now(doc, points, tools)} (id {doc.get('id')})")
    return "\n".join(lines) + "\n\n" + _how_told(tools.building_id)


async def _points_now(tools: Any, docs: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    from . import toolbox as tb

    book = await tools._map()
    wanted = {p["uuid"] for d in docs for p in (d.get("watch") or {}).get("points") or []}
    points = [book.by_uuid[u] for u in wanted if u in book.by_uuid]
    if not points:
        return {}
    now = tools._now()
    found, _ = await tools._reader.newest(
        points, now - timedelta(hours=tb.LATEST_WITHIN_HOURS), now
    )
    return {u: n for u, n in found.items() if n.possible}


def _state_now(doc: Dict[str, Any], newest: Dict[str, Any], tools: Any) -> str:
    watch = doc.get("watch") or {}
    points = watch.get("points") or []
    if not points:
        return ": set before alerts named their sensors, so please set it again"
    read = [(p, newest[p["uuid"]]) for p in points if p["uuid"] in newest]
    if not read:
        return ": no reading in the last day"
    above = (doc.get("trigger") or {}).get("op") != "<"
    if len(points) == 1:
        point, reading = read[0]
        return (
            f": {_figure(reading.value, point.get('unit') or '')} "
            f"{_when(reading.at, tools.tz, tools._now())}"
        )
    over = sum(1 for p, n in read if _beyond(n.value, float(p["limit"]), above))
    return f": {over or 'none'} of {len(read)} {'above' if above else 'below'} it now"


async def _stop(
    tools: Any,
    store: Any,
    user_id: str,
    docs: Sequence[Dict[str, Any]],
    order: Dict[str, Any],
    message: str = "",
) -> Tuple[str, bool]:
    if not docs:
        return "You have no alerts, so there is nothing to stop.", False
    ids = order.get("ids")
    wanted = {str(i).strip("[] ").lower() for i in (ids if isinstance(ids, list) else [ids]) if i}
    gone = [d for d in docs if order.get("all") is True or str(d.get("id")).lower() in wanted]
    if not gone and len(docs) == 1 and not wanted:
        gone = list(docs)
    # Deleting cannot be undone. "The one for 5.08" is not whichever alert there happens to be.
    unmet = [
        n
        for n in re.findall(r"\d+(?:[.,]\d+)*", message)
        if order.get("all") is not True and gone and not any(n in _all_of(d) for d in gone)
    ]
    if not gone or unmet:
        some = "\n".join(f"{n}. {_name_of(d)} (id {d.get('id')})" for n, d in enumerate(docs, 1))
        none = f"None of your alerts is about {unmet[0]}. " if unmet else ""
        return f"{none}Which one should I stop?\n{some}", True
    failed = [
        d for d in gone if not await store.delete_alert(user_id, tools.building_id, str(d["id"]))
    ]
    if failed:
        return "I could not stop that alert just now. Please try again.", False
    for doc in gone:
        await _forget_state(tools.building_id, str(doc["id"]))
    left = len(docs) - len(gone)
    return (
        "Stopped: "
        + "; ".join(_name_of(d) for d in gone)
        + f". You have {left or 'no'} {'other ' if left else ''}alert{'s' * (left != 1)}"
        + (" left." if left else " now."),
        False,
    )


# --------------------------------------------------------------------------- one turn


def _all_of(doc: Dict[str, Any]) -> str:
    """What an alert may be called by: its name, its limit, its id and its one place."""
    points = (doc.get("watch") or {}).get("points") or []
    where = str(points[0].get("where")) if len(points) == 1 else ""
    limit = (doc.get("trigger") or {}).get("threshold")
    shown = f"{limit:g}" if isinstance(limit, (int, float)) else ""
    return f"{_name_of(doc)} {shown} {doc.get('id')} {where}"


async def _live(user_role: str, user_id: str, question: str) -> Any:
    from .toolbox import Toolbox

    return await Toolbox.live(role=user_role, user_id=user_id, question=question)


async def answer(
    message: str,
    history: Sequence[Dict[str, str]],
    user_id: str,
    role: str = "",
    known: str = "",
    orders: Optional[List[Tuple[str, Dict[str, Any]]]] = None,
    tools: Any = None,
    store: Any = None,
    ask: Optional[Ask] = None,
) -> Dict[str, Any]:
    """Carry out what the message orders: ``{"text", "waits"}``; no text when it orders nothing."""
    if store is None:
        from orchestrator.services.user_alert_store import get_user_alert_store

        store = get_user_alert_store()
    tools = tools or await _live(role, user_id, message)
    docs = await _alerts_of(store, user_id, tools.building_id)
    if orders is None:
        orders = await read(message, history, docs, known, ask)
    # What the person said, and the last answer: "yes" takes up the figure it offered.
    before = [t["content"] for t in history if t.get("role") == "user"]
    before += [t["content"] for t in history if t.get("role") == "assistant"][-1:]
    texts: List[str] = []
    waits = False
    for what, given in orders:
        if what == "set":
            text, more = await _set(tools, store, user_id, message, before, given, docs)
            docs = await _alerts_of(store, user_id, tools.building_id)
        elif what == "show_alerts":
            text, more = await _show(tools, docs), False
        elif what == "stop_alerts":
            text, more = await _stop(tools, store, user_id, docs, given, message)
            docs = await _alerts_of(store, user_id, tools.building_id)
        elif what == "not_a_measured_value":
            text, more = f"I can't alert you to that. {_NOT_MEASURED}", False
        else:
            continue
        waits = waits or more
        if text not in texts:
            texts.append(text)
    for once in (f" {_how_told(tools.building_id)}", f"\n\n{_HOW_TO_GO_ON}"):
        # Two alerts set by one message are told of once how they will be heard.
        said = [n for n, text in enumerate(texts) if once in text]
        for n in said[:-1]:
            texts[n] = texts[n].replace(once, "")
    return {"text": "\n\n".join(texts), "waits": waits}


_NOT_MEASURED = (
    "An alert here compares what a sensor measures with a limit, and I keep no reminders for a "
    "set time. I can tell you when a value such as the temperature or the CO2 of a room goes "
    "above or below a figure you give."
)


async def _alerts_of(store: Any, user_id: str, building_id: str) -> List[Dict[str, Any]]:
    docs = await store.list_alerts(user_id, building_id)
    return sorted(docs, key=lambda d: (str(d.get("created_at") or ""), str(d.get("id"))))


def _talk_key(state: Any) -> str:
    """Kept with the conversation: a chat window's turn starts with nothing on its bus."""
    return f"user:alert_talk:{getattr(state, 'conversation_id', '') or ''}"


async def _talked(state: Any) -> bool:
    """Whether the turn before was about an alert. Read once: it is so for one reply only."""
    from orchestrator.redis_manager import redis_manager

    key = _talk_key(state)
    try:
        if not await redis_manager.get_cache(key):
            return False
        await redis_manager.delete_cache(key)
        return True
    except Exception as exc:
        logger.warning(f"[agent.watch] the turn before not read: {type(exc).__name__}: {exc}")
        return False


async def _keep_talk(state: Any) -> None:
    from orchestrator.redis_manager import redis_manager

    try:
        await redis_manager.set_cache(_talk_key(state), "1", ttl=_TALK_KEPT_S)
    except Exception as exc:
        logger.warning(f"[agent.watch] the turn not kept: {type(exc).__name__}: {exc}")


async def goes_on(state: Any, ask: Optional[Ask] = None) -> bool:
    """Whether this message is about an alert of the person's own, before any lane is chosen.

    Read by a model only when the words order one, or the turn before was about one: "900 then"
    and "stop that" say nothing by themselves. What was read is left on the bus for the node.
    """
    bus = getattr(state, "intermediate_results", None)
    if not isinstance(bus, dict):
        return False
    bus.pop(ORDERS_KEY, None)
    if not enabled():
        return False
    talked = await _talked(state)
    from orchestrator.services.user_preference_store import identified

    from . import first_attempt

    message = first_attempt.question_of(state)
    if not (ordered(message) or (talked and len(message.split()) <= 25)):
        return False
    if not identified(str(bus.get("user_id") or ""), str(bus.get("user_role") or "guest")):
        return ordered(message)  # its node says that one has to be signed in
    from orchestrator.services.user_alert_store import get_user_alert_store
    from shared.config import settings

    docs = await _alerts_of(
        get_user_alert_store(), str(bus["user_id"]), str(settings.BUILDING_ID or "")
    )
    if len(docs) == 1 and _STOP_IT_RE.match(message):
        # Read by the model, "delete it please" was something else, and the alert stayed.
        bus[ORDERS_KEY] = [["stop_alerts", {"ids": [str(docs[0].get("id"))]}]]
        return True
    known = await _known(bus, message)
    orders = await read(message, first_attempt.history(state.messages), docs, known, ask)
    if not orders or all(what == "something_else" for what, _ in orders):
        return False
    bus[ORDERS_KEY] = [list(o) for o in orders]
    return True


async def _known(bus: Dict[str, Any], message: str) -> str:
    """The person's usual place, when the words point at it."""
    from orchestrator.services import usual_place

    return usual_place.in_words(
        await usual_place.held(bus) if usual_place.refers(message) else None
    )


async def turn(state: Any) -> str:
    """What the alert lane answers. The turn after it may go on with it."""
    from orchestrator.services.user_preference_store import identified

    from . import first_attempt

    bus = state.intermediate_results
    user_id, role = str(bus.get("user_id") or ""), str(bus.get("user_role") or "guest")
    if not identified(user_id, role):
        return (
            "An alert of your own needs you to be signed in with your own account, so that I know "
            "whom to tell. I can tell you what is measured now, if you name the place."
        )
    message = first_attempt.question_of(state)
    orders = bus.pop(ORDERS_KEY, None)
    try:
        out = await answer(
            message,
            first_attempt.history(state.messages),
            user_id,
            role,
            known=await _known(bus, message),
            orders=[(o[0], o[1]) for o in orders] if orders else None,
        )
    except Exception as exc:  # nothing was saved, and the person is told so
        logger.error(f"[agent.watch] {type(exc).__name__}: {exc}", exc_info=True)
        await _keep_talk(state)
        return "I couldn't do that just now, and no alert was changed. Please try again."
    await _keep_talk(state)
    return out["text"] or (
        "I haven't created an alert. Tell me what to watch, where, and the value: for example, "
        "*alert me when CO2 goes above 1000 ppm in* and a room."
    )


# --------------------------------------------------------------------------- checking


def _state_key(building_id: str, rule_id: str) -> str:
    return f"user:alert_state:{building_id}:{rule_id}"


def _told_key(building_id: str, user_id: str) -> str:
    return f"user:alert_told:{building_id}:{user_id}"


async def _keep_state(building_id: str, rule_id: str, state: Dict[str, Any]) -> None:
    from orchestrator.redis_manager import redis_manager

    await redis_manager.set_cache(_state_key(building_id, rule_id), json.dumps(state), ttl=_KEPT_S)


async def _forget_state(building_id: str, rule_id: str) -> None:
    from orchestrator.redis_manager import redis_manager

    await redis_manager.delete_cache(_state_key(building_id, rule_id))


async def _state_of(building_id: str, rule_id: str) -> Dict[str, Any]:
    from orchestrator.redis_manager import redis_manager

    raw = await redis_manager.get_cache(_state_key(building_id, rule_id))
    try:
        held = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        held = None
    return held if isinstance(held, dict) else {}


def crossed(
    doc: Dict[str, Any], newest: Dict[str, Any], held: Dict[str, Any], now: datetime
) -> Tuple[List[Tuple[Dict[str, Any], Any]], Dict[str, Any]]:
    """(the sensors to tell of, each with its reading; what to remember of each sensor).

    Told once when it goes over, not every minute it stays there, and again only after it has
    been back and at least ``_NOT_AGAIN_WITHIN`` has passed.
    """
    trigger = doc.get("trigger") or {}
    above = trigger.get("op") != "<"
    lasts = timedelta(minutes=int(trigger.get("duration_min") or 0))
    tell: List[Tuple[Dict[str, Any], Any]] = []
    after: Dict[str, Any] = {}
    for point in (doc.get("watch") or {}).get("points") or []:
        uuid = point["uuid"]
        was = dict(held.get(uuid) or {})
        reading = newest.get(uuid)
        if reading is None:
            if was:
                after[uuid] = was  # no reading says nothing about the value
            continue
        told_at = was.get("told_at")
        if not _beyond(reading.value, float(point["limit"]), above):
            if told_at:
                after[uuid] = {"told_at": told_at}
            continue
        since = was.get("since") or reading.at.isoformat()
        entry = {"since": since, "over": bool(was.get("over"))}
        if told_at:
            entry["told_at"] = told_at
        if not entry["over"] and reading.at - datetime.fromisoformat(since) >= lasts:
            entry["over"] = True
            if not told_at or now - datetime.fromisoformat(told_at) >= _NOT_AGAIN_WITHIN:
                entry["told_at"] = now.isoformat()
                tell.append((point, reading))
        after[uuid] = entry
    return tell, after


async def check(building_id: str, tools: Any = None, store: Any = None) -> int:
    """Read every watched sensor once and tell whoever set an alert that is met. Returns how many."""
    if store is None:
        from orchestrator.services.user_alert_store import get_user_alert_store

        store = get_user_alert_store()
    docs = [
        d
        for d in await store.get_all_building_alerts(building_id)
        if (d.get("watch") or {}).get("points")
    ]
    if not docs:
        return 0
    tools = tools or await _live("", "", "")
    newest = await _points_now(tools, docs)
    met = 0
    for doc in docs:
        rule_id = str(doc.get("id"))
        held = await _state_of(building_id, rule_id)
        tell, after = crossed(doc, newest, held, tools._now())
        if after != held:
            await _keep_state(building_id, rule_id, after)
        if tell:
            met += 1
            await _tell(building_id, doc, tell, tools.tz)
    return met


async def _tell(
    building_id: str, doc: Dict[str, Any], tell: Sequence[Tuple[Dict[str, Any], Any]], tz: str
) -> None:
    """Keep the notice for the person's next answer, and send it on the building's channels."""
    from orchestrator.redis_manager import redis_manager

    notice = {
        "name": _name_of(doc),
        "tz": tz,
        "met": [
            {
                "where": p["where"],
                "value": _figure(r.value, p.get("unit") or ""),
                "at": r.at.isoformat(),
            }
            for p, r in tell
        ],
    }
    key = _told_key(building_id, str(doc.get("user_id") or ""))
    client = await redis_manager._ensure_client()
    await client.rpush(key, json.dumps(notice))
    await client.ltrim(key, -_MOST_ALERTS, -1)
    await client.expire(key, _NOTICES_KEPT_S)
    logger.info(f"[agent.watch] alert {doc.get('id')} met at {len(tell)} place(s)")
    try:
        from orchestrator.services.notification_service import get_notification_service

        await get_notification_service(building_id).dispatch(
            title=f"Alert: {notice['name']}",
            message=_notice_in_words(notice),
            severity="warning",
            building_id=building_id,
            source=f"alert:{doc.get('id')}",
        )
    except Exception as exc:
        logger.warning(f"[agent.watch] not sent on a channel: {type(exc).__name__}: {exc}")


def _notice_in_words(notice: Dict[str, Any], now: Optional[datetime] = None) -> str:
    met = notice.get("met") or []
    said = [
        f"{m['where']} read {m['value']} {_when(datetime.fromisoformat(m['at']), notice['tz'], now)}"
        for m in met[:_SHOW_PLACES]
    ]
    more = f", and {len(met) - _SHOW_PLACES} more places" if len(met) > _SHOW_PLACES else ""
    return f"{notice['name']}: {'; '.join(said)}{more}."


async def told(user_id: str, role: str = "", building_id: str = "") -> str:
    """What has happened to this person's alerts since they last asked something; "" for nothing.

    It is told once. The answer it goes under is somebody's own, so it is added after the answer
    has been kept in any shared cache.
    """
    from orchestrator.services.user_preference_store import identified

    if not enabled() or not identified(user_id, role):
        return ""
    from orchestrator.redis_manager import redis_manager

    client = await redis_manager._ensure_client()
    if client is None:
        return ""
    key = _told_key(building_id, user_id)
    raw = await client.lrange(key, 0, -1)
    if not raw:
        return ""
    await client.delete(key)
    notices = [json.loads(r if isinstance(r, str) else r.decode()) for r in raw]
    lines = [f"- {_notice_in_words(n)}" for n in notices[-_SHOW_PLACES:]]
    earlier = len(notices) - len(lines)
    return (
        f"**Your alert{'s' * (len(notices) != 1)}, met since you last wrote:**\n"
        + "\n".join(lines)
        + (f"\n- and {earlier} earlier" if earlier > 0 else "")
    )


def under(answer: str, news: str) -> str:
    """The notice right under the answer, before the folded panel of evidence that may follow it."""
    at = answer.find("<details")
    if at < 0:
        return f"{answer}\n\n{news}"
    text = re.sub(r"(?:\s|---)+$", "", answer[:at])
    return f"{text}\n\n{news}{answer[len(text):]}" if text else f"{news}\n\n{answer}"


async def run_forever(building_id: str, interval_s: int = 60) -> None:
    """The checking loop, started with the orchestrator."""
    logger.info(f"[agent.watch] checking personal alerts every {interval_s} s")
    while True:
        await asyncio.sleep(interval_s)
        try:
            if enabled():
                await check(building_id)
        except Exception as exc:
            logger.warning(f"[agent.watch] not checked: {type(exc).__name__}: {exc}")
