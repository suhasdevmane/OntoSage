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
_MOST_DAYS = 3660
#: "What will need replacing?": a condition survey gives the years a thing has left, no date.
_YEARS_LEFT_RE = re.compile(r"remaining.*life|life.*(?:left|remaining)", re.IGNORECASE)
_WORN_OUT_DAYS = 180
_ALL_OF_IT_RE = re.compile(r"(?:equipment|plant|asset|thing|item|building|replac|renew)")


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


def _line(row: reg.Record, day: str) -> Dict[str, str]:
    name = row.label or str(row.fields.get("coveredScope") or row.fields.get("locationText") or "")
    where = str(row.fields.get("locationText") or "")
    line = {"what": name or row.id, "due": day}
    if name and name != row.id:
        line["id"] = row.id
    if where and where != name:
        line["where"] = where
    return line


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
    wanted = [re.sub(r"(?<=\w{3})(?:ies|es|s|y)$", "", w) for w in reg.plain(about).split()]
    lines: List[Dict[str, Any]] = []
    soon: List[Dict[str, str]] = []
    held: List[str] = []
    for name in sorted(book.rows):
        title = book.titles.get(name, name)
        rows = book.rows[name]
        dated = [(r, *(book.due_of(r) or _runs_out(r))) for r in rows]
        dated = [(r, day) for r, _key, day in dated if day]
        if not dated:
            continue
        held.append(title)
        if wanted and not _is_about(wanted, title):
            dated = [
                (r, day) for r, day in dated if _is_about(wanted, " ".join(r.shown().values()))
            ]
        late = sorted(
            ((r, day) for r, day in dated if day < today and book.waiting(r, day)),
            key=lambda x: x[1],
        )
        ahead = [(r, day) for r, day in dated if today <= day <= until and book.waiting(r, day)]
        if not late and not ahead:
            continue
        line: Dict[str, Any] = {"register": title, "overdue": len(late), "due_soon": len(ahead)}
        if late:
            line["longest_overdue"] = [_line(r, day) for r, day in late[:_SHOW_OVERDUE]]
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
    if soon:
        soon.sort(key=lambda x: x["due"])
        result["due_soon"] = soon[:_SHOW_SOON]
        if len(soon) > _SHOW_SOON:
            result["due_soon_not_listed"] = len(soon) - _SHOW_SOON
    if lines:
        lines.sort(key=lambda line: (-line["due_soon"], -line["overdue"], line["register"]))
        result["registers"] = lines[:_SHOW_REGISTERS]
        result["read_this"] = (
            "overdue means that the date has passed and the register records nothing as done "
            "since. Say how many there are, name what is due soon first, then the registers "
            "with the most overdue; say that the register may not have been kept up"
        )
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
