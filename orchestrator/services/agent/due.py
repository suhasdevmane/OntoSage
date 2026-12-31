# -*- coding: utf-8 -*-
"""What is to be done and by when, over every register that holds a due date.

"What needs doing this week?" has no register of its own: the fire equipment, the risk
assessments, the servicing, the cleaning and the stock each hold the dates of their own work.
Asked of a model it became six lookups by dates those registers do not have, 100 seconds and no
answer (FEAT-1966). Which rows are waiting is a comparison of dates, so it is made here.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Dict, List, Sequence, Tuple

from orchestrator.services.agent import registers as reg

_SHOW_REGISTERS = 16
_SHOW_OVERDUE = 3
_SHOW_SOON = 12
#: Of one subject the rows are what is asked for: "what fire safety checks are overdue?" was given
#: three of 23 and the weekly alarm test was not among them (BUG-2358).
_SHOW_OVERDUE_OF_ONE = 25
#: Words that name no subject when another beside them does: a fire alarm's weekly test is one of
#: the "fire safety checks", and nothing in its row says safety or check.
_NO_SUBJECT_RE = re.compile(
    r"^(?:safet|check|test|inspect\w*|maintenanc\w*|servic\w*|equipment|asset|item|thing|work|task|job|"
    r"system|review|record)$"
)
_MOST_DAYS = 3660
#: So many more late rows than are shown in full are still named.
_NAME_THE_REST = 12
#: "What will need replacing?": a condition survey gives the years a thing has left, no date.
_YEARS_LEFT_RE = re.compile(r"remaining.*life|life.*(?:left|remaining)", re.IGNORECASE)
_WORN_OUT_DAYS = 180
_ALL_OF_IT_RE = re.compile(r"(?:equipment|plant|asset|thing|item|building|replac|renew)")
#: What people's safety hangs on. "Which of those should be dealt with first?" was answered with a
#: fan, due longest, past a dry riser: the rows say how late a thing is and not what it is for.
_FOR_SAFETY_RE = re.compile(
    r"\b(?:fire|smoke|sprinkler\w*|(?:dry|wet)\s+riser\w*|extinguisher\w*|hydrant\w*|evacuation|"
    r"emergency|escape|alarm\w*|defibrillator\w*|first\s+aid|refuge\w*|gas\s+(?:safety|leak|detect\w*)|"
    r"legionell\w*|asbestos|loler|lifting|lifts?|pressure\s+vessel\w*|electrical\s+(?:safety|install\w*|"
    r"test\w*|inspect\w*)|eicr|fall\s+arrest|fume\s+cupboard\w*|lev|exhaust\s+ventilation|"
    r"life\s+safety|statutory)\b",
    re.IGNORECASE,
)
_SHOW_FOR_SAFETY = 6
#: So many overdue things are named after an answer on what is still to come, the latest of them.
_SAID_WITH_IT = 4


def _worn_out(book: reg.Registers, until: str, wanted: Sequence[str] = ()) -> List[Dict[str, Any]]:
    """What a survey gives no more life than to a day: what it is, until when, and its note."""
    out = []
    # "Equipment" is all of it; "the emergency lights" are not the generator.
    named = [w for w in wanted if not _ALL_OF_IT_RE.match(w)]
    for name, rows in book.rows.items():
        for row in rows:
            key = next((k for k in row.fields if _YEARS_LEFT_RE.search(k)), "")
            surveyed = str(row.fields.get("effectiveFrom") or "")[:10]
            try:
                years = float(row.fields[key])
                last = date.fromisoformat(surveyed) + timedelta(days=round(365.25 * years))
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            about = not named or _is_about(named, " ".join(map(str, row.fields.values())))
            if last.isoformat() <= until and about:
                line = _line(row, last.isoformat())
                line["what"] = str(row.fields.get("coveredScope") or line["what"])
                line["expected_to_last_until"] = line.pop("due")
                line["years_left_when_surveyed"] = f"{years:g} (on {surveyed})"
                line["register"] = book.titles.get(name, name)
                note = str(row.fields.get("note") or "")
                out.append({**line, **({"note": note} if note else {})})
    return sorted(out, key=lambda x: x["expected_to_last_until"])


def _runs_out(row: reg.Record) -> Tuple[str, str]:
    """(field, day) for a row that gives an interval and its last date instead of a due date."""
    for key, value in reg.interval_ends(row.fields).items():
        return key, str(value)[:10]
    return "", ""


def _is_about(asked: List[str], text: str) -> bool:
    """Whether a text has every word asked for; "pumps" is in "Chiller Pump 1"."""
    said = reg.plain(text)
    return all(word in said for word in asked)


def _for_safety(title: str, row: reg.Record) -> bool:
    """Whether people's safety hangs on it, by the register's name or by what the row says it is."""
    said = [title, row.label, *(reg._what_it_is_of(row) or {}).values()]
    said += [row.fields.get(k) for k in ("coveredScope", "taskScope", "hazard")]
    return bool(_FOR_SAFETY_RE.search(" ; ".join(str(x) for x in said if x)))


def _line(row: reg.Record, day: str) -> Dict[str, str]:
    name = row.label or str(row.fields.get("coveredScope") or row.fields.get("locationText") or "")
    where = str(row.fields.get("locationText") or "")
    # "RA-31, due 4 October" tells a safety officer nothing of what is to be assessed.
    of = reg._what_it_is_of(row).get("what", "")
    line = {"what": of or name or row.id, "due": day}
    if line["what"] != row.id:
        line["id"] = row.id
    if where and where != name:
        line["where"] = where
    return line


def _text_of(row: reg.Record) -> str:
    """What a row says, and the names of what it answers with yes.

    A boiler service marked "is statutory: true" was not among what is statutory: the word stands
    in the name of the field and not in the row (31 December 2026).
    """
    said = [str(v) for v in row.shown().values()]
    marks = [k for k, v in row.fields.items() if str(v).strip().lower() in ("true", "yes")]
    return " ".join(said + [re.sub(r"(?<=[a-z])(?=[A-Z])", " ", k) for k in marks])


async def beside_a_mark(tools: Any) -> Dict[str, Any]:
    """How much is overdue by its date, to stand beside the rows a register MARKS as overdue.

    "Which assets are overdue for maintenance?" was answered with the two rows whose status says
    so, of 197 whose day had passed (BUG-959).
    """
    every = await look(tools, 0)
    late = {line["register"]: line["overdue"] for line in every.get("registers") or []}
    if not any(late.values()):
        return {}
    return {
        "overdue_by_their_dates": {k: n for k, n in late.items() if n},
        "read_first": "the rows here are only those somebody marked as overdue. These registers "
        "hold more whose date has passed: name the ones the question is about with their numbers "
        "(what_is_due lists them, with 'about' for one subject)",
    }


#: "All the fire doors" matched none of the four that "fire doors" does (BUG-2449).
_HOW_MANY_OF_IT_RE = re.compile(
    r"^\s*(?:(?:all|each|every|any|both|some|of|the|our|your|this|that|these|those)\s+)+",
    re.IGNORECASE,
)


def _in_words(day: str) -> str:
    on = date.fromisoformat(day)
    return f"{on.day} {on:%B %Y}"


async def look(tools: Any, days_ahead: Any = 7, about: str = "") -> Dict[str, Any]:
    """The rows past their due date and those due in the next days, register by register."""
    from orchestrator.services.agent import toolbox as tb

    try:
        days = max(0, min(_MOST_DAYS, int(float(days_ahead or 7))))
    except (TypeError, ValueError):
        return {"status": tb.BAD_ARGUMENTS, "error": "days_ahead is a number of days"}
    book, _classes = await tools._book()
    stamp = tools._to_local(tools._now())[:16]
    today = stamp[:10]
    until = (date.fromisoformat(today) + timedelta(days=days)).isoformat()
    about = _HOW_MANY_OF_IT_RE.sub("", str(about or ""))
    wanted = [re.sub(r"(?<=\w{3})(?:ies|es|s|y)$", "", w) for w in reg.plain(about).split()]
    wanted = [w for w in wanted if not _NO_SUBJECT_RE.match(w)] or wanted
    most = _SHOW_OVERDUE_OF_ONE if wanted else _SHOW_OVERDUE
    lines: List[Dict[str, Any]] = []
    soon: List[Dict[str, str]] = []
    safety: List[Dict[str, str]] = []
    held: List[str] = []
    of_other_things = 0
    for name in sorted(book.rows):
        title = book.titles.get(name, name)
        rows = book.rows[name]
        dated = [(r, *(book.due_of(r) or _runs_out(r))) for r in rows]
        dated = [(r, day) for r, _key, day in dated if day]
        if not dated:
            continue
        held.append(title)
        if wanted and not _is_about(wanted, title):
            every = sum(1 for r, day in dated if day < today and book.waiting(r, day))
            dated = [(r, day) for r, day in dated if _is_about(wanted, _text_of(r))]
            of_other_things += every - sum(
                1 for r, day in dated if day < today and book.waiting(r, day)
            )
        late = sorted(
            ((r, day) for r, day in dated if day < today and book.waiting(r, day)),
            key=lambda x: x[1],
        )
        ahead = [(r, day) for r, day in dated if today <= day <= until and book.waiting(r, day)]
        if not late and not ahead:
            continue
        safety += [{**_line(r, d), "register": title} for r, d in late if _for_safety(title, r)]
        line: Dict[str, Any] = {"register": title, "overdue": len(late), "due_soon": len(ahead)}
        if late:
            line["longest_overdue"] = [_line(r, day) for r, day in late[:most]]
            if len(late) > most:
                if len(late) - most <= _NAME_THE_REST:
                    rest = (_line(r, day) for r, day in late[most:])
                    line["overdue_as_well"] = [f"{x['what']} (due {x['due']})" for x in rest]
                else:
                    line["overdue_not_listed"] = len(late) - most
        lines.append(line)
        soon += [{**_line(r, day), "register": title} for r, day in ahead]
    base: Dict[str, Any] = {"at": stamp, "due_soon_means": f"due from {today} to {until}"}
    if not held:
        return {**base, "status": tb.NOTHING_MATCHED, "note": "no register here holds a due date"}
    result: Dict[str, Any] = {
        **base,
        "status": tb.OK if lines else tb.NOTHING_MATCHED,
        "overdue_in_all": sum(line["overdue"] for line in lines),
        "due_soon_in_all": len(soon),
    }
    if of_other_things:
        # "What else is late?", looked up for fire alone: "there are two overdue items".
        result["counts_only"] = f"what is about '{about}'"
        result["overdue_about_other_things"] = of_other_things
    if soon:
        soon.sort(key=lambda x: x["due"])
        result["due_soon"] = soon[:_SHOW_SOON]
        if len(soon) > _SHOW_SOON:
            result["due_soon_not_listed"] = len(soon) - _SHOW_SOON
    if lines:
        late_ones = [
            {**x, "register": line["register"]}
            for line in lines
            for x in line.get("longest_overdue") or []
        ]
        if len(late_ones) > 1:
            # A door check of July was called the longest overdue, with a test of May beside it.
            result["the_longest_overdue_of_all"] = min(late_ones, key=lambda x: x["due"])
        if safety and len(late_ones) > 1:
            safety.sort(key=lambda x: x["due"])
            result["overdue_and_peoples_safety_hangs_on_it"] = {
                "in_all": len(safety),
                "longest_overdue_first": safety[:_SHOW_FOR_SAFETY],
                "if_asked_what_to_do_first": "name these before the rest, and say that this is why",
            }
        lines.sort(key=lambda line: (-line["due_soon"], -line["overdue"], line["register"]))
        result["registers"] = lines[:_SHOW_REGISTERS]
        result["read_this"] = (
            "overdue means that the date has passed and the register records nothing as done "
            "since. Say how many there are, name what is due soon first, then the registers "
            "with the most overdue; say that the register may not have been kept up"
        )
        if wanted:
            result["read_this"] = (
                "overdue means that the date has passed and the register records nothing as done "
                "since. Say how many there are in all, then name those that bear on the question "
                "from every register listed, each with the day it was due"
                + ("; then name those in due_soon, which are still to come" if soon else "")
            )
        if soon and late_ones:
            # "What needs a statutory inspection in January?" got the one due in January, and not
            # the examination of the lift that was two weeks late (30 December 2026).
            result["what_is_overdue_needs_it_too"] = (
                "it is still to be done, whatever month was asked about: name it beside what is "
                "due then, and call it overdue"
            )
            if wanted:
                some = sorted(late_ones, key=lambda x: x["due"])[-_SAID_WITH_IT:]
                rest = result["overdue_in_all"] - len(some)
                result["_goes_with"] = {
                    "unless": r"(?i)\boverdue\b|\bpast (?:its|their) (?:due )?dates?\b",
                    "text": "Overdue already, and still to be done: "
                    + "; ".join(f"{x['what']} (due {_in_words(x['due'])})" for x in some)
                    + (f"; and {rest} more." if rest > 0 else "."),
                }
    else:
        result["note"] = f"nothing is overdue or due by {until} in: {', '.join(held)}"
    worn = _worn_out(book, until, wanted) if days >= _WORN_OUT_DAYS else []
    if worn:
        first = {"status": tb.OK, "will_need_replacing": worn[:_SHOW_SOON]}
        result = {**first, **{k: v for k, v in result.items() if k != "status"}}
    if not wanted and tools._events is not None:
        orders = await tools.query_events("work order", stamp, stamp)
        still = orders.get("not_finished_now_whenever_it_began") or {}
        if still.get("in_all"):
            result["status"] = tb.OK
            result["_series"] = ["events"]
            result["work_orders_not_finished"] = still["in_all"]
            if orders.get("unfinished_by_priority"):
                result["work_orders_by_priority"] = orders["unfinished_by_priority"]
            result["work_orders_most_urgent"] = [
                {k: r[k] for k in ("place", "start", "priority", "trade", "issue") if r.get(k)}
                for r in (orders.get("most_urgent_unfinished") or [])[:5]
            ]
    return result
