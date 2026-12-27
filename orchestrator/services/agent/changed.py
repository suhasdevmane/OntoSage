# -*- coding: utf-8 -*-
"""What the building's records say has changed since a day: begun, ended, raised, fallen due.

"What changed since last Friday?" is how a person comes back to a building, and no lookup took a
moment and gave what is different since (FEAT-1972). Each log and register holds its own dates;
they are read together here. Readings are not compared: that is ``compare``.
"""

from __future__ import annotations

from typing import Any, Dict, List

from orchestrator.services import fault_overview
from orchestrator.services.agent import closures
from orchestrator.services.agent import registers as reg

_SHOW = 6
#: Registers larger than this are timetables: their rows are dated every day of the year.
_MOST_ROWS = 300
_OUTAGE = ("asset", "place", "start", "end", "status", "reason")
_ORDER = ("place", "start", "status", "priority", "trade", "issue")


def _of(row: Dict[str, Any], fields: Any) -> Dict[str, Any]:
    return {k: row[k] for k in fields if row.get(k)}


async def look(tools: Any, since: str, until: str = "") -> Dict[str, Any]:
    """Every record that begins, ends or falls due between two moments."""
    from orchestrator.services.agent import toolbox as tb

    now = tools._now()
    window = tools._window(since, until or tools._to_local(now)[:16], moment="from")
    if isinstance(window, dict):
        return window
    first, last = (tools._to_local(t)[:16] for t in window)
    out: Dict[str, Any] = {"status": tb.OK, "from": first, "to": last, "_series": ["events"]}
    counts: Dict[str, int] = {}

    def note(name: str, rows: List[Any], in_all: int = 0) -> None:
        in_all = max(in_all, len(rows))
        if in_all:
            counts[name] = in_all
            more = in_all - min(_SHOW, len(rows))
            out[name] = [*rows[:_SHOW], *([f"and {more} more, not listed here"] if more else [])]

    for c in await closures.between(tools, first, last):
        began, over = first <= c["from"], c["to"] <= last
        name = "closures_that_began" if began else "closures_that_ended" if over else ""
        if name:
            note(
                name, [*(r for r in out.get(name, []) if isinstance(r, dict)), *closures.shown([c])]
            )
    if tools._events is not None:
        outages = await tools.query_events("outage", first, last)
        rows = [r for r in outages.get("rows") or [] if isinstance(r, dict)]
        note("equipment_outages_that_began", [_of(r, _OUTAGE) for r in rows],
             int(outages.get("started_in_the_period") or 0))  # fmt: skip
        orders = await tools.query_events("work order", first, last)
        rows = [r for r in orders.get("rows") or [] if isinstance(r, dict)]
        note("work_orders_raised", [_of(r, _ORDER) for r in rows],
             int(orders.get("started_in_the_period") or 0))  # fmt: skip
        if orders.get("by_status"):
            out["work_orders_raised_by_status"] = orders["by_status"]
        seen = await fault_overview.collect(tools._sparql, tools.namespace, tools._events, now)
        raised = [
            {"what": a["what"], "priority": str(a["priority"]).lower(), "since": at}
            for a in seen.alarms.items
            for at in [tools._to_local(a["since"])[:16] if a.get("since") else ""]
            if first <= at <= last
        ]
        note("alarms_raised_and_not_cleared", raised)
    book, _classes = await tools._book()
    dated: List[Dict[str, Any]] = []
    due: List[Dict[str, Any]] = []
    for name, rows in sorted(book.rows.items()):
        if name == closures.REGISTER or len(rows) > _MOST_ROWS:
            continue
        title = book.titles.get(name, name)
        for r in rows:
            waits = book.due_of(r)
            for key, value in sorted(r.fields.items()):
                at = (reg.as_date(value) or "").replace("T", " ")
                if not at or key in reg._FILING or not first[: len(at)] <= at[:16] <= last:
                    continue
                line = {"register": title, "what": r.label or r.id, key: at[:16]}
                if waits and key == waits[0]:
                    if book.waiting(r, waits[1]):
                        due.append(line)
                else:
                    dated.append(line)
                    break
    note("records_dated_in_this_period", dated)
    note("fell_due_with_nothing_recorded_as_done", due)
    if not counts:
        return {
            **out,
            "status": tb.NOTHING_MATCHED,
            "note": "no log or register holds anything that began, ended or fell due in this "
            "period; readings were not compared",
        }
    out["counts"] = counts
    out["read_this"] = (
        "say what matters to a person coming back first: closures, lifts and other equipment, "
        "high priority work, then the counts of the rest. Readings were not compared here"
    )
    return out
