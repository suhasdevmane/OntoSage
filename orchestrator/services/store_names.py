"""What a building's store calls its things: its table, its columns and its sensors' ids.

A building that comes with its own database keeps readings in a table such as
``trend_log(point_id, logged_at, reading)``, and names its sensors ``AHU-1/SAT`` rather than by a
UUID. The entry in database_registry.yaml says so::

    readings:
      type: mysql
      schema: narrow
      table: trend_log
      columns: {uuid: point_id, timestamp: logged_at, value: reading}

Every statement here is written for ``(uuid, datetime, value)``. A store with other names is given
those by a ``WITH`` clause in front of the statement, which the server folds into it, so its own
indexes are used and no statement had to change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

#: An id a sensor's readings may be kept under. It is written into statements between quotes or
#: backticks, so nothing that ends one, escapes one, or opens a comment is let in. The rule was
#: "eight or more letters, digits and hyphens", and a sensor named AHU-1/SAT or 3001 was dropped
#: without a word: it looked like a sensor with no readings (BUG-2185).
_SENSOR_ID = re.compile(r"[^\W_][\w .:/@#()+,\[\]|=~&-]{0,127}")
_IN_A_NAME = re.compile(r"[\w$][\w $.\-]{0,63}")

NARROW, WIDE = "narrow", "wide"


class SensorId:
    """Whether a text can be a sensor's id; ``match`` as the patterns it stands in for."""

    @staticmethod
    def match(text: Any) -> bool:
        """True when the id can be written into a statement as it is."""
        said = str(text or "")
        return bool(_SENSOR_ID.fullmatch(said)) and not ("--" in said or said != said.strip())


SENSOR_ID = SensorId()

_UUID = re.compile(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", re.IGNORECASE)
#: Names a query gives a series id and nothing else. "id" alone is also a device's or a record's.
_SAYS_SERIES = ("uuid", "timeseries", "tsid")


def series_id(variable: Any, cell: Any) -> Optional[str]:
    """The sensor id that one cell of a query's result holds; None when it holds something else.

    A UUID is taken from any variable with "id" in its name. Any other id (``AHU1.SAT-01``) is
    taken only from a variable that says it is a series, because a serial number looks the same.
    """
    if not isinstance(cell, Mapping):
        return None
    name, value = str(variable).lower(), str(cell.get("value") or "")
    if "id" in name and _UUID.fullmatch(value):
        return value
    if cell.get("type") == "uri" or "://" in value:
        return None
    if any(word in name for word in _SAYS_SERIES) and SENSOR_ID.match(value):
        return value
    return None


def has_series_id(bindings: Any) -> bool:
    """Whether any row of a query's result names a sensor whose readings can be read."""
    return any(
        series_id(name, cell)
        for row in bindings or []
        if isinstance(row, Mapping)
        for name, cell in row.items()
    )


@dataclass(frozen=True)
class Columns:
    """The names of a narrow table's three columns."""

    uuid: str = "uuid"
    timestamp: str = "datetime"
    value: str = "value"

    @property
    def usual(self) -> bool:
        """Whether they are the names every statement is written with."""
        return self == Columns()


#: How a manager may name each of the three in ``columns:``.
_SAID: Dict[str, Tuple[str, ...]] = {
    "uuid": ("uuid", "id", "sensor", "sensor_id", "point", "point_id"),
    "timestamp": ("timestamp", "datetime", "time", "ts"),
    "value": ("value", "reading"),
}


def columns_of(entry: Mapping[str, Any]) -> Columns:
    """The column names one store's entry states; the usual ones where it states none."""
    said = entry.get("columns")
    if not said:
        return Columns()
    if not isinstance(said, Mapping):
        raise ValueError("columns: must name uuid, timestamp and value")
    given = {str(k).strip().lower(): str(v).strip() for k, v in said.items() if v}
    unknown = sorted(set(given) - {name for names in _SAID.values() for name in names})
    if unknown:
        raise ValueError(f"columns: names uuid, timestamp and value; '{unknown[0]}' is none")
    found = {
        part: next((given[n] for n in names if n in given), "") for part, names in _SAID.items()
    }
    for name in found.values():
        if name and not _IN_A_NAME.fullmatch(name):
            raise ValueError(f"'{name}' cannot be the name of a column")
    return Columns(**{part: name for part, name in found.items() if name})


def layout(entry: Mapping[str, Any]) -> str:
    """``narrow`` (a row for each reading), ``wide`` (a column for each sensor) or "" if unsaid."""
    kind = str(entry.get("type") or "").strip().lower()
    said = str(entry.get("schema") or entry.get("layout") or "").strip().lower()
    if kind == "mysql_narrow" or said == NARROW:
        return NARROW
    if said == WIDE:
        return WIDE
    if said:
        raise ValueError(f"schema: is narrow or wide, not '{said}'")
    return NARROW if entry.get("columns") else ""


def mysql_prefix(database: Optional[str], table: str, columns: Columns) -> str:
    """The clause that gives a MySQL table the usual names; "" when it has them already."""
    if columns.usual:
        return ""
    where = f"`{database}`.`{table}`" if database else f"`{table}`"
    return (
        f"`{table}` AS (SELECT `{columns.uuid}` AS `uuid`, `{columns.timestamp}` AS `datetime`, "
        f"`{columns.value}` AS `value` FROM {where})"
    )


_WITH = re.compile(r"\s*WITH\s+(?!RECURSIVE\b)", re.IGNORECASE)


def under_usual_names(prefix: str, sql: str) -> str:
    """A statement, with the clause in front of it that says what its names mean."""
    if not prefix:
        return sql
    own = _WITH.match(sql)
    return f"WITH {prefix}, {sql[own.end():]}" if own else f"WITH {prefix} {sql.lstrip()}"


#: The kinds of store the lookups can read, and those with an adapter that they cannot.
READ = ("mysql", "mysql_narrow", "postgresql", "timescaledb", "cassandra")
OTHERS = ("mysql_events", "influxdb", "mongodb", "sqlite", "redis_timeseries")


def cannot_be_read(entry: Any) -> bool:
    """Whether a store has an adapter that no question about readings can use yet."""
    kind = entry.get("type") if isinstance(entry, Mapping) else ""
    return str(kind or "").strip().lower() in OTHERS


def problems(key: str, entry: Any) -> List[str]:
    """What is wrong with one store's entry, in words for whoever wrote it."""
    if not isinstance(entry, Mapping):
        return [f"'{key}' has no settings"]
    kind = str(entry.get("type") or "mysql").strip().lower()
    if kind not in READ + OTHERS:
        return [f"'{key}' is of type '{kind}'; the types are {', '.join(READ[:1] + READ[2:])}"]
    out: List[str] = []
    try:
        shape, columns = layout(entry), columns_of(entry)
    except ValueError as exc:
        return [f"'{key}': {exc}"]
    if kind in ("mysql", "mysql_narrow") and shape == NARROW and not entry.get("table"):
        out.append(f"'{key}' is narrow and names no table")
    if shape == WIDE and not columns.usual:
        out.append(f"'{key}' is wide, where each sensor is a column, and also names columns")
    return out
