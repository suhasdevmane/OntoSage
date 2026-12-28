# -*- coding: utf-8 -*-
"""Put a building's exported readings into its database.

    python scripts/load_readings.py millhouse exports/            # says what it would do
    python scripts/load_readings.py millhouse exports/ --go       # and then does it

Give it the building's folder (its model says which sensors there are and where each is stored) and
one or more exports: CSV, tab-separated or Excel, with a column for each sensor, a row for each
reading, or a file for each sensor. It finds the times, turns local time into UTC, matches the
names in the export to the sensors in the model, converts units, and lists what it could not place.
Nothing is written without --go. Loading a file twice changes nothing.

Where a name in the export is not the model's, --list names.csv writes the names that were not
placed. Fill in the second column with the model's name (or leave it empty to skip that one) and
give the list back with --names names.csv.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import socket
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
_AT_A_TIME = 5000
Row = Tuple[str, Any, float]


# ---------------------------------------------------------------- the stores
def _settings_of(entry: Dict[str, Any], env: Dict[str, str]) -> Dict[str, Any]:
    """One store's entry with its ${NAMES} filled in from the building's .env file."""
    from orchestrator.services.admin_config import resolve_env_value

    before = dict(os.environ)
    os.environ.update({k: v for k, v in env.items() if k not in before})
    try:
        return {k: resolve_env_value(v) for k, v in entry.items()}
    finally:
        os.environ.clear()
        os.environ.update(before)


def _env_of(folder: Path, building_id: str, given: Optional[str]) -> Dict[str, str]:
    """The building's settings file. Its values are used and never printed."""
    short = re.sub(r"^bldg(?=\d+$)", "", building_id)
    names = [given] if given else [".env"] if folder.name == "input" else []
    names += [] if given else [f".env.{building_id}", f".env{short}", ".env"]
    for name in names:
        path = Path(name) if Path(name).is_file() else REPO / str(name)
        if path.is_file():
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            pairs = (ln.split("=", 1) for ln in lines if "=" in ln and not ln.startswith("#"))
            return {k.strip(): v.split(" #")[0].strip().strip("\"'") for k, v in pairs}
    return {}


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
        from orchestrator.services.store_names import NARROW, columns_of, layout, problems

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
        self.host = _reachable(str(self.cfg.get("host") or "127.0.0.1"))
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
async def _load(files: Any, given: argparse.Namespace) -> int:
    from orchestrator.services import readings_file as rf
    from orchestrator.services.agent import catalogue
    from orchestrator.services.agent.read_back import _taken_for

    book = await catalogue.Catalogue.load(files.sparql, files.namespace)
    points = list(book.points.values())
    if not points:
        print("The model has no sensor with ref:hasTimeseriesId, so no reading can be placed.")
        return 1
    zone = given.times or files.identity.get("timezone") or files.identity.get("building_timezone")
    if not zone:
        print("building.yaml states no timezone. Add it, or say what the times are in: --times UTC")
        return 1
    names = rf.Names.of(points, rf.names_in(Path(given.names)) if given.names else None)
    env = _env_of(files.folder, files.building_id, given.env)
    stores: Dict[str, Store] = {}
    counted: Dict[str, Set[str]] = {}
    waiting: Dict[str, List[Row]] = {}
    refused: Dict[str, str] = {}
    failed = 0
    lost: List[str] = []
    seen: Set[str] = set()
    barred: Dict[str, str] = {}

    async def store_for(key: str) -> Optional[Store]:
        if key in refused:
            return None
        if key not in stores:
            entry = (files.stores or {}).get(key)
            try:
                if entry is None:
                    raise ValueError("it is not in database_registry.yaml")
                store = Store(key, entry, env)
                try:
                    await store.open()
                except Exception as exc:
                    if given.go:
                        raise ValueError(
                            f"the database at {store.host} did not let us in "
                            f"({type(exc).__name__}): check its settings in the .env file"
                        ) from exc
                    store.shut = type(exc).__name__
                else:
                    wrong = await store.ready(make=given.go)
                    if wrong:
                        raise ValueError(wrong)
                stores[key] = store
            except Exception as exc:
                refused[key] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                return None
        return stores[key]

    print(f"Times without a zone are read as {zone} and kept in UTC.\n")
    for path in rf.files_in(given.exports):
        export = rf.Export(path, names, _taken_for, zone, given.dates or "")
        try:
            export.understand()
        except rf.NotUnderstood as exc:
            failed += 1
            lost += exc.unplaced
            print(f"{path.name}: not loaded: {exc}\n")
            continue
        if not export.settled:
            failed += 1
            print(
                f"{path.name}: not loaded: its dates can be read as day/month or as month/day. "
                "Say which: --dates day-first or --dates month-first\n"
            )
            continue
        for sensor, at, value in export.readings():
            seen.add(sensor.uuid)
            store = await store_for(sensor.store)
            if store is None:
                continue
            if sensor.uuid not in barred:
                barred[sensor.uuid] = store.bars(sensor.uuid)
            if barred[sensor.uuid]:
                continue
            counted.setdefault(sensor.store, set()).add(sensor.uuid)
            if given.go:
                rows = waiting.setdefault(sensor.store, [])
                rows.append((sensor.uuid, at, value))
                if len(rows) >= _AT_A_TIME:
                    await store.write(rows)
                    rows.clear()
        lost += [s.said for s in export.series.values() if s.sensor is None]
        print("\n".join(rf.in_words(export)) + "\n")
    for key, rows in waiting.items():
        if rows:
            await stores[key].write(rows)
    for key, why in refused.items():
        print(f"Nothing can be written to the store '{key}': {why}.")
    told = {p.uuid: p.label or p.local for p in points}
    for why in sorted(set(barred.values()) - {""}):
        names_of = sorted(told[u] for u, w in barred.items() if w == why)
        print(f"{len(names_of)} sensors are left out, {why}: {', '.join(names_of[:5])}")
    for key, store in stores.items():
        said = f"{store.described()}: {len(counted.get(key, ()))} sensors"
        if given.go:
            said += f"; it now holds {await store.held(counted.get(key, ())):,} of their readings"
        elif store.shut:
            said += f". It could not be opened ({store.shut}): check its settings in the .env file"
        if not store.shut:
            await store.close()
        print(said)
    unseen = sorted(p.label for p in points if p.uuid not in seen)
    if unseen:
        shown = ", ".join(unseen[:5])
        print(
            f"{len(unseen)} of the model's {len(points)} sensors are in none of these files: {shown}"
        )
    if lost and given.list:
        n = rf.list_to_fill_in(Path(given.list), lost, names)
        print(f"{n} names to fill in are in {given.list}. Give it back with --names {given.list}")
    elif lost:
        print(f"{len(set(lost))} names were not placed. --list names.csv writes them to fill in.")
    if not given.go:
        print("\nNothing was written to the database. Add --go to load the readings.")
    return 1 if failed or refused or not counted else 0


def main(argv: Optional[List[str]] = None) -> int:
    """Read the exports, say what they hold, and load them when told to."""
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("folder", help="the building's folder, such as input or bldg2")
    ask.add_argument("exports", nargs="+", help="files, or folders of files")
    ask.add_argument("--go", action="store_true", help="write the readings")
    ask.add_argument("--names", help="a two-column list: the export's name, the model's name")
    ask.add_argument("--list", help="write the names that were not placed here, to fill in")
    ask.add_argument("--times", help="the zone of times without one, such as UTC (the building's)")
    ask.add_argument("--dates", choices=("day-first", "month-first"), help="how 03/04/2026 is read")
    ask.add_argument("--env", help="the settings file with the database's address and password")
    given = ask.parse_args(argv)
    from scripts.read_back import open_files

    files = open_files(given.folder)
    if files is None:
        return 2
    from orchestrator.services.readings_file import NotUnderstood

    try:
        return asyncio.run(_load(files, given))
    except (NotUnderstood, OSError) as exc:
        print(f"Stopped: {exc}")
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
