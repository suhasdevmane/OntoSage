# -*- coding: utf-8 -*-
"""What the building's records say has changed since a day: begun, ended, raised, fallen due.

"What changed since last Friday?" is how a person comes back to a building, and no lookup took a
moment and gave what is different since (FEAT-1972). Each log and register holds its own dates;
they are read together here. Readings are not compared: that is ``compare``.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List

from orchestrator.services import fault_overview
from orchestrator.services.agent import closures
from orchestrator.services.agent import registers as reg

#: "What's getting worse?", "are there more than before?": the time before is asked for too.
_AGAINST_BEFORE_RE = re.compile(
    r"\b(?:worse|better|more|fewer|less|than|rising|falling|increas\w*|decreas\w*|improv\w*|trend\w*|"
    r"up|down|compared?)\b",
    re.IGNORECASE,
)
#: The states of a job that was raised and that nobody has taken.
_NOBODY_YET = frozenset({"open", "new", "raised", "reported", "unassigned", "to do"})
_SHOW = 6
#: Registers larger than this are timetables: their rows are dated every day of the year.
_MOST_ROWS = 300
_OUTAGE = ("asset", "place", "start", "end", "status", "reason")
_ORDER = ("place", "start", "status", "priority", "trade", "issue")


def _of(row: Dict[str, Any], fields: Any) -> Dict[str, Any]:
    return {k: row[k] for k in fields if row.get(k)}


async def _the_time_before(tools: Any, first: str, last: str) -> Dict[str, Any]:
    """How many of each kind the logs hold for as long a time before, or that they hold none.

    "90 work orders were raised, compared with none in the preceding four weeks": the logs held
    nothing at all of those weeks (BUG-2388).
    """
    begins, ends = (datetime.strptime(t, "%Y-%m-%d %H:%M") for t in (first, last))
    before = f"{begins - (ends - begins):%Y-%m-%d %H:%M}"
    until = f"{begins - timedelta(minutes=1):%Y-%m-%d %H:%M}"
    counts = {}
    for name, kind in (
        ("equipment_outages_that_began", "outage"),
        ("work_orders_raised", "work order"),
    ):
        got = await tools.query_events(kind, before, until)
        counts[name] = int(got.get("started_in_the_period") or 0)
    said: Dict[str, Any] = {"from": before, "to": until}
    if not any(counts.values()):
        # With the noughts beside it, it was "a sharp increase compared with none" all the same.
        said["not_recorded"] = (
            "the logs hold nothing for that time, which is a gap in what was recorded: whether "
            "there are more or fewer now cannot be told. Say no increase and no decrease"
        )
        return said
    return {**said, **counts}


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
            # "And 84 more" of 90 was told as the 84 of the four weeks before.
            left = f"{more} of these {in_all} are not listed here"
            out[name] = [*rows[:_SHOW], *([left] if more else [])]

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
        # "Which of those still needs somebody?": one that is assigned has somebody.
        waiting = [_of(r, _ORDER) for r in rows if str(r.get("status")).lower() in _NOBODY_YET]
        if waiting and len(rows) >= int(orders.get("started_in_the_period") or 0):
            out["work_orders_nobody_has_yet"] = waiting[:12]
        seen = await fault_overview.collect(tools._sparql, tools.namespace, tools._events, now)
        raised = [
            {"what": a["what"], "priority": str(a["priority"]).lower(), "since": at}
            for a in seen.alarms.items
            for at in [tools._to_local(a["since"])[:16] if a.get("since") else ""]
            if first <= at <= last
        ]
        note("alarms_raised_and_not_cleared", raised)
        if counts and _AGAINST_BEFORE_RE.search(str(tools.question or "")):
            out["in_as_long_a_time_before"] = await _the_time_before(tools, first, last)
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
