"""
MySQLAdapter — Phase 2.2
==========================
Implements DatabaseAdapter for MySQL / MariaDB backends using aiomysql.
Encapsulates all MySQL-specific connection, schema introspection, and
query execution logic previously scattered in sql_agent.py.
"""

import asyncio
import sys

sys.path.append("/app")

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set, Tuple

import aiomysql

from orchestrator.services.circuit_breaker import circuit_breaker_for
from orchestrator.services.database_adapter import (
    AdapterType,
    DatabaseAdapter,
    QueryResult,
    SchemaInfo,
)
from orchestrator.services.store_names import SENSOR_ID
from shared.config import settings
from shared.utils import get_logger

logger = get_logger(__name__)

import re as _re

# Identifier / value guards for the wide timeseries builder. Deliberately the SAME uuid shape
# the narrow adapter accepts, so one store's sensor cannot be readable through one adapter and
# rejected by the other.
_UUID_RE = SENSOR_ID
_IDENT_RE = _re.compile(r"^[A-Za-z0-9_]+$")
_DT_RE = _re.compile(r"^\d{4}-\d{2}-\d{2}( \d{2}:\d{2}(:\d{2})?)?$")

# SQL keywords that are forbidden for safety.
# Word-boundary regex matches regardless of trailing whitespace/newline variant.
_FORBIDDEN_KEYWORD_RE = _re.compile(
    r"\b(DROP|DELETE|INSERT|UPDATE|ALTER|TRUNCATE|GRANT|REVOKE|CREATE|REPLACE)\b",
    _re.IGNORECASE,
)


@dataclass
class _Shared:
    """One connection pool, and the adapters that use it."""

    loop: Any
    pool: Optional[aiomysql.Pool] = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: Set[int] = field(default_factory=set)


#: (host, port, user, password, schema) -> its pool. A building registers one store per kind of
#: reading, about twenty of them, and most are tables of one schema on one server. Each had its
#: own pool of up to ten, so one process could ask for more connections than the server allows
#: (MySQL's default is 151), and a second or third process did: stores failed to open with "too
#: many connections" and their sensors read as having no data (CAVEAT-1770).
_POOLS: Dict[Tuple[Any, ...], _Shared] = {}


class MySQLAdapter(DatabaseAdapter):
    """
    MySQL / MariaDB adapter.
    Uses wide-format sensor_data table where each UUID is a COLUMN.
    E.4: Uses aiomysql connection pool to reuse connections across queries.
    """

    adapter_type = AdapterType.MYSQL

    # Pool sizing, per server and schema and not per store
    _POOL_MIN = 2

    def __init__(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        database: Optional[str] = None,
        wide_table: Optional[str] = None,
    ):
        if wide_table:
            if not _IDENT_RE.match(wide_table):
                raise ValueError(f"unsafe table name: {wide_table!r}")
            self.wide_table = wide_table
        self._config = {
            "host": host or settings.MYSQL_HOST,
            "port": port or settings.MYSQL_PORT,
            "user": user or settings.MYSQL_USER,
            "password": password or settings.MYSQL_PASSWORD,
            "db": database or settings.MYSQL_DATABASE,
        }
        self._pool: Optional[aiomysql.Pool] = None
        self._schema_cache: Optional[SchemaInfo] = None
        self._columns_cache: Optional[Set[str]] = None
        self._schema_cache_ts: float = 0.0
        self._columns_cache_ts: float = 0.0

    # ------------------------------------------------------------------
    # Pool helpers
    # ------------------------------------------------------------------

    async def _ensure_pool(self) -> aiomysql.Pool:
        """The pool of this server and schema, created on the first call of any adapter."""
        if self._pool is not None and not self._pool.closed:
            return self._pool
        key = tuple(self._config[k] for k in ("host", "port", "user", "password", "db"))
        loop = asyncio.get_running_loop()
        shared = _POOLS.get(key)
        if shared is None or shared.loop is not loop:
            # A pool belongs to the event loop that opened it.
            shared = _POOLS[key] = _Shared(loop=loop)
        async with shared.lock:
            if shared.pool is None or shared.pool.closed:
                shared.pool = await self._open_pool()
            shared.users.add(id(self))
            self._pool = shared.pool
        return self._pool

    async def _open_pool(self) -> aiomysql.Pool:
        largest = max(self._POOL_MIN, int(settings.MYSQL_POOL_MAX))
        pool = await aiomysql.create_pool(
            **self._config,
            minsize=self._POOL_MIN,
            maxsize=largest,
            autocommit=True,
            # OntoSage stores time-series as naive UTC (the ingestion pipeline /
            # dummy-data generator both write UTC). Pin every session to UTC so
            # NOW() / CURDATE() / DATE_SUB(NOW(), INTERVAL N HOUR) in generated
            # window filters compare against the SAME clock the data is stamped in.
            # Without this, a server in a +N offset (e.g. BST) makes "last 1 hour"
            # start AFTER the newest UTC row and silently return no readings.
            # Building-agnostic: keyed on the UTC storage convention, not any building.
            init_command="SET time_zone='+00:00'",
        )
        logger.info(
            f"MySQLAdapter: pool opened for schema {self._config['db']} "
            f"(min={self._POOL_MIN}, max={largest}), shared by its stores"
        )
        return pool

    # ------------------------------------------------------------------
    # DatabaseAdapter interface
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        """Create the connection pool and verify connectivity."""
        try:
            await self._ensure_pool()
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("SELECT 1")
            logger.info("MySQLAdapter: pool ready and connection test passed")
            # Warm the column cache here, once, so build_timeseries_query -- which is SYNC by
            # the adapter contract and therefore cannot await it -- can validate uuid columns
            # on its very first call. Cold, it would have to either skip validation or return
            # nothing, and both were live failures: a uuid that is not a column aborts the
            # whole UNION with "Unknown column", taking every OTHER sensor in the batch down
            # with it.
            try:
                await self.get_columns()
            except Exception as exc:  # pragma: no cover - warming is best-effort
                logger.debug(f"MySQLAdapter: column cache warm skipped: {exc}")
        except Exception as e:
            logger.error(f"MySQLAdapter: pool creation / connection test failed: {e}")
            raise

    async def close(self) -> None:
        """Stop using the pool; the last adapter to stop closes it."""
        pool, self._pool = self._pool, None
        if pool is None:
            return
        for key, shared in list(_POOLS.items()):
            if shared.pool is pool:
                shared.users.discard(id(self))
                if shared.users:
                    return
                _POOLS.pop(key, None)
        if not pool.closed:
            pool.close()
            await pool.wait_closed()
            logger.info("MySQLAdapter: pool closed")

    _CACHE_TTL = 300  # seconds; re-discover schema after 5 minutes

    async def get_schema(self) -> SchemaInfo:
        """Fetch table/column schema, with TTL-bounded caching."""
        import time as _time

        if self._schema_cache and (_time.monotonic() - self._schema_cache_ts) < self._CACHE_TTL:
            return self._schema_cache

        tables = []
        columns: Dict[str, List[tuple]] = {}
        timestamp_col = None

        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("SHOW TABLES")
                    rows = await cursor.fetchall()
                    for (table_name,) in rows:
                        tables.append(table_name)
                        safe_name = table_name.replace("`", "")
                        await cursor.execute(f"DESCRIBE `{safe_name}`")
                        col_rows = await cursor.fetchall()
                        col_list = []
                        for col in col_rows:
                            col_name = col[0]
                            col_type = (
                                col[1].decode("utf-8") if isinstance(col[1], bytes) else str(col[1])
                            )
                            col_list.append((col_name, col_type))
                            # Auto-detect timestamp column
                            if not timestamp_col and (
                                "datetime" in col_name.lower()
                                or "timestamp" in col_name.lower()
                                or "date" in col_type.lower()
                                or "time" in col_type.lower()
                            ):
                                timestamp_col = col_name
                        columns[table_name] = col_list
        except Exception as e:
            logger.error(f"MySQLAdapter.get_schema failed: {e}")

        import time as _time

        self._schema_cache = SchemaInfo(
            tables=tables,
            columns=columns,
            timestamp_column=timestamp_col,
            adapter_type=AdapterType.MYSQL,
        )
        self._schema_cache_ts = _time.monotonic()
        return self._schema_cache

    async def get_columns(self) -> Set[str]:
        """Return all column names across all tables (for UUID validation)."""
        import time as _time

        if (
            self._columns_cache is not None
            and (_time.monotonic() - self._columns_cache_ts) < self._CACHE_TTL
        ):
            return self._columns_cache

        cols: Set[str] = set()
        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("SHOW TABLES")
                    tables = await cursor.fetchall()
                    for (table_name,) in tables:
                        safe_name = table_name.replace("`", "")
                        await cursor.execute(f"DESCRIBE `{safe_name}`")
                        col_rows = await cursor.fetchall()
                        for col in col_rows:
                            cols.add(col[0])
        except Exception as e:
            logger.error(f"MySQLAdapter.get_columns failed: {e}")

        self._columns_cache = cols
        self._columns_cache_ts = _time.monotonic()
        return cols

    def validate_query(self, sql: str) -> bool:
        """Ensure query is SELECT-only and contains no dangerous keywords."""
        if not sql or not isinstance(sql, str):
            raise ValueError(
                "No query was built. build_timeseries_query() returns None when it cannot "
                "build one — most often because get_columns() has not run, so no uuid is "
                "yet known to be valid."
            )
        sql_stripped = sql.strip()
        # A parenthesized leading subquery — e.g. "(SELECT ...) UNION ALL (SELECT ...)",
        # the shape generated for multi-UUID wide-table fetches — is valid read-only SQL.
        # Strip any leading '(' / whitespace before identifying the first keyword so
        # "(SELECT" is not mistaken for a non-SELECT statement (the whitespace split
        # otherwise yields the token "(SELECT", which failed the allow-list).
        probe = sql_stripped.lstrip("( \t\r\n")
        first_word = probe.split()[0].upper() if probe else ""
        if first_word not in ("SELECT", "WITH"):
            raise ValueError("Only SELECT queries are allowed.")
        match = _FORBIDDEN_KEYWORD_RE.search(sql_stripped)
        if match:
            raise ValueError(f"Forbidden keyword detected: {match.group(1)}")
        if sql.count(";") > 1 or (sql.count(";") == 1 and not sql.strip().endswith(";")):
            raise ValueError("Multiple SQL statements are not allowed.")
        return True

    async def execute_query(self, sql: str) -> QueryResult:
        """Validate and execute SQL. Returns a standardized QueryResult."""
        breaker = circuit_breaker_for("mysql")

        try:
            self.validate_query(sql)
        except ValueError as e:
            return QueryResult.failure(str(e), query=sql)

        if not breaker.allow_request():
            return QueryResult.failure(
                "MySQL circuit breaker is OPEN — database unreachable, will retry shortly.",
                query=sql,
            )

        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cursor:
                    await cursor.execute(sql)
                    rows = await cursor.fetchall()

            # Serialize Decimal / datetime values
            clean_rows = []
            for row in rows:
                clean_row = {}
                for k, v in row.items():
                    if isinstance(v, Decimal):
                        clean_row[k] = float(v)
                    elif isinstance(v, datetime):
                        clean_row[k] = v.isoformat()
                    else:
                        clean_row[k] = v
                clean_rows.append(clean_row)

            logger.info(f"MySQLAdapter: query returned {len(clean_rows)} rows")
            breaker.record_success()
            return QueryResult(success=True, data=clean_rows, row_count=len(clean_rows), query=sql)

        except Exception as e:
            logger.error(f"MySQLAdapter.execute_query error: {e}")
            breaker.record_failure()
            return QueryResult.failure(str(e), query=sql)

    def build_timeseries_query(
        self,
        uuids: List[str],
        ts_col: str,
        start_date: Optional[str],
        end_date: Optional[str],
        limit: int = 1000,
    ) -> Optional[str]:
        """Wide-table equivalent of the narrow builder: (timestamp, uuid, value) rows.

        **This method did not exist**, and its absence made the entire deliberative stack blind
        to the wide store. ``fetch_series`` looks the builder up with ``getattr(...)``, and a
        missing one is skipped with a log line — so diagnosis, ranking and prediction silently
        saw ZERO readings for every sensor whose ``ref:storedAt`` points at a wide table, which
        on a retrofitted building is typically all of the physically-installed hardware. It
        surfaced as "I have no temperature readings for Room X over the last 24 hours" about a
        sensor holding 581,572 current values, which is indistinguishable from an
        uninstrumented room.

        In a wide table each sensor IS a column, so one SELECT per uuid is unioned rather than
        an ``IN`` list. That also gives per-uuid limiting for free — the property the narrow
        builder needed a window function for, and for the same reason: a flat ``LIMIT`` across
        a multi-sensor result returns the N newest rows COMBINED and silently drops every
        reading for the sensors that sort later.

        Columns are validated against the cached schema (warmed in ``connect``). An unvalidated
        uuid is DROPPED rather than included, because one unknown column aborts the whole
        statement and would take every healthy sensor in the batch with it.
        """
        safe = [str(u) for u in uuids if _UUID_RE.match(str(u))]
        if not safe:
            return None
        known = self._columns_cache
        if known:
            dropped = [u for u in safe if u not in known]
            if dropped:
                logger.warning(
                    f"[mysql_wide] {len(dropped)} uuid(s) are not columns of this store and "
                    f"were dropped from the query (first: {dropped[0]}); the remaining "
                    f"{len(safe) - len(dropped)} are queried normally"
                )
            safe = [u for u in safe if u in known]
        if not safe:
            return None

        table = self._wide_table()
        ts = ts_col if _IDENT_RE.match(str(ts_col or "")) else "datetime"
        start = self._sanitize_dt(start_date)
        end = self._sanitize_dt(end_date)
        per_uuid = max(1, int(limit))

        blocks = []
        for u in safe:
            clauses = [f"`{u}` IS NOT NULL"]
            if start:
                clauses.append(f"`{ts}` >= '{start}'")
            elif not end:
                clauses.append(f"`{ts}` >= DATE_SUB(NOW(), INTERVAL 30 DAY)")
            if end:
                clauses.append(f"`{ts}` <= '{end}'")
            blocks.append(
                f"(SELECT `{ts}` AS `timestamp`, '{u}' AS `uuid`, `{u}` AS `value` "
                f"FROM `{table}` WHERE {' AND '.join(clauses)} "
                f"ORDER BY `{ts}` DESC LIMIT {per_uuid})"
            )
        return "\nUNION ALL\n".join(blocks)

    #: How many uuid columns go into one per-column MAX query. 683 in a single statement was
    #: measured to cost the same as 250, so this is a statement-size safety margin rather than
    #: a performance knob.
    _LAST_SEEN_CHUNK = 250

    async def latest_by_uuid_exhaustive(self, uuids: List[str]) -> Dict[str, Optional[datetime]]:
        """Newest timestamp PER SENSOR over a WIDE table, where sensors are COLUMNS (W3-05).

        A wide table has no ``uuid`` column to group by, so per-sensor freshness needs one
        aggregate per column. Done naively that is unaffordable and the admin endpoint says so
        outright — it reports the wide store as "not probed per sensor" rather than guess.

        **Measured on bldg1, 2026-09-29, 733,590 rows and 683 declared columns:** an unbounded
        ``MAX(CASE WHEN col IS NOT NULL THEN ts END)`` over all 683 costs **136.3 s** (six full
        table scans). The SAME aggregate with ``WHERE ts >= <window>`` costs **0.0 s**, because
        211 of those rows fall in the last 24 hours and the timestamp is indexed.

        So this runs in two passes:

        1. **Windowed** — one cheap range-scan query per chunk answers for every sensor that has
           written recently, which in a healthy building is nearly all of them.
        2. **Unbounded** — only for the columns pass 1 left empty. That is the set the caller is
           actually asking about, and its size is the number of sensors that have genuinely gone
           quiet, not the size of the building.

        A caller therefore pays in proportion to how much is WRONG, which is the right shape:
        the healthy case is free and the expensive case is the one worth paying for.

        A uuid that is not a column of this table is omitted entirely — absent means "not
        asked", never "dead". A failed query returns ``{}`` for the same reason the narrow
        adapter does: a present key with a ``None`` value is proof the sensor has no rows, and
        manufacturing that proof from a transient database error would report a working
        building as a dead one.

        **Deliberately NOT named ``latest_by_uuid``.** The SQL lane probes for that name on
        every adapter it touches and skips its store-level check when it finds one, so adding
        it to the wide adapter would change what every wide-store reading turn sets aside, and
        could put pass 2's full scan on a chat turn. Callers that want this ask for it by name.
        """
        ts_col = await self._timestamp_column()
        if not ts_col:
            return {}
        table = self._wide_table()
        try:
            columns = await self.get_columns()
        except Exception as exc:  # pragma: no cover - schema probe is best-effort
            logger.warning(f"MySQLAdapter[{table}].latest_by_uuid: schema unavailable: {exc}")
            return {}
        known = {str(c) for c in (columns or set())}
        wanted = [
            str(u) for u in dict.fromkeys(uuids) if _UUID_RE.match(str(u)) and str(u) in known
        ]
        if not wanted:
            return {}

        out: Dict[str, Optional[datetime]] = {}
        unresolved: List[str] = []
        window = f"WHERE `{ts_col}` >= NOW() - INTERVAL {int(self.freshness_window_hours)} HOUR"
        for pass_no, where in enumerate((window, "")):
            batch = wanted if pass_no == 0 else unresolved
            if not batch:
                break
            next_unresolved: List[str] = []
            for i in range(0, len(batch), self._LAST_SEEN_CHUNK):
                chunk = batch[i : i + self._LAST_SEEN_CHUNK]
                exprs = ", ".join(
                    f"MAX(CASE WHEN `{c}` IS NOT NULL THEN `{ts_col}` END) AS `c{j}`"
                    for j, c in enumerate(chunk)
                )
                result = await self.execute_query(f"SELECT {exprs} FROM `{table}` {where}")
                if not getattr(result, "success", False) or not getattr(result, "data", None):
                    # Not measured. Leaving these out of `out` keeps them UNKNOWN.
                    continue
                row = result.data[0] or {}
                for j, c in enumerate(chunk):
                    stamp = self._as_datetime(row.get(f"c{j}"))
                    if stamp is not None:
                        out[c] = stamp
                    else:
                        next_unresolved.append(c)
            unresolved = next_unresolved
        # Pass 2 looked at the whole table, so a column still empty has no rows at all.
        for uid in unresolved:
            out[uid] = None
        return out

    async def _span_conditions(self, uuids: Optional[List[str]]) -> Optional[List[str]]:
        """SQL conditions selecting rows that hold a reading of any of ``uuids``.

        ``[""]`` is the whole table; ``[]`` means none of the sensors is in this store. A wide
        table's sensors are COLUMNS, so a row counts when one of them is not NULL, in chunks
        of ``_LAST_SEEN_CHUNK`` for the statement size.
        """
        if uuids is None:
            return [""]
        try:
            known = {str(c) for c in (await self.get_columns() or set())}
        except Exception:  # pragma: no cover - schema probe is best-effort
            return None
        cols = [str(u) for u in dict.fromkeys(uuids) if _UUID_RE.match(str(u)) and str(u) in known]
        return [
            "("
            + " OR ".join(f"`{c}` IS NOT NULL" for c in cols[i : i + self._LAST_SEEN_CHUNK])
            + ")"
            for i in range(0, len(cols), self._LAST_SEEN_CHUNK)
        ]

    async def months_with_readings(
        self, uuids: Optional[List[str]] = None, max_months: int = 72
    ) -> Optional[Dict[str, Any]]:
        """``{"first", "last", "months"}``: the first and last reading of ``uuids`` (or of the
        whole table) and every calendar month between them that holds at least one reading.

        "How long has CO2 been recorded?" (2026-10-11) needs the earliest reading AND the gaps:
        bldg1's wide table holds a snapshot from early 2025, nothing for eleven months, then the
        live record, and "since January 2025" alone would claim a continuity the store does not
        have. Every probe is an index range read that stops at its first row, so a month with
        readings costs one row and a month with no rows costs none. None when the store cannot
        be asked.
        """
        ts = await self._timestamp_column()
        if not ts:
            return None
        conds = await self._span_conditions(uuids)
        if conds is None:
            return None
        if not conds:
            return {"first": None, "last": None, "months": []}
        table = self._wide_table()

        async def one(sql: str) -> Optional[datetime]:
            result = await self.execute_query(sql)
            if not getattr(result, "success", False) or not getattr(result, "data", None):
                return None
            return self._as_datetime((result.data[0] or {}).get("t"))

        def where(cond: str, extra: str = "") -> str:
            parts = [p for p in (cond, extra) if p]
            return ("WHERE " + " AND ".join(parts)) if parts else ""

        firsts, lasts = [], []
        for cond in conds:
            for order, bucket in (("ASC", firsts), ("DESC", lasts)):
                stamp = await one(
                    f"SELECT `{ts}` AS t FROM `{table}` {where(cond)} ORDER BY `{ts}` {order} LIMIT 1"
                )
                if stamp is not None:
                    bucket.append(stamp)
        if not firsts or not lasts:
            return {"first": None, "last": None, "months": []}
        first, last = min(firsts), max(lasts)
        months: List[str] = []
        y, m = first.year, first.month
        for _ in range(max_months):
            if (y, m) > (last.year, last.month):
                break
            ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
            bounds = f"`{ts}` >= '{y:04d}-{m:02d}-01' AND `{ts}` < '{ny:04d}-{nm:02d}-01'"
            for cond in conds:
                if await one(f"SELECT `{ts}` AS t FROM `{table}` {where(cond, bounds)} LIMIT 1"):
                    months.append(f"{y:04d}-{m:02d}")
                    break
            y, m = ny, nm
        return {"first": first, "last": last, "months": months}

    @staticmethod
    def _as_datetime(raw: Any) -> Optional[datetime]:
        """A store value as a datetime, or None when it is not one."""
        if isinstance(raw, datetime):
            return raw
        if not raw:
            return None
        try:
            return datetime.fromisoformat(str(raw))
        except (TypeError, ValueError):
            return None

    @property
    def freshness_window_hours(self) -> int:
        """How far back the cheap per-sensor pass looks before falling back to a full scan.

        Not a staleness threshold — that belongs to the evidence policy, per modality. This is
        only the cost boundary between the two passes above.
        """
        return 24

    def _wide_table(self) -> str:
        """The wide table this adapter reads. Configured value first, discovery second.

        Never a building literal: the name comes from the adapter's own config or from schema
        discovery, so a building whose wide table is called something else still works.
        """
        for attr in ("table", "_table", "wide_table"):
            val = getattr(self, attr, None)
            if val and _IDENT_RE.match(str(val)):
                return str(val)
        # The conventional wide-table name, used when nothing configured one. This mirrors
        # write_records(), which has always written to the same table — one name for reads and
        # writes rather than two that can drift.
        return "sensor_data"

    async def latest_timestamp(self, store_key: str = "") -> Optional[datetime]:
        """Newest timestamp this store holds, or None when it cannot say (BUG-378).

        `store_key` is accepted and ignored: an adapter instance already IS one store, and the
        argument exists only so every adapter answers the same call.

        None means UNKNOWN, and callers must treat it as such. An empty table, a query error
        and an open circuit breaker are all reported the same way on purpose — none of them
        licenses the conclusion that the store is stale, and skipping a sensor because a health
        probe failed would turn a transient database error into a wrong answer.
        """
        ts_col = await self._timestamp_column()
        if not ts_col:
            return None
        result = await self.execute_query(
            f"SELECT MAX(`{ts_col}`) AS `latest` FROM `{self._wide_table()}`"
        )
        if not getattr(result, "success", False) or not getattr(result, "data", None):
            return None
        raw = (result.data[0] or {}).get("latest")
        if isinstance(raw, datetime):
            return raw
        try:
            return datetime.fromisoformat(str(raw)) if raw else None
        except (TypeError, ValueError):
            return None

    async def _timestamp_column(self) -> Optional[str]:
        """The wide table's time column, discovered rather than assumed.

        The wide store spells it `Datetime` and the narrow tables spell it `datetime`; a
        third building may spell it something else again. Matching case-insensitively against
        the real schema keeps this building-agnostic, which a hardcoded name would not be.
        """
        try:
            columns = await self.get_columns()
        except Exception:  # pragma: no cover - schema probe is best-effort
            return None
        by_lower = {str(c).lower(): str(c) for c in (columns or set())}
        for candidate in ("datetime", "timestamp", "time", "ts", "recorded_at"):
            if candidate in by_lower:
                return by_lower[candidate]
        return None

    @staticmethod
    def _sanitize_dt(value: Optional[str]) -> Optional[str]:
        """Accept a full calendar date, optionally with a time ('T' or space, seconds optional).

        Anything else is dropped, never interpolated. BUG-1488: this accepted only
        'YYYY-MM-DD[ HH:MM:SS]', while the SQL lane passes ISO bounds ('2025-01-31T10:00:00') that
        the narrow adapter and the SQL agent both accept. The wide store -- every installed
        sensor -- silently dropped such a bound and read the last 30 days instead, so a question
        about a past period with a time of day was answered from the newest top-up rows. Now the
        same forms as `MySQLNarrowAdapter._sanitize_dt`, normalised to 'YYYY-MM-DD HH:MM[:SS]'.
        """
        if not value:
            return None
        text = str(value).strip().replace("T", " ")
        if _DT_RE.match(text):
            return text[:19]
        return None

    async def write_records(self, records: List[Any]) -> int:
        """Persist feed records (uuid, timestamp, value) into wide sensor_data.

        Each record's ``uuid`` must be an existing column (skipped with a
        warning otherwise — run the matching data/mysql-init/add_*.sql first).
        Upserts on the Datetime primary key so multiple feeds writing the same
        timestamp merge into one row.  Returns the number of records written.
        """
        if not records:
            return 0

        valid_cols = await self.get_columns()
        written = 0
        skipped_cols: Set[str] = set()
        try:
            pool = await self._ensure_pool()
            async with pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    for rec in records:
                        uuid = getattr(rec, "uuid", None)
                        ts = getattr(rec, "timestamp", None)
                        value = getattr(rec, "value", None)
                        if not uuid or ts is None or value is None:
                            continue
                        if uuid not in valid_cols:
                            skipped_cols.add(uuid)
                            continue
                        await cursor.execute(
                            f"INSERT INTO `{self._wide_table()}` (`Datetime`, `{uuid}`) "
                            f"VALUES (%s, %s) "
                            f"ON DUPLICATE KEY UPDATE `{uuid}` = VALUES(`{uuid}`)",
                            (ts, value),
                        )
                        written += 1
        except Exception as e:
            logger.error(f"MySQLAdapter.write_records error: {e}", exc_info=True)
            return written

        for col in skipped_cols:
            logger.warning(
                f"MySQLAdapter.write_records: no column `{col}` in {self._wide_table()} — "
                f"records skipped (apply the feed's ALTER TABLE migration)"
            )
        if written:
            logger.info(f"MySQLAdapter.write_records: wrote {written} record(s)")
        return written

    def get_dialect_hints(self) -> str:
        return (
            "MySQL dialect rules:\n"
            "- Timestamp column: 'Datetime' (capital D), alias as 'timestamp'\n"
            "- Time functions: NOW(), CURDATE(), INTERVAL syntax\n"
            "- Column names are backtick-quoted: `column_name`\n"
            "- Wide format: each UUID is a COLUMN, use UNION ALL to unpivot\n"
            "- Default time window: Datetime >= NOW() - INTERVAL 1 DAY\n"
        )
