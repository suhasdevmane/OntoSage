# -*- coding: utf-8 -*-
"""Put a manager's exported readings into the building's database.

``readings_file.py`` understands an export; this opens the store each sensor's readings belong in
and writes them there, or says what it would write. ``scripts/load_readings.py`` runs it on the
computer itself and the console runs it in the service. Loading a file twice changes nothing.

Nothing here names a building, a product or a file.
"""

from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

_AT_A_TIME = 5000
Row = Tuple[str, Any, float]


# ---------------------------------------------------------------- the stores
def _settings_of(entry: Dict[str, Any], env: Dict[str, str]) -> Dict[str, Any]:
    """One store's entry with its ${NAMES} filled in from the building's .env file."""
    from orchestrator.services.admin_config import resolve_env_value

    told = {**env, **os.environ}
    return {k: resolve_env_value(v, told) for k, v in entry.items()}


#: The system's own server, and the port the compose file gives it on this computer.
_PUBLISHED = {"postgres-user-data": 5433}


def _reachable(host: str) -> str:
    """The host, or this machine where the name is one that only a container knows.

    Docker Desktop writes host.docker.internal into the computer's own list of names with the
    address the computer had that day. It means "this computer", so that is what it is read as.
    """
    if host == "host.docker.internal" and not Path("/.dockerenv").exists():
        return "127.0.0.1"
    try:
        socket.getaddrinfo(host, None)
        return host
    except OSError:
        return "127.0.0.1"


class Store:
    """One registered store, opened to write to."""

    def __init__(self, key: str, entry: Dict[str, Any], env: Dict[str, str]) -> None:
        from orchestrator.services.store_names import (
            NARROW,
            columns_of,
            layout,
            problems,
        )

        wrong = problems(key, entry)
        if wrong:
            raise ValueError(wrong[0])
        self.key, self.kind = key, str(entry.get("type") or "mysql").lower()
        self.narrow = layout(entry) == NARROW or self.kind in ("postgresql", "timescaledb")
        self.columns, self.cfg = columns_of(entry), _settings_of(entry, env)
        self.table = str(entry.get("table") or ("" if self.narrow else "sensor_data"))
        if not self.kind.startswith(("mysql", "postgresql", "timescaledb")):
            raise ValueError(f"it is of type '{self.kind}'; load it with its own tools")
        if not re.fullmatch(r"\w+", self.table):
            raise ValueError("its entry in database_registry.yaml names no table")
        named = str(self.cfg.get("host") or "127.0.0.1")
        self.host = _reachable(named)
        if named != self.host and named in _PUBLISHED:
            self.cfg["port"] = _PUBLISHED[named]
        self.wide: Dict[str, str] = {}  # a wide table's columns, and what each holds
        self.shut = ""  # why it could not be opened, on a run that only says what it would do

    def described(self) -> str:
        """Where the readings go, without how to get in."""
        return f"{self.key} ({self.kind}, table {self.table} of {self.cfg.get('database')})"

    async def open(self) -> None:
        """Connect. The session runs in UTC, as the readings do."""
        c = self.cfg
        if self.kind.startswith("mysql"):
            import aiomysql

            self._db = await aiomysql.connect(
                host=self.host,
                port=int(c.get("port") or 3306),
                user=c.get("user") or None,
                password=c.get("password") or "",
                db=c.get("database"),
                charset="utf8mb4",
                init_command="SET time_zone='+00:00'",
            )
            return
        import asyncpg

        self._db = await asyncpg.connect(
            host=self.host,
            port=int(c.get("port") or 5432),
            user=c.get("user") or None,
            password=c.get("password") or None,
            database=c.get("database"),
            server_settings={"timezone": "UTC"},
        )

    async def close(self) -> None:
        done = self._db.close()
        if done is not None:
            await done

    async def _ask(self, sql: str, *args: Any) -> List[Tuple[Any, ...]]:
        if self.kind.startswith("mysql"):
            async with self._db.cursor() as cur:
                await cur.execute(sql, args)
                return list(await cur.fetchall() or [])
        return [tuple(r) for r in await self._db.fetch(sql, *args)]

    async def ready(self, make: bool) -> str:
        """Make the table if there is none; say what stands in the way, or ""."""
        c = self.columns
        if self.kind.startswith("mysql"):
            held = await self._ask(
                "SELECT INDEX_NAME, COLUMN_NAME FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND NON_UNIQUE = 0",
                self.table,
            )
            there = await self._ask("SHOW TABLES LIKE %s", self.table)
        else:
            held = await self._ask(
                "SELECT i.indexrelid::text, a.attname FROM pg_index i JOIN pg_attribute a ON "
                "a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) WHERE i.indisunique AND "
                "i.indrelid = to_regclass($1)",
                f'"{self.table}"',
            )
            there = await self._ask("SELECT 1 WHERE to_regclass($1) IS NOT NULL", f'"{self.table}"')
        if there:
            keys: Dict[str, Set[str]] = {}
            for index, column in held:
                keys.setdefault(str(index), set()).add(str(column).lower())
            needed = (
                {c.uuid.lower(), c.timestamp.lower()} if self.narrow else {await self._wide_time()}
            )
            if needed not in keys.values():
                return (
                    f"table {self.table} has no unique key over {' and '.join(sorted(needed))}, so "
                    "loading a file twice would double its readings. Add one and try again"
                )
            return ""
        if not self.narrow:
            return f"there is no table {self.table}; a wide table is made by hand"
        if not make:
            return ""
        if self.kind.startswith("mysql"):
            await self._ask(
                f"CREATE TABLE `{self.table}` (`{c.uuid}` VARCHAR(128) CHARACTER SET utf8mb4 "
                f"COLLATE utf8mb4_bin NOT NULL, `{c.timestamp}` DATETIME NOT NULL, `{c.value}` "
                f"DOUBLE NULL, PRIMARY KEY (`{c.uuid}`, `{c.timestamp}`)) ENGINE=InnoDB"
            )
        else:
            await self._db.execute(
                f'CREATE TABLE "{self.table}" ("{c.uuid}" TEXT NOT NULL, "{c.timestamp}" '
                f'TIMESTAMP NOT NULL, "{c.value}" DOUBLE PRECISION, '
                f'PRIMARY KEY ("{c.uuid}", "{c.timestamp}"))'
            )
        return ""

    async def _wide_time(self) -> str:
        rows = await self._ask(f"SHOW COLUMNS FROM `{self.table}`")
        self.wide = {str(r[0]): str(r[1]).lower() for r in rows}
        named = {n.lower(): n for n in self.wide}
        usual = ("datetime", "timestamp", "time", "ts", "recorded_at")
        self._time = next((named[n] for n in usual if n in named), "Datetime")
        return self._time.lower()

    def bars(self, uuid: str) -> str:
        """Why a wide table cannot take this sensor's figures, or ""."""
        if self.narrow or not self.wide:
            return ""
        if uuid not in self.wide:
            return f"table {self.table} has no column for it"
        # A number written to a column of words is kept as the word with that number.
        numbers = re.match(r"(?:\w*int|float|double|decimal|numeric|bit|bool)", self.wide[uuid])
        return "" if numbers else f"its column in {self.table} holds words and not numbers"

    async def write(self, rows: List[Row]) -> None:
        """Keep these readings; one that is there already takes the value given now."""
        c = self.columns
        if self.kind.startswith("mysql"):
            async with self._db.cursor() as cur:
                if self.narrow:
                    await cur.executemany(
                        f"INSERT INTO `{self.table}` (`{c.uuid}`, `{c.timestamp}`, `{c.value}`) "
                        f"VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE `{c.value}` = "
                        f"VALUES(`{c.value}`)",
                        rows,
                    )
                else:
                    by_sensor: Dict[str, List[Tuple[Any, float]]] = {}
                    for uuid, at, value in rows:
                        by_sensor.setdefault(uuid, []).append((at, value))
                    for uuid, held in by_sensor.items():
                        await cur.executemany(
                            f"INSERT INTO `{self.table}` (`{self._time}`, `{uuid}`) VALUES (%s, %s)"
                            f" ON DUPLICATE KEY UPDATE `{uuid}` = VALUES(`{uuid}`)",
                            held,
                        )
            await self._db.commit()
            return
        await self._db.executemany(
            f'INSERT INTO "{self.table}" ("{c.uuid}", "{c.timestamp}", "{c.value}") VALUES '
            f'($1, $2, $3) ON CONFLICT ("{c.uuid}", "{c.timestamp}") DO UPDATE SET '
            f'"{c.value}" = EXCLUDED."{c.value}"',
            rows,
        )

    async def held(self, uuids: Iterable[str]) -> int:
        """How many readings the table holds of these sensors."""
        names, c, total = sorted(uuids), self.columns, 0
        for i in range(0, len(names), 500):
            some = names[i : i + 500]
            if not self.narrow:
                picks = ", ".join(f"COUNT(`{u}`)" for u in some)
                total += sum((await self._ask(f"SELECT {picks} FROM `{self.table}`"))[0])
            elif self.kind.startswith("mysql"):
                marks = ", ".join(["%s"] * len(some))
                sql = f"SELECT COUNT(*) FROM `{self.table}` WHERE `{c.uuid}` IN ({marks})"
                total += (await self._ask(sql, *some))[0][0]
            else:
                sql = f'SELECT COUNT(*) FROM "{self.table}" WHERE "{c.uuid}" = ANY($1)'
                total += (await self._ask(sql, some))[0][0]
        return total


# ---------------------------------------------------------------- the work
@dataclass
class Asked:
    """What to load, and what the person said about it."""

    exports: Sequence[str]
    zone: str
    dates: str = ""
    names: Optional[Dict[str, str]] = None
    go: bool = False


@dataclass
class Report:
    """What was understood and done, for a page as well as for a terminal."""

    said: List[str] = field(default_factory=list)
    files: List[Dict[str, Any]] = field(default_factory=list)
    stores: List[str] = field(default_factory=list)
    refused: Dict[str, str] = field(default_factory=dict)
    #: Names in the export that are no sensor's, with the nearest name the model has.
    unplaced: List[Dict[str, str]] = field(default_factory=list)
    sensors: int = 0
    readings: int = 0
    failed: int = 0

    @property
    def ok(self) -> bool:
        return not self.failed and not self.refused and self.sensors > 0


class _Stores:
    """The stores the readings go to, opened as they are needed."""

    def __init__(self, entries: Mapping[str, Any], env: Dict[str, str], go: bool) -> None:
        self.entries, self.env, self.go = entries, env, go
        self.open: Dict[str, Store] = {}
        self.refused: Dict[str, str] = {}

    async def get(self, key: str) -> Optional[Store]:
        """The store of that name, or None and the reason in ``refused``."""
        if key not in self.open and key not in self.refused:
            try:
                self.open[key] = await self._opened(key)
            except Exception as exc:
                self.refused[key] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        return self.open.get(key)

    async def _opened(self, key: str) -> Store:
        entry = self.entries.get(key)
        if entry is None:
            raise ValueError("it is not in database_registry.yaml")
        store = Store(key, entry, self.env)
        try:
            await store.open()
        except Exception as exc:
            if self.go:
                raise ValueError(
                    f"the database at {store.host} did not let us in ({type(exc).__name__}): "
                    "check its settings in the .env file"
                ) from exc
            store.shut = type(exc).__name__
            return store
        wrong = await store.ready(make=self.go)
        if wrong:
            await store.close()
            raise ValueError(wrong)
        return store


def _understood(path: Path, asked: Asked, names: Any, out: Report) -> Optional[Any]:
    """One export, read; or None, with the reason it is not loaded in the report."""
    from orchestrator.services import readings_file as rf
    from orchestrator.services.agent.read_back import _taken_for

    export, why, dates = rf.Export(path, names, _taken_for, asked.zone, asked.dates), "", False
    try:
        export.understand()
        if not export.settled:
            dates = True
            why = "its dates can be read as day/month or as month/day. Say which"
    except rf.NotUnderstood as exc:
        why = str(exc)
        out.unplaced += [{"said": n} for n in exc.unplaced]
    if not why:
        return export
    out.failed += 1
    out.files.append({"name": path.name, "ok": False, "said": [why], "ask_dates": dates})
    return None


async def load(
    points: Sequence[Any],
    entries: Mapping[str, Any],
    asked: Asked,
    *,
    env: Optional[Dict[str, str]] = None,
    say: Callable[[str], None] = lambda _line: None,
) -> Report:
    """Read the exports, say what they hold, and write them when told to (``asked.go``)."""
    from orchestrator.services import readings_file as rf

    out, stores = Report(), _Stores(entries, env or {}, asked.go)
    names = rf.Names.of(points, asked.names)
    counted: Dict[str, Set[str]] = {}
    waiting: Dict[str, List[Row]] = {}
    seen: Set[str] = set()
    barred: Dict[str, str] = {}

    def tell(line: str) -> None:
        out.said.append(line)
        say(line)

    tell(f"Times without a zone are read as {asked.zone} and kept in UTC.\n")
    try:
        for path in rf.files_in(asked.exports):
            export = _understood(path, asked, names, out)
            if export is None:
                tell(f"{path.name}: not loaded: {out.files[-1]['said'][0]}\n")
                continue
            for sensor, at, value in export.readings():
                seen.add(sensor.uuid)
                store = await stores.get(sensor.store)
                if store is None:
                    continue
                if sensor.uuid not in barred:
                    barred[sensor.uuid] = store.bars(sensor.uuid)
                if barred[sensor.uuid]:
                    continue
                counted.setdefault(sensor.store, set()).add(sensor.uuid)
                out.readings += 1
                if asked.go:
                    rows = waiting.setdefault(sensor.store, [])
                    rows.append((sensor.uuid, at, value))
                    if len(rows) >= _AT_A_TIME:
                        await store.write(rows)
                        rows.clear()
            out.unplaced += [
                {"said": s.said, "nearest": names.nearest(s.said)}
                for s in export.series.values()
                if s.sensor is None
            ]
            lines = rf.in_words(export)
            out.files.append({"name": path.name, "ok": True, "said": lines, "ask_dates": False})
            tell("\n".join(lines) + "\n")
        for key, rows in waiting.items():
            if rows:
                await stores.open[key].write(rows)
        await _closing_words(out, tell, stores, counted, barred, points, seen)
    finally:
        for store in stores.open.values():
            if not store.shut:
                await store.close()
    out.sensors = sum(len(s) for s in counted.values())
    return out


async def _closing_words(
    out: Report,
    tell: Callable[[str], None],
    stores: _Stores,
    counted: Dict[str, Set[str]],
    barred: Dict[str, str],
    points: Sequence[Any],
    seen: Set[str],
) -> None:
    """What went where, what could not, and which of the model's sensors had no reading here."""
    out.refused = dict(stores.refused)
    for key, why in stores.refused.items():
        tell(f"Nothing can be written to the store '{key}': {why}.")
    told = {p.uuid: p.label or p.local for p in points}
    for why in sorted(set(barred.values()) - {""}):
        names_of = sorted(told[u] for u, w in barred.items() if w == why)
        tell(f"{len(names_of)} sensors are left out, {why}: {', '.join(names_of[:5])}")
    for key, store in stores.open.items():
        said = f"{store.described()}: {len(counted.get(key, ()))} sensors"
        if stores.go:
            said += f"; it now holds {await store.held(counted.get(key, ())):,} of their readings"
        elif store.shut:
            said += f". It could not be opened ({store.shut}): check its settings in the .env file"
        out.stores.append(said)
        tell(said)
    unseen = sorted(p.label or p.local for p in points if p.uuid not in seen)
    if unseen:
        tell(
            f"{len(unseen)} of the model's {len(points)} sensors are in none of these files: "
            + ", ".join(unseen[:5])
        )
