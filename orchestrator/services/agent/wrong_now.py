# -*- coding: utf-8 -*-
"""What every record of the building says is wrong at this moment, in one lookup.

"Anything I should know about today?" was answered from whichever two or three lookups the model
chose. One run read the status register and said that no lift is out of service; the outage log
held two open faults of the main lift. The next run read the log and left out the alarms. Which
records say that something is wrong is known beforehand, so one lookup reads them all: the
alarms, the outages, the asset status, the incidents, the work orders and the sensor faults, and
every other register's rows whose own state says that the thing does not do its work: a refuge
point whose intercom is dead stands in the evacuation register and in no log of outages.

Records that disagree are put side by side here, because the model does not see it by itself:
an outage never closed in the log, and a later status record that calls the same kind of asset
operational.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from orchestrator.services import fault_overview
from orchestrator.services.agent import alike, by_meaning
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import closures
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import silent, upstairs

#: OntoSage's own register of incidents; a building that keeps none simply has no line for it.
_INCIDENTS = "IncidentRecord"
_SHOW = 6
_SHOW_EQUIPMENT = 12
_SHOW_SENSORS = 25
#: What a line about an incident gives, of the fields the register has.
_OF_AN_INCIDENT = (
    ("name", "what"),
    ("effectiveFrom", "since"),
    ("locationText", "where"),
    ("potentialSeverity", "could_have_been"),
    ("actionsOutstanding", "still_to_do"),
)


#: A state that says the thing does not do its work. "Overdue" and "expired" are what_is_due's.
_BAD_RE = re.compile(
    r"\b(?:defective|failed|faulty|degraded|damaged|broken|unsafe|inoperative|unserviceable|"
    r"unavailable|out of (?:service|order|use)|not (?:working|operational|usable|in service))\b"
)
_STATE_FIELD_RE = re.compile(r"(?:status|state)$", re.IGNORECASE)
_SAYS_WHY_RE = re.compile(r"defect|fault|reason", re.IGNORECASE)
#: Registers that have a line of their own in the overview.
_READ_ALREADY = frozenset({"AlarmEvent", "IncidentRecord", "WorkOrder", "AssetStatus"})
#: What harms people comes before a projector, whatever the register's place in the alphabet.
_SAFETY_RE = re.compile(r"\b(?:fire|evacuation|hazard|safety|emergency)\b", re.IGNORECASE)
_SHOW_MARKED = 12
_SHOW_ABOUT = 15
_WHY_LONG = 170
#: Words that ask whether something is wrong and name no kind of thing.
_NO_KIND = by_meaning.stems(
    "everything anything all building equipment equipments system systems thing things item items "
    "asset assets infrastructure component components problem problems issue issues fault faults "
    "faulty broken defect defects defective wrong service order reported status now today current "
    # "Is the building healthy?" looked for what names "health", found none, and was told "yes,
    # it is", with 56 jobs unfinished (BUG-2405).
    "health healthy unhealthy condition shape state worry worries worrying concern concerns general "
    "overall attention urgent risk risks trouble troubles place site performance"
)


#: "Lift B is out of service to 2026-09-12": the day a row's own words give for the end of it.
_TO_THE_DAY_RE = re.compile(
    r"\b(?:to|until|till|through|by|back\s+on|expected(?:\s+on)?)\s+(\d{4}-\d\d-\d\d)\b",
    re.IGNORECASE,
)


def _was_to_end(row: reg.Record, today: str) -> str:
    """The day by which a row's own fields or words end it, when that day has gone by, or ""."""
    said = [d for v in row.fields.values() for d in _TO_THE_DAY_RE.findall(str(v))]
    if said and max(said) < today:
        return max(said)
    return "" if said else reg.ended_on(row.fields, today)


def _marked(book: reg.Registers, today: str = "") -> List[Dict[str, str]]:
    """The rows of the registers whose own state says that the thing does not do its work.

    One that was to end on a day gone by is told so and stands last: a lift "out of service to
    12 September" was given in December as what somebody would meet on the way that day.
    """
    lines = []
    for name, rows in book.rows.items():
        title = book.titles.get(name, name)
        for row in rows if name not in _READ_ALREADY else ():
            bad = {
                k: reg.plain(v)
                for k, v in row.fields.items()
                if _STATE_FIELD_RE.search(k) and _BAD_RE.search(reg.plain(v))
            }
            if not bad:
                continue
            key = "recordStatus" if "recordStatus" in bad else sorted(bad)[0]
            state = bad.pop(key)
            why = [v for k, v in row.fields.items() if _SAYS_WHY_RE.search(k) and k not in bad]
            why += [str(row.fields[k]) for k in bad] + [str(row.fields.get("note") or "")]
            line = {
                "what": row.label or row.id,
                "state": state if key == "recordStatus" else f"{by_meaning._spaced(key)}: {state}",
                "why": next((w for w in why if w), "")[:_WHY_LONG],
                "where": str(row.fields.get("locationText") or ""),
                "register": title,
                "recorded": str(row.fields.get("effectiveFrom") or "")[:10],
            }
            over = _was_to_end(row, today) if today else ""
            if over:
                line["was_to_end_on"] = f"{over}, which has passed: may be over, no record says so"
            lines.append({k: v for k, v in line.items() if v})
    lines.sort(
        key=lambda x: (
            "was_to_end_on" in x,
            not _SAFETY_RE.search(x["register"]),
            x["register"],
            x["what"],
        )
    )
    return lines


#: What a line carries when its own end date, or a later record, speaks against it.
_DOUBTED = ("was_to_end_on", "but_the_status_records_say")
_OF_THE_DOUBTED = (
    "these are not known to be wrong now: the end date that the record itself gave has passed, or "
    "a later status calls the thing working. Never call one out of service or broken today: say "
    "what was recorded, both dates, and that no record says it was closed"
)


def _apart(lines: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The lines that nothing speaks against, and those that may be over.

    In December "the lift is currently out of service" was told twice from a row of September,
    with the day it was to end on standing in the same line.
    """
    doubted = [x for x in lines if any(k in x for k in _DOUBTED)]
    return [x for x in lines if x not in doubted], doubted


#: What else a thing is called: read to find it, and never told.
_ALSO = "_also_called"


def _of_that_kind(about: str, lines: List[Tuple[str, Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """The lines that name the kind of thing asked about, by every word of it or else by any.

    What else a thing is called counts for the first only: "refill" stands in the everyday words
    of a water point, and one word of three is no reason to name it.
    """
    wanted = by_meaning.stems(about) - _NO_KIND
    said = [
        (
            kind,
            line,
            alike.things_in(" ".join(str(v) for k, v in line.items() if k != _ALSO)),
            alike.things_in(line.get(_ALSO)),
        )
        for kind, line in lines
    ]
    for enough, by_any_name in ((len(wanted), True), (1, False)):
        fits = [
            {"from": k, **line}
            for k, line, words, more in said
            if alike.fitting(wanted, words | more if by_any_name else words) >= enough
        ]
        if fits and wanted:
            # A door before the lift whose door is at fault.
            return sorted(
                fits, key=lambda x: not alike.fitting(wanted, alike.things_in(x.get("what")))
            )
    return []


async def _by_room(tools: Any) -> Dict[str, int]:
    """The floor of each room by the words of its name that hold a number ("7.31", "rm001a")."""
    if not hasattr(tools, "_map"):
        return {}
    found: Dict[str, Set[int]] = {}
    for place in (await tools._map()).places.values():
        if place.kind == "room" and place.floor is not None:
            for word in cat.tokens(place.said):
                if re.search(r"\d", word):
                    found.setdefault(word, set()).add(place.floor)
    return {word: next(iter(floors)) for word, floors in found.items() if len(floors) == 1}


def _on_floor(
    floor: int, lines: List[Tuple[str, Dict[str, Any]]], rooms: Dict[str, int]
) -> List[Tuple[str, Dict[str, Any]]]:
    """The lines whose thing is on a floor, by the floor or by a room that they name.

    "Any open faults on level 3?" was given what is wrong on every other level as well: the
    word "level" stands in all of their names (BUG-2194).
    """
    kept = []
    for kind, line in lines:
        # Where it is, before what it is: "Air handler, level 3" stands in a plant room on level 0
        # and serves the third, so either is a reason to name it.
        said = " ; ".join(str(line.get(k) or "") for k in ("what", "where", "place", "asset"))
        floors = cat.floors_named(said) | {rooms[w] for w in cat.tokens(said) if w in rooms}
        if floor in floors:
            kept.append((kind, line))
    return kept


async def _jobs_there(tools: Any, stamp: str, floor: int) -> Tuple[int, List[Dict[str, Any]]]:
    """How many work orders are not finished on a floor, and the most urgent of them."""
    if not tools._events:
        return 0, []
    got = await tools.query_events("work order", stamp, stamp, place=f"floor {floor}")
    still = got.get("not_finished_now_whenever_it_began") or {}
    return int(still.get("in_all") or 0), [
        {k: r[k] for k in ("place", "start", "priority", "trade", "issue", "asset") if r.get(k)}
        for r in (got.get("most_urgent_unfinished") or [])[:_SHOW]
    ]


#: Words of a question that stand in the names of many things and choose none.
_NO_NAME = _NO_KIND | by_meaning.stems(
    "floor level room building today first attention record main"
)


def _named_in(question: str, lines: List[Tuple[str, Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """The lines whose own name has a word of the question."""
    words = by_meaning.stems(question) - _NO_NAME
    return _told(
        {"from": k, **x} for k, x in lines if alike.fitting(words, alike.things_in(x.get("what")))
    )


def _told(rows: Iterable[Any]) -> List[Any]:
    """The lines as they are given, without the names they were only found by."""
    return [{k: v for k, v in x.items() if k != _ALSO} if isinstance(x, dict) else x for x in rows]


def _first(rows: List[Any], show: int, in_all: int = 0) -> List[Any]:
    """The first rows, and how many follow: the five shown were given as the number there are."""
    more = max(in_all, len(rows)) - min(show, len(rows))
    return [*_told(rows[:show]), *([f"and {more} more, not listed here"] if more > 0 else [])]


def _day(tools: Any, at: Any) -> str:
    return tools._to_local(at)[:10] if at else ""


def _equipment(tools: Any, outages: List[Dict[str, Any]], working: List[Dict[str, Any]]) -> List:
    """One line an asset, the rarest kind first: a lift is not to follow eight screens."""
    assets: Dict[str, Dict[str, Any]] = {}
    for o in sorted(outages, key=lambda o: str(o.get("since") or "")):
        one = assets.setdefault(
            o["what"], {"what": o["what"], "since": o.get("since"), "why": [], "_of": o}
        )
        one["newest"] = o.get("since")
        if o.get("reason") and o["reason"] not in one["why"]:
            one["why"].append(o["reason"])
    kinds = Counter(str(a["_of"].get("kind") or "") for a in assets.values())
    lines = []
    for a in sorted(
        assets.values(),
        key=lambda a: (kinds[str(a["_of"].get("kind") or "")], str(a["what"]), str(a["since"])),
    ):
        line = {"what": a["what"], "since": _day(tools, a["since"]), "why": "; ".join(a["why"])}
        later = _said_to_work(a["_of"], a["newest"], working)
        if later:
            line["but_the_status_records_say"] = (
                f"{later[0]['state']} on {_day(tools, later[0]['since'])}: "
                + ", ".join(w["what"] for w in later[:3])
            )
        lines.append({k: v for k, v in line.items() if v})
    return lines


def _said_to_work(outage: Dict[str, Any], since: Any, working: List[Dict[str, Any]]) -> List:
    """The status records, later than an asset's newest open outage, that call it working.

    The same asset when the records name it; else every one of its kind, when they all work.
    """
    asset, kind = str(outage.get("asset") or "").lower(), str(outage.get("kind") or "").lower()
    if not kind:
        return []
    later = [w for w in working if w.get("since") and (not since or w["since"] > since)]
    same = [w for w in later if str(w.get("id") or "").lower() == asset]
    if same:
        return same
    alike = [w for w in later if str(w.get("id") or "").lower().split("_")[0] == kind]
    # A screen in another room says nothing of this one. Of two lifts and one outage "lift
    # main", both records do.
    return alike if 0 < len({w.get("id") for w in alike}) <= 3 else []


async def _asked_of(tools: Any, about: str) -> Tuple[Optional[Set[str]], str]:
    """The sensors that "CO2 sensors on floor 2" means, and what was understood; None for all."""
    number = cat.floor_number(about)
    words = re.sub(r"\b\d+(?:st|nd|rd|th)?(?![\w.])", " ", _INSTRUMENTS_RE.sub(" ", about)).split()
    what = " ".join(w for w in words if by_meaning.stems(w) - _NO_KIND - _NO_FLOOR)
    specs = await tools._specs(what) if what else []
    if number is None and not specs:
        return None, ""
    on = {
        p.uuid
        for p, place in (await tools._map()).sensors(specs)
        if number is None or (place and place.floor == number)
    }
    said = f"{what} sensors" if specs else "the sensors"
    return on, said + ("" if number is None else f" on floor {number}")


def _still_told_there(held: Any, faulty: Set[str], unread: Set[str]) -> Dict[str, Any]:
    """What other sensors still measure in the places of the faulty ones.

    With 34 sensors of one kind silent, an answer said that nothing could be told about the air of
    those rooms, whose carbon dioxide was being read (30 December 2026).
    """
    there = {p for u in faulty for p in getattr(held.by_uuid.get(u), "at", ()) or ()}
    others = [
        p
        for u, p in held.by_uuid.items()
        if u not in faulty | unread and silent.senses(p) and there.intersection(p.at)
    ]
    if not others:
        return {}
    kinds = Counter(q for p in others for q in sorted(held.quantities_of(p))[:1])
    return {
        "other_sensors_there_still_send": {
            "places_with_a_faulty_sensor": len(there),
            "of_them_still_measured_by_others": len(there & {a for p in others for a in p.at}),
            "what_they_measure": [k.replace("_", " ") for k, _n in kinds.most_common(8)],
        }
    }


async def sensors(tools: Any, about: str = "") -> Dict[str, Any]:
    """The sensors not to rely on: silent now, or sending one unchanging value.

    "Which sensors can I not rely on?" had a count to go by and no names (FEAT-1939). Who is silent
    is asked of the stores, who is stuck is read from the fault detector's log (BUG-2277).
    """
    from orchestrator.services.agent import toolbox as tb

    now = tools._now()
    only, said = await _asked_of(tools, about)
    if only is not None and not only:
        return {"status": tb.NOTHING_MATCHED, "note": f"the building has no such sensor: {said}"}
    found, quiet = await asyncio.gather(
        fault_overview._sensor_faults(tools._events, now), silent.look(tools, only=only)
    )
    again = await silent.moving_again(tools, [one["uuid"] for one in found.items])
    if not found.checked and not quiet.checked:
        why = quiet.why_not or found.note or "the sensor fault log was not read"
        return {"status": tb.FAILED, "error": why}
    held = await tools._map()

    def _line(point: Any, uuid: str, fault: str, **when: str) -> Dict[str, str]:
        places = [held.places[p] for p in (point.at if point else ()) if p in held.places]
        measures = sorted(held.quantities_of(point))[:1] if point else []
        line = {
            "place": places[0].said if places else "place not recorded",
            "measures": measures[0].replace("_", " ") if measures else "",
            "sensor": (point.label or point.local) if point else uuid,
            "fault": fault,
            **when,
        }
        return {k: v for k, v in line.items() if v}

    as_one = quiet.stores_that_stopped
    lines = [
        _line(p, p.uuid, _STOPPED, last_reading=tools._to_local(at)[:16])
        for p, at in quiet.stopped
        if p.store not in as_one
    ]
    lines += [_line(p, p.uuid, _LONG_SILENT) for p in quiet.long_silent]
    not_sensed = {u for u, p in held.by_uuid.items() if not silent.senses(p)}
    meant = (set(held.by_uuid) if only is None else only) - not_sensed
    is_silent = {p.uuid for p, _at in quiet.stopped} | {p.uuid for p in quiet.long_silent}
    stuck, faulty = 0, set(is_silent)
    for one in found.items:
        if one["uuid"] in is_silent | not_sensed | again or (only and one["uuid"] not in only):
            continue
        since = _day(tools, fault_overview._parse_dt(str(one.get("since") or "")))
        lines.append(_line(held.by_uuid.get(one["uuid"]), one["uuid"], one["what"], since=since))
        stuck += one["what"] == _STUCK
        faulty.add(one["uuid"])
    kinds = Counter(line["fault"] for line in lines)
    in_all = len(lines) + sum(p.store in as_one for p, _at in quiet.stopped)
    out: Dict[str, Any] = {
        # That every one of them sends is an answer too, once the stores have said it.
        "status": tb.OK if in_all or quiet.checked else tb.NOTHING_MATCHED,
        "at": tools._to_local(now)[:16],
        "_series": ["events"],
        **({"asked_about": said} if said else {}),
        ("sensors_of_these" if said else "sensors_in_the_building_with_stored_readings"): len(
            meant
        ),
        "sensors_with_a_fault_now": in_all,
    }
    if quiet.checked:
        out["sensors_sending_now"] = quiet.sending
        out["stopped_sending"] = len(quiet.stopped)
        out["no_reading_for_a_long_time"] = {
            "sensors": len(quiet.long_silent),
            "looked_back_days": silent.LONG_DAYS,
        }
        if quiet.unread:
            out["could_not_be_asked_when_they_last_sent"] = len(quiet.unread)
    else:
        out["stopped_sending"] = f"NOT CHECKED: {quiet.why_not}"
    if as_one:
        out.update(_stopped_as_one(tools, held, quiet))
    if quiet.checked:
        out.update(_still_told_there(held, faulty, {p.uuid for p in quiet.unread}))
    if not found.checked:
        out["still_sending_one_unchanging_value"] = "NOT CHECKED: " + (
            found.note or "the log of the fault detector could not be read"
        )
    else:
        out["still_sending_one_unchanging_value"] = stuck
        if found.as_of:
            out["unchanging_values_last_looked_for"] = tools._to_local(found.as_of)[:16]
        if only is None:
            out["had_a_gap_or_a_stuck_value_in_the_last_24_hours_and_work_again"] = (
                found.over + len(again)
            )
    out["how_it_is_known"] = (
        "from the stored readings alone. Stopped: nothing for three times the sensor's usual "
        "interval, and half an hour at least. Unchanging: the same value for hours. Nobody has "
        "tested the instruments, and a wrong value that keeps changing is not seen. A check of "
        "the instrument, and readings that move again, would settle it"
    )
    asked = " ".join(str(getattr(tools, k, "") or "") for k in ("question", "in_full"))
    if quiet.long_silent and _OF_THE_SENSORS_RE.search(asked):
        # "None has stopped reporting", with four that have sent nothing for a month.
        n = len(quiet.long_silent)
        of = sorted(
            {x["measures"] for x in lines if x["fault"] == _LONG_SILENT and "measures" in x}
        )
        out["_goes_with"] = {
            "unless": rf"\b{silent.LONG_DAYS}\b|\bmonth",
            "text": f"{n} sensor{'s have' if n > 1 else ' has'} sent no reading in the last "
            f"{silent.LONG_DAYS} days" + (f" ({', '.join(of[:4])})." if of else "."),
        }
    if lines:
        quantities = Counter(line.get("measures") or "another quantity" for line in lines)
        out.update(by_fault=dict(kinds), by_quantity=dict(quantities.most_common()))
        out["sensors"] = _first(
            sorted(lines, key=lambda x: (_FAULTS.get(x["fault"], 0), x["place"])), _SHOW_SENSORS
        )
    return out


_INSTRUMENTS_RE = re.compile(r"\b(?:sensor|meter|instrument)s?\b", re.IGNORECASE)
#: The question is of the sensors themselves, and not of the air or the doors they read.
_OF_THE_SENSORS_RE = re.compile(
    r"\b(?:sensor|meter|instrument|logger|detector|reading)s?\b|\breport(?:ing|ed)?\b",
    re.IGNORECASE,
)
_STOPPED = "stopped sending"
_STUCK = "stuck on one value"
_LONG_SILENT = f"no reading in the last {silent.LONG_DAYS} days"
_FAULTS = {_STOPPED: 0, _STUCK: 1, _LONG_SILENT: 2}


def _stopped_as_one(tools: Any, held: Any, quiet: silent.Silence) -> Dict[str, Any]:
    """The stores of which every sensor stopped at one time: an import that stopped."""
    lines = []
    for store, at in sorted(quiet.stores_that_stopped.items(), key=lambda x: x[1]):
        there = [p for p, _at in quiet.stopped if p.store == store]
        measure = Counter(q.replace("_", " ") for p in there for q in held.quantities_of(p))
        lines.append(
            {
                "sensors": len(there),
                "measure": ", ".join(q for q, _n in measure.most_common(6)),
                "last_reading": tools._to_local(at)[:16],
            }
        )
    out: Dict[str, Any] = {"stopped_all_together": lines}
    every = quiet.sending == 0 and not quiet.unread
    out["what_that_means"] = (
        (
            "every sensor of the building stopped at one time: "
            if every
            else "these stopped as one: "
        )
        + "the readings no longer reach the database. That is the supply of the data, not that many "
    )
    out["what_that_means"] += "broken instruments"
    return out


def names_a_kind(about: Any) -> bool:
    """Whether an overview is asked of one kind of thing ("doors") and not of the building."""
    return bool(by_meaning.stems(about) - _NO_KIND)


async def _jobs_by_issue(tools: Any, stamp: str) -> List[Dict[str, Any]]:
    """What the unfinished work orders are for, each issue with how many; [] when not logged."""
    if not tools._events:
        return []
    got = await tools.query_events("work order", stamp, stamp, count_by="issue")
    return [
        {"what": issue, "work_orders_not_finished": n}
        for issue, n in (got.get("counts") or {}).items()
        if issue and not issue.startswith("(")
    ]


async def look(tools: Any, about: str = "") -> Dict[str, Any]:
    """Read every record that says something is wrong now. ``tools`` is the ``Toolbox``.

    ``about`` keeps one kind of thing: "are any doors reported faulty?" had an answer in the
    register of doors, and got the lift, the alarms and "no door is reported" (BUG-2137).
    """
    from orchestrator.services.agent import toolbox as tb

    now = tools._now()
    stamp = tools._to_local(now)[:16]
    ov = await fault_overview.collect(tools._sparql, tools.namespace, tools._events, now)
    orders = await tools.query_events("work order", stamp, stamp) if tools._events else {}
    incidents = await tools.query_records(_INCIDENTS, where={"status": "open"})
    if incidents.get("register") != _INCIDENTS:
        incidents = {}

    counts: Dict[str, Any] = {}
    out: Dict[str, Any] = {"status": tb.OK, "at": stamp, "counts": counts, "_series": ["events"]}
    every: List[Tuple[str, Dict[str, Any]]] = []  # each line, with the record it is from

    closed = await closures.between(tools, stamp, stamp)
    if closed:
        # "One closure is in force (no date given)" was told from a number that stood here.
        counts["closed_now"] = "; ".join(
            f"{c.get('closed')}, {c.get('from')} to {c.get('to') or 'no end recorded'}"
            for c in closures.shown(closed)
        )
        out["closed_now"] = closures.shown(closed)
    equipment = _equipment(tools, ov.outages.items, ov.assets.working)
    every += [("the outage log", line) for line in equipment]
    if equipment:
        counts["equipment_with_an_outage_not_closed"] = len(equipment)
        out["equipment_with_an_outage_not_closed"] = _first(equipment, _SHOW_EQUIPMENT)
        if any("but_the_status_records_say" in line for line in equipment):
            out["when_two_records_disagree"] = (
                "the log still holds the outage open and a later status calls the thing working: "
                "give both with their dates. Neither says that it was repaired, or when it will be"
            )
    if ov.assets.items:
        counts["assets_marked_out_of_service_or_degraded"] = len(ov.assets.items)
        marked = [
            {
                k: v
                for k, v in {
                    "what": a["what"],
                    "state": a["state"],
                    "why": a.get("reason", ""),
                    "as_of": _day(tools, a.get("since")),
                    _ALSO: a.get("also_called", ""),
                }.items()
                if v
            }
            for a in ov.assets.items
        ]
        every += [("the status records", line) for line in marked]
        out["assets_marked_out_of_service_or_degraded"] = _first(marked, _SHOW_EQUIPMENT)
    book, _classes = await tools._book()
    defects = _marked(book, tools._to_local(tools._now())[:10])
    if defects:
        counts["marked_defective_in_other_registers"] = len(defects)
        every += [("a register", line) for line in defects]
        out["marked_defective_in_other_registers"] = _first(defects, _SHOW_MARKED)
        if any("was_to_end_on" in line for line in defects[:_SHOW_MARKED]):
            out["when_the_end_date_has_passed"] = _OF_THE_DOUBTED
    if ov.alarms.items:
        counts["alarms_not_cleared"] = len(ov.alarms.items)
        by = Counter(str(a["priority"] or "no priority").lower() for a in ov.alarms.items)
        counts["alarms_by_priority"] = dict(by)
        alarms = [
            {
                "what": a["what"],
                "priority": str(a["priority"]).lower(),
                "since": _day(tools, a["since"]),
            }
            for a in ov.alarms.items
        ]
        every += [("the alarm log", line) for line in alarms]
        out["alarms_most_urgent_first"] = _first(alarms, _SHOW)
    if incidents.get("matched"):
        counts["incidents_open"] = incidents["matched"]
        rows = [
            {name: row[field] for field, name in _OF_AN_INCIDENT if row.get(field)}
            for row in incidents.get("rows") or []
        ]
        every += [("the incident register", line) for line in rows]
        out["incidents_open"] = _first(rows, _SHOW, incidents["matched"])
    still = orders.get("not_finished_now_whenever_it_began") or {}
    if still.get("in_all"):
        counts["work_orders_not_finished"] = still["in_all"]
        if orders.get("unfinished_by_priority"):
            counts["work_orders_by_priority"] = orders["unfinished_by_priority"]
        out["work_orders_most_urgent"] = [
            {k: r[k] for k in ("place", "start", "priority", "trade", "issue", "asset") if r.get(k)}
            for r in (orders.get("most_urgent_unfinished") or [])[:_SHOW]
        ]
    flat = [one["uuid"] for one in ov.sensors.items]
    quiet, again = await asyncio.gather(
        silent.look(tools, limit_s=6.0), silent.moving_again(tools, flat, limit_s=6.0)
    )
    if set(flat) - again:
        counts["sensors_sending_one_unchanging_value"] = len(set(flat) - again)
    if quiet.stopped:
        counts["sensors_that_stopped_sending"] = len(quiet.stopped)
    if quiet.stores_that_stopped:
        out.update(_stopped_as_one(tools, await tools._map(), quiet))

    unread = [s.name for s in ov.sources if not s.checked and not s.note]
    if unread:
        out["could_not_be_read"] = unread
    if not counts:
        if len(unread) == len(ov.sources):
            return {"status": tb.FAILED, "error": "none of the records could be read"}
        out["note"] = "no record that could be read says that anything is wrong now"
    named = []
    asked_in_words = getattr(tools, "question", "") or ""
    if not names_a_kind(about):
        named = _named_in(asked_in_words, every)
    if named:
        # "Are any doors faulty?": the door was the thirteenth of the lines, and twelve are shown.
        first = {"status": out["status"], "at": stamp, "named_in_the_question": named[:_SHOW_ABOUT]}
        if _apart(named[:_SHOW_ABOUT])[1]:
            first["when_the_end_date_has_passed"] = _OF_THE_DOUBTED
        out = {**first, **out}
    floor = cat.floor_number(about)
    asked = [floor] if floor is not None else []
    if floor is None and upstairs.said(about):
        asked = await upstairs.floors(tools)
    if asked:
        rooms = await _by_room(tools)
        there = []
        for one in asked:
            there += [x for x in _on_floor(one, every, rooms) if x not in there]
        kind = by_meaning.stems(about) - _NO_KIND - _NO_FLOOR
        kind = {w for w in kind if not w.isdigit()}
        if kind:  # "doors on floor 3"
            of_it = _of_that_kind(" ".join(kind), there)
            there = [(line.pop("from"), line) for line in of_it]
        n, jobs = 0, []
        for one in asked if not kind else ():
            more, urgent = await _jobs_there(tools, stamp, one)
            n, jobs = n + more, [*jobs, *urgent][:_SHOW]
        got = _narrowed(about, out, there, all_of_them=True, question=asked_in_words)
        if n:
            got["status"] = tb.OK
            got["work_orders_not_finished_there"] = n
            got["work_orders_most_urgent_there"] = jobs
        if floor is None:
            got["read_as"] = "the floors above the ground floor: " + ", ".join(map(str, asked))
        return got
    if names_a_kind(about):
        every += [("the work orders", line) for line in await _jobs_by_issue(tools, stamp)]
        return _narrowed(about, out, every, question=asked_in_words)
    return out


_NO_FLOOR = by_meaning.stems(
    "floor level storey ground first second third fourth fifth sixth seventh eighth ninth tenth "
    "top basement upstairs upper above"
)


_ALARMS_RE = re.compile(r"\b(?:alarms?|alerts?|warnings?)\b", re.IGNORECASE)


def _narrowed(
    about: str,
    out: Dict[str, Any],
    every: List[Tuple[str, Dict[str, Any]]],
    all_of_them: bool = False,
    question: str = "",
) -> Dict[str, Any]:
    """The overview of one kind of thing; what else is wrong stays as counts.

    ``all_of_them``: the lines were chosen already.
    """
    from orchestrator.services.agent import toolbox as tb

    fits = (
        [{"from": k, **line} for k, line in every] if all_of_them else _of_that_kind(about, every)
    )
    kept = {k: out[k] for k in ("at", "_series", "could_not_be_read") if k in out}
    # A holiday is no fault of the thing asked about: "any fire alarms open?" began with it.
    elsewhere = {k: v for k, v in out["counts"].items() if k != "closed_now"}
    if _ALARMS_RE.search(question):
        # Two open alarms stood fifth and sixth of fourteen lines, and the answer was that none is.
        fits = sorted(fits, key=lambda x: x.get("from") != "the alarm log")
        alarms = sum(x.get("from") == "the alarm log" for x in fits)
        kept["open_in_the_alarm_log"] = alarms
        if alarms:
            kept["read_first"] = (
                "what is 'from the alarm log' is an alarm that is open now; the other lines are "
                "defects and states written in registers, and no alarms: keep the two apart"
            )
    read = (
        "the outage and alarm logs, the asset status, the incidents, the work orders and the state"
    )
    if not fits:
        return {
            "status": tb.NOTHING_MATCHED,
            **kept,
            "asked_about": about,
            "note": f"nothing that names '{about}' is marked as wrong in {read} column of every "
            "register. A sensor's own faults are under about='sensors'",
            "wrong_elsewhere_in_the_building": elsewhere,
        }
    sure, doubted = _apart(fits)
    now: Dict[str, Any] = {"wrong_now": _first(sure, _SHOW_ABOUT)}
    if doubted:
        now = {
            **(now if sure else {"wrong_now": "nothing that no other record speaks against"}),
            "recorded_earlier_and_may_be_over": _first(doubted, _SHOW_ABOUT),
            "about_what_may_be_over": _OF_THE_DOUBTED,
        }
    return {
        "status": tb.OK,
        **kept,
        "asked_about": about,
        **now,
        "how_it_is_known": f"from {read} column of every register, each as last recorded",
        "wrong_in_the_whole_building": elsewhere,
    }
