"""MySQLNarrowAdapter — narrow (uuid, datetime, value) per-modality tables.

The default :class:`MySQLAdapter` assumes the WIDE ``sensor_data`` table where each
UUID is a COLUMN. Sensor modalities standardized out of ``input/data`` (energy,
occupancy, water, noise, IAQ, light, equipment) instead live in NARROW tables
``(uuid, datetime, value)`` — one table per modality, each registered as its own
storage backend and reached from the ontology via ``ref:storedAt bldg:<table>``.

This subclass reuses the pool/exec machinery of MySQLAdapter but scopes schema,
UUID validation, and the deterministic timeseries query to a SINGLE narrow table.
It returns rows in the same ``(timestamp, uuid, value)`` shape the wide UNION path
produces, so ``sql_agent`` / analytics need no changes — ``build_timeseries_query``
short-circuits the wide builder with a native narrow SELECT.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from orchestrator.services.adapters.mysql_adapter import MySQLAdapter
from orchestrator.services.database_adapter import AdapterType, QueryResult, SchemaInfo
from orchestrator.services.store_names import SENSOR_ID, Columns, mysql_prefix, under_usual_names
from shared.utils import get_logger

logger = get_logger(__name__)

# Sensor identifiers from SPARQL (ref:hasTimeseriesId), which need not be UUIDs: see
# ``store_names`` for what is let into a statement, and why it is no narrower than that.
_UUID_RE = SENSOR_ID
_TABLE_RE = re.compile(r"^[A-Za-z0-9_]+$")


#: Above these the per-sensor union stops being the cheaper shape: the statement itself grows
#: with the sensor count, and a long per-sensor limit reads the same rows either way.
_MAX_UNION_BRANCHES = 400
_MAX_UNION_ROWS_PER_UUID = 1500


class MySQLNarrowAdapter(MySQLAdapter):
    """MySQL adapter scoped to one narrow (uuid, datetime, value) modality table."""

    adapter_type = AdapterType.MYSQL

    def __init__(self, table: str, columns: Optional[Columns] = None, **kwargs):
        super().__init__(**kwargs)
        if not _TABLE_RE.match(table or ""):
            raise ValueError(f"unsafe narrow table name: {table!r}")
        self._table = table
        #: The clause that gives this table's columns the names used below; "" when it has them.
        self._names = mysql_prefix(self._config.get("db"), table, columns or Columns())
        self._own = columns or Columns()

    async def execute_query(self, sql: str) -> QueryResult:
        """Run a statement written for ``(uuid, datetime, value)``, whatever the columns are."""
        result = await super().execute_query(under_usual_names(self._names, sql) if sql else sql)
        for row in result.data or []:
            if "uuid" in row and not isinstance(row["uuid"], str):
                row["uuid"] = str(row["uuid"])  # a store may number its sensors
        return result

    @property
    def table(self) -> str:
        """The one table this adapter is scoped to.

        Public because callers legitimately need it — a freshness or cadence probe has to know
        whether it is looking at a narrow ``(uuid, datetime, value)`` table or a wide one, and
        the presence of a table name is how they tell. While this was private,
        ``getattr(adapter, "table", None)`` returned None and every narrow store was queried as
        though it were the wide table, whose uuid-shaped COLUMN names share nothing with a
        narrow store's uuid VALUES — so the probes returned a confident zero.
        """
        return self._table

    async def get_schema(self) -> SchemaInfo:
        """Describe only this narrow table (timestamp column = 'datetime')."""
        if self._schema_cache:
            return self._schema_cache
        columns = {
            self._table: [
                ("uuid", "char(36)"),
                ("datetime", "datetime"),
                ("value", "double"),
            ]
        }
        self._schema_cache = SchemaInfo(
            tables=[self._table],
            columns=columns,
            timestamp_column="datetime",
            adapter_type=AdapterType.MYSQL,
        )
        return self._schema_cache

    async def get_columns(self) -> Set[str]:
        """For narrow tables UUIDs are ROW values, not columns. Return the DISTINCT
        uuids present so the registry's column-based UUID validation works unchanged."""
        if self._columns_cache is not None:
            return self._columns_cache
        cols: Set[str] = set()
        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute(f"SELECT DISTINCT `{self._own.uuid}` FROM `{self._table}`")
                    rows = await cursor.fetchall()
                    cols = {str(r[0]) for r in rows if r and r[0]}
        except Exception as e:
            logger.error(f"MySQLNarrowAdapter[{self._table}].get_columns failed: {e}")
        self._columns_cache = cols
        return cols

    async def latest_by_uuid(self, uuids: List[str]) -> Dict[str, Optional[datetime]]:
        """Newest timestamp PER SENSOR, because a narrow table's sensors are rows.

        Store-level freshness is misleading here and measurably so. `noise_data` holds 236
        sensors and exactly ONE of them has written in the last 24 hours; `light_data` 242
        with one; `occupancy_data` 280 with six. `MAX(datetime)` over any of those tables
        reports today, so a store-level check calls it current while 235 of its 236 points
        have been dead since 2026-08-25. Across bldg1's narrow tables just 19 of ~933 points
        are live — exactly the 19 in the publisher's uuid map.

        One GROUP BY covers the whole request, so this costs a single query however many
        sensors are asked about. A uuid absent from the result has no rows at all and is
        reported as None — UNKNOWN, never "stale", the same contract as latest_timestamp.
        """
        wanted = [u for u in dict.fromkeys(uuids) if _UUID_RE.match(str(u))]
        if not wanted:
            return {}
        quoted = ", ".join(f"'{u}'" for u in wanted)
        result = await self.execute_query(
            f"SELECT `uuid`, MAX(`datetime`) AS `latest` FROM `{self._table}` "
            f"WHERE `uuid` IN ({quoted}) GROUP BY `uuid`"
        )
        if not getattr(result, "success", False):
            # EMPTY, not all-None. A caller reads a present key with a None value as "this
            # sensor was looked up and has no rows" — proof of absence. Returning that for a
            # failed query would mark every sensor in the request dead on a transient
            # database error, which is the direction that silences working sensors.
            return {}
        out: Dict[str, Optional[datetime]] = {u: None for u in wanted}
        for row in getattr(result, "data", None) or []:
            raw = row.get("latest")
            if isinstance(raw, datetime):
                out[str(row.get("uuid"))] = raw
            elif raw:
                try:
                    out[str(row.get("uuid"))] = datetime.fromisoformat(str(raw))
                except (TypeError, ValueError):
                    pass
        return out

    async def latest_by_uuid_exhaustive(self, uuids: List[str]) -> Dict[str, Optional[datetime]]:
        """Same query: on a narrow table the exact answer is already the cheap one (W3-05).

        MUST be overridden rather than inherited. The wide implementation builds one
        ``MAX(CASE WHEN <column> ...)`` per uuid, and here the uuids are ROWS — it would also
        find them in ``get_columns()``, which on this adapter returns the distinct uuids rather
        than column names, and emit a query naming sensors as columns that do not exist.
        """
        return await self.latest_by_uuid(uuids)

    async def _span_conditions(self, uuids: Optional[List[str]]) -> Optional[List[str]]:
        """A narrow table's sensors are ROWS: one ``uuid IN (...)`` selects them (see the wide
        adapter, whose sensors are columns)."""
        if uuids is None:
            return [""]
        wanted = [u for u in dict.fromkeys(uuids) if _UUID_RE.match(str(u))]
        if not wanted:
            return []
        return ["`uuid` IN (" + ", ".join(f"'{u}'" for u in wanted) + ")"]

    async def _timestamp_column(self) -> Optional[str]:
        """Always `datetime` — the narrow contract, not a discovered name.

        The inherited implementation discovers the time column from ``get_columns()``, which
        on this adapter returns the DISTINCT uuids rather than column names: a narrow table's
        sensors are rows, not columns. Discovery would therefore find nothing and
        ``latest_timestamp`` would report UNKNOWN for every narrow store — silently disabling
        the staleness check on exactly the eight tables it was written for (CAVEAT-361).

        `(uuid, datetime, value)` is the definition of a narrow table here, so naming the
        column is a statement of that contract rather than a building literal.
        """
        return "datetime"

    async def write_records(self, records: List[Any]) -> int:
        """Keep a feed's readings here, a row for each, and return how many were kept."""
        rows = [
            (str(r.uuid), r.timestamp, r.value)
            for r in records or []
            if getattr(r, "uuid", None)
            and getattr(r, "timestamp", None) is not None
            and getattr(r, "value", None) is not None
        ]
        if not rows:
            return 0
        c = self._own
        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.executemany(
                        f"INSERT INTO `{self._table}` (`{c.uuid}`, `{c.timestamp}`, `{c.value}`) "
                        f"VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE `{c.value}` = "
                        f"VALUES(`{c.value}`)",
                        rows,
                    )
        except Exception as e:
            logger.error(f"MySQLNarrowAdapter[{self._table}].write_records: {e}", exc_info=True)
            return 0
        return len(rows)

    def get_dialect_hints(self) -> str:
        return (
            f"MySQL narrow table `{self._table}` (uuid, datetime, value):\n"
            "- One row per (uuid, datetime); filter sensors with `uuid` IN (...).\n"
            "- Timestamp column: 'datetime', alias as 'timestamp'.\n"
            "- Default time window: datetime >= NOW() - INTERVAL 30 DAY.\n"
        )

    def build_timeseries_query(
        self,
        uuids: List[str],
        ts_col: str,
        start_date: Optional[str],
        end_date: Optional[str],
        limit: int = 1000,
    ) -> Optional[str]:
        """Native narrow SELECT, returning (timestamp, uuid, value) like the wide path.

        ``limit`` is applied PER uuid via ``ROW_NUMBER()``, not across the whole
        result set. A flat ``LIMIT`` on a multi-sensor query returns the N newest
        rows *combined*, silently dropping every reading — up to all of them — for
        sensors whose data sorts after a chattier sensor's. Per-uuid limiting
        matches the wide table's per-timestamp semantics (N readings per sensor).
        Requires MySQL 8.0+ (window functions); the narrow tables ship on
        InnoDB / MySQL 8.
        """
        safe = [u for u in uuids if _UUID_RE.match(str(u))]
        if not safe:
            return None
        in_list = ", ".join(f"'{u}'" for u in safe)
        clauses = [f"`uuid` IN ({in_list})"]
        start = self._sanitize_dt(start_date)
        end = self._sanitize_dt(end_date)
        if start:
            clauses.append(f"`datetime` >= '{start}'")
        elif not end:
            clauses.append("`datetime` >= DATE_SUB(NOW(), INTERVAL 30 DAY)")
        if end:
            clauses.append(f"`datetime` <= '{end}'")
        where = " AND ".join(clauses)
        per_uuid = int(limit)
        # Safety cap on the flattened result so a large uuid-set can't explode.
        outer_cap = per_uuid * max(1, len(safe))

        # ONE RANGE SCAN PER SENSOR, not one window over the table (2026-09-16).
        #
        # The ROW_NUMBER form below reads every row the WHERE clause admits and ranks it:
        # measured on a 10.1M-row narrow table, 174 sensors x 60 readings took 32 SECONDS,
        # which is most of what "which floor is the warmest right now?" cost. These tables are
        # keyed on (uuid, datetime), so a per-sensor `ORDER BY datetime DESC LIMIT n` is an
        # index range scan of exactly n rows; the union of them returns the same set.
        #
        # The window form is kept for the case it is genuinely better at — many sensors with a
        # small per-sensor limit is the demo's shape, but one sensor over a long window is a
        # single scan either way, and a very large uuid set would make an unreasonably long
        # statement. The threshold is on the STATEMENT, not on the building.
        per_uuid_where = " AND ".join(c for c in clauses if not c.startswith("`uuid` IN"))
        if len(safe) <= _MAX_UNION_BRANCHES and per_uuid <= _MAX_UNION_ROWS_PER_UUID:
            branches = " UNION ALL ".join(
                (
                    "(SELECT `datetime` AS timestamp, `uuid` AS uuid, `value` AS value "
                    f"FROM `{self._table}` WHERE `uuid` = '{u}'"
                    + (f" AND {per_uuid_where}" if per_uuid_where else "")
                    + " AND `value` IS NOT NULL "
                    f"ORDER BY `datetime` DESC LIMIT {per_uuid})"
                )
                for u in safe
            )
            return f"{branches} ORDER BY `uuid`, `timestamp` DESC LIMIT {outer_cap};"

        return (
            "SELECT `timestamp`, `uuid`, `value` FROM ("
            "SELECT `datetime` AS timestamp, `uuid` AS uuid, `value` AS value, "
            "ROW_NUMBER() OVER (PARTITION BY `uuid` ORDER BY `datetime` DESC) AS rn "
            f"FROM `{self._table}` WHERE {where} AND `value` IS NOT NULL"
            ") ranked "
            f"WHERE rn <= {per_uuid} "
            f"ORDER BY `uuid`, `timestamp` DESC LIMIT {outer_cap};"
        )

    @staticmethod
    def _sanitize_dt(dt: Optional[str]) -> Optional[str]:
        """Accept only a full calendar date (optionally with a time), else None.

        A character-class filter is too permissive: the remains of a relative
        phrase ("-24 hours" → "-2400") can satisfy it and then be spliced into
        the WHERE clause as a bogus bound. Anything not an unambiguous
        timestamp is treated as absent so the default window applies.
        """
        if not dt:
            return None
        s = str(dt).strip().replace("T", " ")
        if re.match(r"^\d{4}-\d{2}-\d{2}([ ]\d{2}:\d{2}(:\d{2})?)?$", s):
            return s[:19]
        return None
