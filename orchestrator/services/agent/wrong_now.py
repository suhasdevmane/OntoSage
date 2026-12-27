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

import re
from collections import Counter
from typing import Any, Dict, List, Set, Tuple

from orchestrator.services import fault_overview
from orchestrator.services.agent import by_meaning
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import closures
from orchestrator.services.agent import registers as reg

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
    "faulty broken defect defects defective wrong service order reported status now today current"
)


def _marked(book: reg.Registers) -> List[Dict[str, str]]:
    """The rows of the registers whose own state says that the thing does not do its work."""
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
            lines.append({k: v for k, v in line.items() if v})
    lines.sort(key=lambda x: (not _SAFETY_RE.search(x["register"]), x["register"], x["what"]))
    return lines


def _of_that_kind(about: str, lines: List[Tuple[str, Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """The lines that name the kind of thing asked about, by every word of it or else by any."""
    wanted = by_meaning.stems(about) - _NO_KIND
    said = [
        (kind, line, by_meaning.stems(" ".join(map(str, line.values())))) for kind, line in lines
    ]
    for enough in (len(wanted), 1):
        fits = [{"from": k, **line} for k, line, words in said if len(wanted & words) >= enough]
        if fits and wanted:
            # A door before the lift whose door is at fault.
            return sorted(fits, key=lambda x: not wanted & by_meaning.stems(x.get("what")))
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
    return [{"from": k, **x} for k, x in lines if words & by_meaning.stems(x.get("what"))]


def _first(rows: List[Any], show: int, in_all: int = 0) -> List[Any]:
    """The first rows, and how many follow: the five shown were given as the number there are."""
    more = max(in_all, len(rows)) - min(show, len(rows))
    return [*rows[:show], *([f"and {more} more, not listed here"] if more > 0 else [])]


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


async def sensors(tools: Any) -> Dict[str, Any]:
    """The sensors whose own readings show a fault: where each is, what it measures, since when.

    "Which sensors can I not rely on?" had a count to go by and no names (FEAT-1939).
    """
    from orchestrator.services.agent import toolbox as tb

    now = tools._now()
    found = await fault_overview._sensor_faults(tools._events, now)
    if not found.checked:
        return {"status": tb.FAILED, "error": found.note or "the sensor fault log was not read"}
    held = await tools._map()
    lines, kinds, quantities = [], Counter(), Counter()
    for one in found.items:
        point = held.by_uuid.get(one["uuid"])
        places = [held.places[p] for p in (point.at if point else ()) if p in held.places]
        measures = sorted(held.quantities_of(point))[:1] if point else []
        line = {
            "place": places[0].said if places else "place not recorded",
            "measures": measures[0].replace("_", " ") if measures else "",
            "sensor": (point.label or point.local) if point else one["uuid"],
            "fault": one["what"],
            "since": _day(tools, fault_overview._parse_dt(str(one.get("since") or ""))),
        }
        kinds[one["what"]] += 1
        quantities[line["measures"] or "another quantity"] += 1
        lines.append({k: v for k, v in line.items() if v})
    out: Dict[str, Any] = {
        "status": tb.OK if lines else tb.NOTHING_MATCHED,
        "at": tools._to_local(now)[:16],
        "_series": ["events"],
        "sensors_with_a_fault_now": len(lines),
        "had_one_in_the_last_24_hours_and_no_longer_do": found.over,
        "readings_last_checked_for_this": tools._to_local(found.as_of)[:16],
        "of_them_stopped_sending": kinds.get("stopped reporting", 0),
        "of_them_still_sending_one_unchanging_value": kinds.get("stuck on one value", 0),
        "sensors_in_the_building_with_stored_readings": len(held.by_uuid),
        "how_it_is_known": "from the stored readings alone: the same value for hours, or none. "
        "Nobody has tested the instruments, and a wrong value that keeps changing is not seen. A "
        "check of the instrument, and readings that move again, would settle it",
    }
    out = {k: v for k, v in out.items() if v != ""}
    if lines:
        out.update(by_fault=dict(kinds), by_quantity=dict(quantities.most_common()))
        out["sensors"] = _first(
            sorted(lines, key=lambda x: (x["place"], x["fault"])), _SHOW_SENSORS
        )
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
        counts["closures_in_force"] = len(closed)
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
                }.items()
                if v
            }
            for a in ov.assets.items
        ]
        every += [("the status records", line) for line in marked]
        out["assets_marked_out_of_service_or_degraded"] = _first(marked, _SHOW_EQUIPMENT)
    book, _classes = await tools._book()
    defects = _marked(book)
    if defects:
        counts["marked_defective_in_other_registers"] = len(defects)
        every += [("a register", line) for line in defects]
        out["marked_defective_in_other_registers"] = _first(defects, _SHOW_MARKED)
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
    if ov.sensors.items:
        counts["sensors_stuck_or_silent_now"] = len(ov.sensors.items)

    unread = [s.name for s in ov.sources if not s.checked and not s.note]
    if unread:
        out["could_not_be_read"] = unread
    if not counts:
        if len(unread) == len(ov.sources):
            return {"status": tb.FAILED, "error": "none of the records could be read"}
        out["note"] = "no record that could be read says that anything is wrong now"
    named = []
    if not names_a_kind(about):
        named = _named_in(getattr(tools, "question", "") or "", every)
    if named:
        # "Are any doors faulty?": the door was the thirteenth of the lines, and twelve are shown.
        first = {"status": out["status"], "at": stamp, "named_in_the_question": named[:_SHOW_ABOUT]}
        out = {**first, **out}
    floor = cat.floor_number(about)
    if floor is not None:
        there = _on_floor(floor, every, await _by_room(tools))
        kind = by_meaning.stems(about) - _NO_KIND - _NO_FLOOR
        kind = {w for w in kind if not w.isdigit()}
        if kind:  # "doors on floor 3"
            of_it = _of_that_kind(" ".join(kind), there)
            there = [(line.pop("from"), line) for line in of_it]
        n, jobs = await _jobs_there(tools, stamp, floor) if not kind else (0, [])
        got = _narrowed(about, out, there, all_of_them=True)
        if n:
            got["status"] = tb.OK
            got["work_orders_not_finished_there"] = n
            got["work_orders_most_urgent_there"] = jobs
        return got
    if names_a_kind(about):
        every += [("the work orders", line) for line in await _jobs_by_issue(tools, stamp)]
        return _narrowed(about, out, every)
    return out


_NO_FLOOR = by_meaning.stems(
    "floor level storey ground first second third fourth fifth sixth seventh eighth ninth tenth "
    "top basement"
)


def _narrowed(
    about: str,
    out: Dict[str, Any],
    every: List[Tuple[str, Dict[str, Any]]],
    all_of_them: bool = False,
) -> Dict[str, Any]:
    """The overview of one kind of thing; what else is wrong stays as counts.

    ``all_of_them``: the lines were chosen already.
    """
    from orchestrator.services.agent import toolbox as tb

    fits = (
        [{"from": k, **line} for k, line in every] if all_of_them else _of_that_kind(about, every)
    )
    kept = {k: out[k] for k in ("at", "_series", "could_not_be_read") if k in out}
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
            "wrong_elsewhere_in_the_building": out["counts"],
        }
    return {
        "status": tb.OK,
        **kept,
        "asked_about": about,
        "wrong_now": _first(fits, _SHOW_ABOUT),
        "how_it_is_known": f"from {read} column of every register, each as last recorded",
        "wrong_in_the_whole_building": out["counts"],
    }
