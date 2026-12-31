# -*- coding: utf-8 -*-
"""The building's records as SQL tables, for what no other lookup can put.

"What stock do I need to reorder?" was answered "nothing": the lookup filters a field by a value,
the question compares two fields of a row, and the filter that was made up for it matched nothing.
"What is the oldest open job?", "which rooms keep having the same fault?" and "what is still under
warranty that we pay to repair?" fail in the same way. A new argument for each would never end.

Here one SELECT may be written over every register, the logs and the rooms. The tables are copies
in memory, made from what the other lookups read, so nothing can be changed and nothing else of
the machine can be reached. What a model gets wrong in SQL is answered with what would put it
right: the columns a table has, and the values a column holds when it is compared with another.

Nothing here names a building, a register or a field.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
import time
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from shared.utils import get_logger

from . import catalogue as cat
from . import registers as reg
from . import suitable

logger = get_logger(__name__)

#: Rows of an answer; more than this nobody reads, and the model writes out what it is given.
_SHOWN = 40
#: Steps of the SQL machine before a query is stopped: about a second.
_STEPS = 20_000_000
#: How far back the logs are copied, how far ahead, and for how long the copy is used.
_LOG_BACK_DAYS, _LOG_AHEAD_DAYS, _LOG_KEPT_S = 400, 60, 600.0
_LOG_ROWS = 40_000
_VALUES_SHOWN = 14

_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TEXT_RE = re.compile(r"'((?:[^']|'')*)'")
#: ``status = 'closed'``, ``trade IN ('hvac', 'fabric')``: a column compared with words.
_COMPARED_RE = re.compile(
    r"(?:\b\w+\.)?[\"`\[]?(?P<col>[A-Za-z_]\w*)[\"`\]]?\s*\)?\s*(?:=|==|\bIN\s*\()\s*"
    r"(?P<vals>'(?:[^']|'')*'(?:\s*,\s*'(?:[^']|'')*')*)",
    re.IGNORECASE,
)
_ALLOWED = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, 33})
_NO_FUNCTION = frozenset({"load_extension", "readfile", "writefile", "edit"})
_FINISHED_RE = re.compile(r"^(?:done|closed|completed?|resolved|finished|cancel\w*)$", re.I)

#: Types every room has, or that say nothing about what it is for.
_NO_KIND = frozenset(
    {"Class", "Entity", "Location", "Space", "Room", "NamedIndividual", "Resource"}
)

Table = Tuple[List[str], List[Dict[str, Any]]]


def table_name(name: str) -> str:
    """ "StockItem" -> "stock_item", as SQL names are written."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", str(name or ""))
    return re.sub(r"\W+", "_", spaced).strip("_").lower()


def log_name(kind: str) -> str:
    """ "work order" -> "work_order_log", "arrivals" -> "arrivals_log"."""
    return f"{table_name(kind)}_log"


def by_title(book: reg.Registers) -> Dict[str, str]:
    """A register's title as a table's name -> its table: "Asset status record" is asset_status."""
    out = {table_name(title): table_name(name) for name, title in book.titles.items()}
    return {title: name for title, name in out.items() if name and title != name}


def _columns(rows: Iterable[Dict[str, Any]], first: Sequence[str]) -> List[str]:
    keys = Counter(k for r in rows for k in r)
    return [k for k in first if k in keys] + sorted(k for k in keys if k not in first)


def _numbers(cols: Sequence[str], rows: Sequence[Dict[str, Any]]) -> Set[str]:
    """The columns that hold numbers only."""
    out = set()
    for col in cols:
        held = [r[col] for r in rows if r.get(col) not in (None, "")]
        if held and all(
            isinstance(v, (int, float)) or _NUMBER_RE.match(str(v).strip()) for v in held
        ):
            out.add(col)
    return out


def of_registers(book: reg.Registers) -> Dict[str, Table]:
    """One table for each register, with the fields of its rows as the other lookups name them."""
    out: Dict[str, Table] = {}
    for name, records in book.rows.items():
        rows = []
        for r in records:
            row = {"id": r.id, "name": r.called}
            row.update(
                {
                    k: v
                    for k, v in r.fields.items()
                    if k not in ("label", "recordId") and k not in reg._FILING
                }
            )
            rows.append(row)
        out[table_name(name)] = (_columns(rows, ("id", "name")), rows)
    return out


def _kind_of(place: cat.Place, common: Dict[str, int]) -> Optional[str]:
    """What kind of room one is, in words. The type fewest rooms share says most."""
    kinds = [t for t in place.types if t not in _NO_KIND]
    kind = min(kinds, key=lambda t: (common.get(t, 0), t)) if kinds else ""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_", " ", kind) or None


def kinds_of(places: Sequence[cat.Place]) -> Dict[str, int]:
    """How many there are of each kind of room, the commonest first."""
    common = Counter(t for p in places for t in p.types)
    held = Counter(_kind_of(p, common) or "of no kind recorded" for p in places)
    return dict(held.most_common())


_FT2_IN_M2 = 0.09290304


def in_feet(book: cat.Catalogue) -> bool:
    """Whether the building's model writes its rooms' areas in square feet."""
    said = [book.area_said.get(p.iri, "") for p in book.places.values() if p.kind == "room"]
    feet = sum(s.endswith("ft\u00b2") for s in said)
    return bool(feet) and feet * 2 >= sum(1 for s in said if s)


#: A size the question's own limit is set against stays in the unit the query was written for.
_AREA_COMPARED_RE = re.compile(r"\barea_m2\b\s*(?:[<>=!]|between\b|/|\*)", re.IGNORECASE)


def of_rooms(
    book: cat.Catalogue, capacities: Any, areas: Dict[str, float], feet: bool = False
) -> Table:
    """The rooms, with what is recorded of each: kind, floor, how many it holds, its area.

    ``feet``: a column of the areas in square feet besides, as the building's people say them.
    """
    declared = getattr(capacities, "declared", None) or {}
    common = Counter(t for p in book.places.values() if p.kind == "room" for t in p.types)
    rows = []
    for p in book.places.values():
        if p.kind != "room":
            continue
        held = declared.get(p.iri)
        settled = getattr(held, "value", None)
        numbers = list(getattr(held, "declarations", {}).values()) if held else []
        numbers = [settled] if settled is not None else numbers
        rows.append(
            {
                "room": p.said,
                "name": p.label or p.said,
                "kind": _kind_of(p, common),  # "Laboratory" and not "Space"
                "floor": p.floor,
                "holds_people": min(numbers) if numbers else None,
                "area_m2": areas.get(p.iri),
            }
        )
        if feet:
            size, stated = areas.get(p.iri), re.match(r"[\d,.]+", book.area_said.get(p.iri, ""))
            exact = float(stated.group(0).replace(",", "")) if stated else None
            rows[-1]["area_ft2"] = exact or (round(size / _FT2_IN_M2) if size else None)
    first = ("room", "name", "kind", "floor", "holds_people", "area_m2")
    first += ("area_ft2",) if feet else ()
    return list(first), rows


def _areas(building_id: str) -> Dict[str, float]:
    """The drawn area of each room that the floor plans tie to the building model."""
    try:
        from orchestrator.services.building_metrics import _default_area_provider
        from orchestrator.services.floor_plan_registry import get_floor_plan_registry

        plans = get_floor_plan_registry()
        out: Dict[str, float] = {}
        for floor, _area, _n in _default_area_provider(building_id):
            manifest = plans.load_manifest(building_id, floor)
            for space in getattr(manifest, "spaces", None) or []:
                iri, area = getattr(space, "ontology_iri", None), getattr(space, "area_m2", None)
                if iri and area:
                    out[str(iri)] = round(float(area), 1)
        return out
    except Exception as exc:  # a building without floor plans has rooms without an area
        logger.debug(f"[agent.tables] no areas: {type(exc).__name__}: {exc}")
        return {}


_LOGS_KEPT: Dict[Tuple[str, str], Tuple[float, Table]] = {}


async def _of_a_log(tools: Any, kind: str, event: str) -> Table:
    """A live log as a table, in local time, with the room, the floor and how long each took."""
    from orchestrator.services.datasource_registry import derive_point_uuid

    from .toolbox import _attrs_of

    key = (tools.building_id, event)
    held = _LOGS_KEPT.get(key)
    if held and time.monotonic() - held[0] < _LOG_KEPT_S:
        return held[1]
    now = tools._now()
    sql = tools._events.build_overlap_window(
        event,
        f"{now - timedelta(days=_LOG_BACK_DAYS):%Y-%m-%d %H:%M:%S}",
        f"{now + timedelta(days=_LOG_AHEAD_DAYS):%Y-%m-%d %H:%M:%S}",
        subject_uuids=None,
        limit=_LOG_ROWS,
    )
    res = await tools._events.execute_query(sql) if sql else None
    if res is None or not getattr(res, "success", False):
        raise LookupError(f"the log of {kind}s could not be read")
    book = await tools._map()
    at = {
        derive_point_uuid(tools.building_id, "evt_subject", p.local): p
        for p in book.places.values()
    }

    def one(r: Dict[str, Any]) -> Dict[str, Any]:
        started, ended = tools._to_local(r.get("start_dt")), tools._to_local(r.get("end_dt"))
        place = at.get(str(r.get("subject_uuid")))
        row = {
            "place": place.said if place else None,
            "floor": place.floor if place else None,
            "started": started or None,
            "ended": ended or None,
            "hours": _hours(started, ended),
            "status": str(r.get("status") or "") or None,
            "finished": int(bool(_FINISHED_RE.match(str(r.get("status") or "")))),
        }
        for k, v in _attrs_of(dict(r)).items():
            row[table_name(k)] = int(v) if isinstance(v, bool) else v
        return row

    # Twenty thousand bookings, two times each to put in local time: not on the server's thread.
    logged = list(getattr(res, "data", None) or [])
    loop = asyncio.get_running_loop()
    rows = await loop.run_in_executor(None, lambda: [one(r) for r in logged])
    first = ("place", "floor", "started", "ended", "hours", "status", "finished")
    table = (_columns(rows, first) or list(first), rows)
    _LOGS_KEPT[key] = (time.monotonic(), table)
    return table


def _hours(started: str, ended: str) -> Optional[float]:
    try:
        took = datetime.fromisoformat(str(ended)) - datetime.fromisoformat(str(started))
    except ValueError:
        return None
    return round(took.total_seconds() / 3600.0, 2)


def forget() -> None:
    """Drop the copies of the logs, after the graph or the logs were changed."""
    _LOGS_KEPT.clear()


def names(book: reg.Registers, kinds: Iterable[str]) -> List[str]:
    """Every table there is, for the model."""
    return sorted(table_name(n) for n in book.rows) + [log_name(k) for k in kinds] + ["rooms"]


def _load(tables: Dict[str, Table]) -> sqlite3.Connection:
    # Used from one worker thread and closed there; never shared.
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    for name, (cols, rows) in tables.items():
        numeric = _numbers(cols, rows)
        said = ", ".join(
            f'"{c}" {"NUMERIC" if c in numeric else "TEXT COLLATE NOCASE"}' for c in cols
        )
        con.execute(f'CREATE TABLE "{name}" ({said})')
        marks = ", ".join("?" for _ in cols)
        con.executemany(
            f'INSERT INTO "{name}" VALUES ({marks})',  # nosec B608 - our own names, bound values
            [[r.get(c) if r.get(c) != "" else None for c in cols] for r in rows],
        )
    con.commit()
    con.set_authorizer(
        lambda action, one, two, _db, _by: (
            sqlite3.SQLITE_OK
            if action in _ALLOWED and str(two or "").lower() not in _NO_FUNCTION
            else sqlite3.SQLITE_DENY
        )
    )
    con.set_progress_handler(lambda: 1, _STEPS)
    return con


def _run(tables: Dict[str, Table], sql: str) -> Tuple[List[str], List[Dict[str, Any]], int]:
    """(columns, the first rows, how many rows there are) of one SELECT."""
    con = _load(tables)
    try:
        got = con.execute(sql)
        cols = [d[0] for d in got.description or []]
        rows = [dict(zip(cols, tuple(r))) for r in got.fetchmany(2000)]
    finally:
        con.close()
    return cols, rows[:_SHOWN], len(rows)


_FIRST_FEW_RE = re.compile(
    r"\border\s+by\s+(?P<by>[\w.]+)(?P<rest>[^()]*?)\s+limit\s+(?P<n>\d{1,3})\s*$",
    re.IGNORECASE | re.DOTALL,
)


def tied(tables: Dict[str, Table], sql: str, rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The rows a LIMIT cut off that are equal to the last one kept, or {}.

    "Is the biggest of them warm enough?" was answered for one room of 20 m2 as the largest, in a
    building where the plans give every room 20 m2.
    """
    few = _FIRST_FEW_RE.search(sql)
    if not few or not rows or len(rows) != int(few["n"]):
        return {}
    by, wide = few["by"].split(".")[-1], sql[: few.end("rest")]
    if by not in rows[-1]:
        if re.search(r"\b(?:distinct|group\s+by|union)\b", sql, re.IGNORECASE):
            return {}
        wide = re.sub(r"(?is)^\s*select\b", f"SELECT {few['by']} AS {by},", wide, count=1)
    try:
        _cols, every, _many = _run(tables, wide)
    except (sqlite3.Error, sqlite3.Warning):
        return {}
    kept = len(rows)
    if len(every) <= kept or by not in every[0] or every[kept - 1][by] is None:
        return {}
    same = [r for r in every[kept:] if r[by] == every[kept - 1][by]]
    if not same:
        return {}
    return {
        "others_equal_to_the_last_row": {
            by: every[kept - 1][by],
            "how_many_more": f"at least {len(same)}" if len(every) == _SHOWN else len(same),
            "read_this": f"these have the same {by}, so no single one is the first of them: say "
            "that they are equal",
        }
    }


def _values(table: Table, col: str) -> List[str]:
    """What a column holds, most often first."""
    counts = Counter(str(r[col]) for r in table[1] if r.get(col) not in (None, ""))
    return [v for v, _ in counts.most_common()]


def not_held(sql: str, tables: Dict[str, Table]) -> Dict[str, List[str]]:
    """Columns compared with a word that no row has, each with the words it does hold.

    "How many did we close?" asked for status 'closed' in a log that says 'done': zero rows, and
    the answer was that none was closed.
    """
    out: Dict[str, List[str]] = {}
    for found in _COMPARED_RE.finditer(sql):
        col = found["col"].lower()
        wanted = [v.replace("''", "'").strip().lower() for v in _TEXT_RE.findall(found["vals"])]
        wanted = [w for w in wanted if w and not re.match(r"\d{4}-\d{2}", w)]
        having = [(t, c) for t in tables.values() for c in t[0] if c.lower() == col]
        if not wanted or not having:
            continue
        held: List[str] = []
        for table, name in having:
            held += [v for v in _values(table, name) if v not in held]
        if held and not {v.lower() for v in held} & set(wanted):
            out[found["col"]] = held[:_VALUES_SHOWN]
    return out


_OUTSTANDING_RE = re.compile(
    r"\b(?:open|outstanding|backlog\w*|unfinished|incomplete|pending|waiting|still|"
    r"not\s+(?:yet\s+)?(?:done|finished|closed|completed|fixed))\b",
    re.IGNORECASE,
)


def finished_too(sql: str, tables: Dict[str, Table], question: str) -> str:
    """Why a SELECT does not count what is outstanding, or "".

    "Which trade has the biggest backlog?" was answered with 194 jobs, of which 144 are done.
    "Open for more than three months" took status 'open' and left out the 30 already assigned.
    """
    if not _OUTSTANDING_RE.search(question) or re.search(r"\bfinished\b", sql, re.IGNORECASE):
        return ""
    for name, (cols, rows) in tables.items():
        if "finished" not in cols or "status" not in cols:
            continue
        waiting = Counter(str(r["status"]).lower() for r in rows if not r["finished"])
        done = sum(1 for r in rows if r["finished"])
        if not waiting:
            continue
        found = [m for m in _COMPARED_RE.finditer(sql) if m["col"].lower() == "status"]
        named = {v.lower() for m in found for v in _TEXT_RE.findall(m["vals"])}
        if not found and not re.search(r"\bstatus\b", sql, re.IGNORECASE) and done:
            return (
                f"it counts finished rows too: {done} of the {len(rows)} in {name} are done. "
                "Write it again with finished = 0 for what is still outstanding"
            )
        left = {k: n for k, n in waiting.items() if k not in named}
        if found and left and named & set(waiting):
            more = ", ".join(f"{n} '{k}'" for k, n in left.items())
            return (
                f"status {sorted(named)} leaves out {more}, which are not finished either. Write "
                "it again with finished = 0 in place of the status"
            )
    return ""


def _shape(tables: Dict[str, Table]) -> Dict[str, Any]:
    """The columns of each table with one value of each, to write the next SELECT from."""
    out = {}
    for name, (cols, rows) in tables.items():
        shown = {}
        for col in cols:
            held = next((r[col] for r in rows if r.get(col) not in (None, "")), None)
            shown[col] = held if not isinstance(held, str) else held[:40]
        out[name] = {"rows": len(rows), "columns_with_an_example": shown}
    return out


_COUNTS_ROWS_RE = re.compile(r"\bcount\s*\((?!\s*distinct\b)", re.IGNORECASE)
_ADDS_COUNTS_RE = re.compile(
    r"\b(?:sum|total|avg|max|min)\s*\([^()]*\bcount\b(?!\s*\()", re.IGNORECASE
)


def rows_that_count(sql: str, tables: Dict[str, Table]) -> str:
    """Why a SELECT that counts rows does not count what the rows count, or "".

    "Is it different on Mondays?" was answered with 62 arrivals, of a day on which 4,172 people
    came: a row of that log is what was counted at a door in ten minutes.
    """
    if not _COUNTS_ROWS_RE.search(sql) or _ADDS_COUNTS_RE.search(sql):
        return ""
    for name, (cols, rows) in tables.items():
        if "count" in cols and "count" in _numbers(["count"], rows):
            in_all = sum(int(float(r["count"])) for r in rows if r.get("count") not in (None, ""))
            return (
                f"a row of {name} is a count and not one of what is counted: its {len(rows)} rows "
                f'hold {in_all}. Write it again with SUM("count") in place of COUNT(*)'
            )
    return ""


async def look(tools: Any, sql: str) -> Dict[str, Any]:
    """The rows one SELECT gives over the building's registers, logs and rooms."""
    from . import toolbox as tb

    said = str(sql or "").strip().rstrip(";").strip()
    if not re.match(r"(?is)(?:select|with)\b", said):
        return {"status": tb.BAD_ARGUMENTS, "error": "'sql' is one SELECT statement"}
    book, _classes = await tools._book()
    kinds = {log_name(k): (k, e) for k, e in tb._EVENT_KINDS.items()} if tools._events else {}
    mentioned = {w.lower() for w in _WORD_RE.findall(_TEXT_RE.sub("''", said))}
    every = of_registers(book)
    tables = {name: t for name, t in every.items() if name in mentioned}
    for title, name in by_title(book).items():
        if title in mentioned and title not in every and name in every:
            tables[title] = every[name]
    if "rooms" in mentioned:
        held = await suitable.capacities(tools._sparql, tools.namespace)
        book = await tools._map()
        # What the model states comes before what was measured on a drawing.
        sizes = {**_areas(tools.building_id), **book.area_m2}
        feet = in_feet(book)
        tables["rooms"] = of_rooms(book, held, sizes, feet)
        if feet and not _AREA_COMPARED_RE.search(said):
            # "241.5 m\u00b2", of a suite its own model gives as 2,600 ft\u00b2 (BUG-2310).
            said = re.sub(r"\barea_m2\b", "area_ft2", said, flags=re.IGNORECASE)
    try:
        for name in sorted(set(kinds) & mentioned):
            tables[name] = await _of_a_log(tools, *kinds[name])
    except LookupError as exc:
        return {"status": tb.FAILED, "error": str(exc)}
    if not tables:
        return {
            "status": tb.BAD_ARGUMENTS,
            "error": "that names no table of this building",
            "tables": names(book, tb._EVENT_KINDS if tools._events else ()),
        }
    loop = asyncio.get_running_loop()
    try:
        cols, rows, many = await loop.run_in_executor(None, _run, tables, said)
    except (sqlite3.Error, sqlite3.Warning) as exc:  # two statements are a Warning before 3.12
        why = str(exc)
        if "interrupted" in why:
            why = "the query took too long: join on a column both tables have"
        elif "prohibited" in why or "not authorized" in why:
            why = "only one SELECT that reads these tables is run"
        out: Dict[str, Any] = {"status": tb.BAD_ARGUMENTS, "error": why, "tables": _shape(tables)}
        missing = re.search(r"no such table: (\w+)", why)
        if missing:
            out["tables_there_are"] = names(book, tb._EVENT_KINDS if tools._events else ())
        return out
    wrong = not_held(said, tables)
    if wrong:
        return {
            "status": tb.BAD_ARGUMENTS,
            "error": "it compares a column with a word no row has, so its result says nothing. "
            "Write it again with the words the column holds",
            "the_column_holds": wrong,
        }
    partly = finished_too(said, tables, str(getattr(tools, "question", "") or ""))
    partly = partly or rows_that_count(said, tables)
    if partly:
        return {"status": tb.BAD_ARGUMENTS, "error": partly}
    base = {
        "tables_read": {name: f"{len(t[1])} rows" for name, t in tables.items()},
        "sql": said,
    }
    if not rows:
        return {
            "status": tb.NOTHING_MATCHED,
            **base,
            "rows": [],
            "note": "no row meets these conditions; a field left empty meets none. Check them "
            "against the columns before saying that there is none",
            "tables": _shape(tables),
        }
    result: Dict[str, Any] = {"status": tb.OK, **base, "rows": rows, "rows_in_all": many}
    result.update(await loop.run_in_executor(None, tied, tables, said, rows))
    if many > len(rows):
        result["rows_not_shown"] = many - len(rows)
    if len(rows) == 1 and all(v is None for v in rows[0].values()):
        result["note"] = "every figure is empty: no row had a value to work with"
    if any(name in kinds for name in tables):
        first = min(
            (str(r["started"]) for n in tables if n in kinds for r in tables[n][1] if r["started"]),
            default="",
        )
        result["the_log_begins"] = first[:10]
        result["_series"] = ["events"]
    return result
