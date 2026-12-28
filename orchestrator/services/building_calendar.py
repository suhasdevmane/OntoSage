# -*- coding: utf-8 -*-
"""The building's opening hours and closures, written out for the program that generates readings.

The development publisher drew its head counts from the time of day alone, so at noon on 28
December it reported about 1,500 people in a building its own register calls closed until 4
January (CAVEAT-2518). The publisher holds no graph client on purpose: it is given files made from
the graph, as its map of points is. This makes the one that says when nobody is there,
``<building_id>_calendar.json`` beside the building's other files.

The graph stays the only place a closure or an opening time is recorded. Nothing here names a
building, and one that records neither hours nor closures gets a calendar that never says shut,
which is how the publisher behaved before.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from shared.config import settings
from shared.utils import get_logger

from .agent import opening

logger = get_logger(__name__)

_REPO = Path(__file__).resolve().parents[2]

#: Closures of the whole building. A closed floor or room is not the building's calendar.
_CLOSURES = """PREFIX brick: <https://brickschema.org/schema/Brick#>
PREFIX rec: <https://w3id.org/rec#>
PREFIX ontosage: <http://ontosage.org/capabilities#>
SELECT DISTINCT ?from ?to WHERE {
  ?c a ontosage:ClosurePeriod ; ontosage:startedAt ?from ; ontosage:endedAt ?to .
  OPTIONAL { ?c ontosage:appliesTo ?of }
  FILTER(!BOUND(?of) || EXISTS { VALUES ?kind { brick:Building rec:Building } ?of a ?kind })
} LIMIT 500"""

_MOMENT_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d")


def week_of(text: str) -> Optional[opening.Week]:
    """The normal week in a record of opening hours, or None when it is not surely understood.

    A manager's record often says more after the hours themselves ("The building may close later
    during exams"), which the reader rightly refuses to pass over. The first sentence is then read
    on its own, without the heading it may open with.
    """
    whole = opening.read(text)
    if whole is not None:
        return whole
    first = re.split(r"\.(?=\s|$)|\n", str(text or "").strip(), maxsplit=1)[0]
    return opening.read(re.sub(r"^[^\d:]*:\s+", "", first))


def calendar_of(hours: str, closures: List[Dict[str, str]], timezone: str) -> Dict[str, Any]:
    """What the publisher is told. Times are the building's own; minutes are from midnight."""
    week = week_of(hours) if hours else None
    kept = {
        (c["from"][:16], c["to"][:16])
        for c in closures
        if _MOMENT_RE.match(c.get("from", "")) and _MOMENT_RE.match(c.get("to", ""))
    }
    return {
        "timezone": timezone,
        "hours": {str(d): [list(s) for s in week[d]] for d in range(7)} if week else None,
        "closures": [{"from": a, "to": b} for a, b in sorted(kept) if a < b],
    }


def write(calendar: Dict[str, Any], out: Path) -> bool:
    """Write the calendar when it says something new. Never in place: half a file feeds nothing."""
    try:
        if json.loads(out.read_text(encoding="utf-8")) == calendar:
            return False
    except (OSError, ValueError):
        pass
    fd, tmp = tempfile.mkstemp(dir=str(out.parent), suffix=".json")
    os.close(fd)
    Path(tmp).write_text(json.dumps(calendar, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)  # the publisher reads it as another user
    os.replace(tmp, out)
    return True


def _select(query: str) -> Dict[str, Any]:
    from .publisher_map import _endpoint

    request = urllib.request.Request(
        _endpoint(),
        data=query.encode("utf-8"),
        headers={
            "Content-Type": "application/sparql-query",
            "Accept": "application/sparql-results+json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as reply:  # nosec B310 - our own graph
        return json.load(reply)


async def refresh_calendar(building_id: str, namespace: str) -> Dict[str, Any]:
    """Make the active building's calendar from its graph. Says what it holds and if it is new."""

    async def run(query: str) -> Dict[str, Any]:
        return await asyncio.get_event_loop().run_in_executor(None, _select, query)

    hours = await opening.Hours.load(run, namespace)
    rows = (await run(_CLOSURES))["results"]["bindings"]
    closures = [{k: r[k]["value"] for k in ("from", "to") if k in r} for r in rows]
    calendar = calendar_of(hours.text, closures, settings.BUILDING_TIMEZONE)
    written = write(calendar, _REPO / "input" / f"{building_id}_calendar.json")
    return {
        "hours": calendar["hours"] is not None,
        "closures": len(calendar["closures"]),
        "written": written,
    }
