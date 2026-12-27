"""Direct, read-only access to the active building's graph and reading stores.

This is the benchmark's own path to the data. It deliberately repeats a little of what
OntoSage's adapters do, because a key read through OntoSage's code would agree with OntoSage's
answer whenever that code is wrong.

Stores are UTC (BUG-403); every session here is pinned to ``+00:00`` and every bound passed in
is a naive UTC datetime.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO = Path(__file__).resolve().parents[2]

PREFIXES = """
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX brick: <https://brickschema.org/schema/Brick#>
PREFIX ref: <https://brickschema.org/schema/Brick/ref#>
PREFIX rec: <https://w3id.org/rec#>
"""

#: Explicit statements only. Counting through the inference closure reports thousands of
#: subjects that no file names (CAVEAT-530).
EXPLICIT = "FROM <http://www.ontotext.com/explicit>"

_ENV_REF = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")

#: Host names that mean "the database server" from inside a container and nothing on the host.
_CONTAINER_HOSTS = {"host.docker.internal", "mysql", "demo-mysql", "mysql-db", "db"}


def local_name(iri: str) -> str:
    """The part of an IRI after its last ``#`` or ``/``."""
    for sep in ("#", "/"):
        if sep in iri:
            return iri.rsplit(sep, 1)[-1]
    return iri


def load_env(path: Path) -> Dict[str, str]:
    """Read ``KEY=value`` lines from an env file; comments and blanks are skipped."""
    env: Dict[str, str] = {}
    if not path.is_file():
        return env
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip()
    return env


def _expand(value: Any, env: Dict[str, str]) -> Any:
    """Resolve ``${VAR}`` and ``${VAR:-default}`` in a registry value."""
    if not isinstance(value, str):
        return value

    def repl(match: "re.Match[str]") -> str:
        name, default = match.group(1), match.group(2)
        return env.get(name, os.environ.get(name, default if default is not None else ""))

    return _ENV_REF.sub(repl, value)


def covered_days(counts: Sequence[Tuple[str, int]], min_rows: int) -> List[str]:
    """The days with at least ``min_rows`` rows, or four fifths of a usual day when that is less."""
    if not counts:
        return []
    usual = sorted(c for _, c in counts)[len(counts) // 2]
    enough = min(min_rows, max(20, 0.8 * usual))
    return [day for day, c in counts if c >= enough]


class Graph:
    """A SPARQL endpoint queried over HTTP."""

    def __init__(self, url: str, repository: str, timeout: int = 180):
        self.endpoint = f"{url.rstrip('/')}/repositories/{repository}"
        self.timeout = timeout

    def select(self, query: str) -> List[Dict[str, str]]:
        """Run a SELECT and return one dict of plain values per row."""
        req = urllib.request.Request(
            self.endpoint,
            data=urllib.parse.urlencode({"query": PREFIXES + query}).encode(),
            headers={"Accept": "application/sparql-results+json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # nosec B310 - local URL
            payload = json.load(resp)
        cols = payload["head"]["vars"]
        return [{c: b[c]["value"] for c in cols if c in b} for b in payload["results"]["bindings"]]


class Stores:
    """The building's registered reading stores, read with plain SQL.

    Only MySQL wide and narrow tables are read today. A series in any other store type raises
    ``UnsupportedStore`` so the generator can count and report what it could not key, instead of
    keying it wrongly.
    """

    def __init__(self, registry: Dict[str, Any], env: Dict[str, str], db_host: Optional[str]):
        self._registry = registry
        self._env = env
        self._db_host = db_host
        self._conns: Dict[Tuple[str, int, str], Any] = {}
        self._columns: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}

    @classmethod
    def from_building(
        cls, building_dir: Path, env: Dict[str, str], db_host: Optional[str]
    ) -> "Stores":
        """Load ``database_registry.yaml`` from the building's input folder."""
        import yaml

        path = building_dir / "database_registry.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls(data.get("databases") or {}, env, db_host)

    # -- connections ---------------------------------------------------------------------

    def _entry(self, store: str) -> Dict[str, Any]:
        entry = self._registry.get(store)
        if not isinstance(entry, dict):
            raise UnsupportedStore(f"store {store!r} is not in the registry")
        kind = str(entry.get("type", "")).lower()
        if kind not in ("mysql", "mysql_narrow"):
            raise UnsupportedStore(f"store {store!r} has type {kind!r}; only MySQL is keyed")
        return {k: _expand(v, self._env) for k, v in entry.items()}

    def _conn(self, entry: Dict[str, Any]) -> Any:
        import pymysql

        host = str(entry.get("host") or "127.0.0.1")
        if self._db_host and host in _CONTAINER_HOSTS:
            host = self._db_host
        port = int(entry.get("port") or 3306)
        database = str(entry.get("database") or self._env.get("MYSQL_DATABASE", ""))
        key = (host, port, database)
        if key not in self._conns:
            self._conns[key] = pymysql.connect(
                host=host,
                port=port,
                user=str(entry.get("user") or self._env.get("MYSQL_USER", "")),
                password=str(entry.get("password") or self._env.get("MYSQL_PASSWORD", "")),
                database=database,
                init_command="SET time_zone='+00:00'",
                autocommit=True,
            )
        conn = self._conns[key]
        conn.ping(reconnect=True)
        return conn

    def _shape(self, store: str, uuid: str) -> Tuple[Any, str, str, str, Tuple[Any, ...]]:
        """Return (connection, table, time column, value expression, uuid parameters)."""
        entry = self._entry(store)
        conn = self._conn(entry)
        kind = str(entry.get("type", "")).lower()
        table = str(entry.get("table") or "sensor_data")
        cols = self._table_columns(conn, table)
        names = [c for c, _ in cols]
        time_col = next((c for c, t in cols if "date" in t or "time" in t), names[0])
        if kind == "mysql_narrow" or "uuid" in names:
            return conn, table, time_col, "`value`", (uuid,)
        if uuid not in names:
            raise UnsupportedStore(f"series {uuid} has no column in {table}")
        return conn, table, time_col, f"`{uuid}`", ()

    def _table_columns(self, conn: Any, table: str) -> List[Tuple[str, str]]:
        key = (str(conn.db), table)
        if key not in self._columns:
            with conn.cursor() as cur:
                cur.execute(f"SHOW COLUMNS FROM `{table}`")  # nosec B608 - registry name
                self._columns[key] = [(r[0], str(r[1]).lower()) for r in cur.fetchall()]
        return self._columns[key]

    # -- reads ---------------------------------------------------------------------------

    def stats(self, uuid: str, store: str, start: datetime, end: datetime) -> Dict[str, Any]:
        """Count, mean, min and max of a series over ``[start, end)`` in UTC."""
        conn, table, tcol, val, params = self._shape(store, uuid)
        where = "uuid=%s AND " if params else ""
        sql = (
            f"SELECT COUNT({val}), AVG({val}), MIN({val}), MAX({val}) FROM `{table}` "  # nosec B608
            f"WHERE {where}`{tcol}` >= %s AND `{tcol}` < %s"
        )
        with conn.cursor() as cur:
            cur.execute(sql, params + (start, end))
            n, mean, low, high = cur.fetchone()
        return {
            "n": int(n or 0),
            "mean": None if mean is None else float(mean),
            "min": None if low is None else float(low),
            "max": None if high is None else float(high),
        }

    def days(self, uuid: str, store: str, min_rows: int = 200) -> List[str]:
        """ISO dates (UTC) on which the series holds at least ``min_rows`` rows.

        A series stored every ten minutes has 144 rows on a whole day and never reached 300, so
        no question about a period was drawn for a building that stores so: for such a series it
        is four fifths of what one of its days usually holds.
        """
        return covered_days(self._per_day(uuid, store), min_rows)

    def rows_a_day(self, uuid: str, store: str) -> int:
        """How many rows one of the series' days usually holds; 0 for a series without any."""
        counts = sorted(c for _, c in self._per_day(uuid, store))
        return counts[len(counts) // 2] if counts else 0

    def _per_day(self, uuid: str, store: str) -> List[Tuple[str, int]]:
        conn, table, tcol, val, params = self._shape(store, uuid)
        where = "WHERE uuid=%s AND" if params else "WHERE"
        sql = (
            f"SELECT DATE(`{tcol}`) d, COUNT({val}) c FROM `{table}` {where} {val} IS NOT NULL "  # nosec B608
            f"GROUP BY d ORDER BY d"
        )
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return [(str(d), int(c)) for d, c in cur.fetchall()]

    def first_row(self, uuid: str, store: str) -> Optional[datetime]:
        """The time of the earliest non-null reading of a series, or None."""
        conn, table, tcol, val, params = self._shape(store, uuid)
        where = "WHERE uuid=%s AND" if params else "WHERE"
        sql = f"SELECT MIN(`{tcol}`) FROM `{table}` {where} {val} IS NOT NULL"  # nosec B608
        with conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
        return row[0] if row else None

    def values(self, uuid: str, store: str, start: datetime, end: datetime) -> List[float]:
        """Every non-null reading of a series in ``[start, end]`` in UTC, oldest first."""
        conn, table, tcol, val, params = self._shape(store, uuid)
        where = "uuid=%s AND " if params else ""
        sql = (
            f"SELECT {val} FROM `{table}` WHERE {where}`{tcol}` >= %s AND `{tcol}` <= %s "  # nosec B608
            f"AND {val} IS NOT NULL ORDER BY `{tcol}`"
        )
        with conn.cursor() as cur:
            cur.execute(sql, params + (start, end))
            return [float(r[0]) for r in cur.fetchall()]

    def close(self) -> None:
        """Close every open connection."""
        for conn in self._conns.values():
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass
        self._conns.clear()


class UnsupportedStore(Exception):
    """A series lives somewhere this benchmark cannot read directly."""


class Building:
    """Identity, graph and stores of the building whose files are active."""

    def __init__(
        self,
        building_dir: Path,
        env_file: Path,
        graph_url: str = "http://127.0.0.1:7200",
        db_host: Optional[str] = "127.0.0.1",
    ):
        import yaml

        self.dir = building_dir
        self.env = load_env(env_file)
        meta = yaml.safe_load((building_dir / "building.yaml").read_text(encoding="utf-8")) or {}
        self.building_id = str(meta.get("building_id") or self.env.get("BUILDING_ID", ""))
        self.name = str(meta.get("building_name") or meta.get("name") or self.building_id)
        self.namespace = str(meta.get("ontology_namespace") or "")
        self.timezone = str(meta.get("timezone") or self.env.get("BUILDING_TIMEZONE") or "UTC")
        repository = self.env.get("GRAPHDB_REPOSITORY") or "bldg"
        self.graph = Graph(graph_url, repository)
        self.stores = Stores.from_building(building_dir, self.env, db_host)

    @classmethod
    def active(cls, repo: Path = REPO, **kwargs: Any) -> "Building":
        """The building whose ``input/`` folder and ``.env`` are in place."""
        building_dir = repo / "input"
        env_file = repo / ".env"
        if not (building_dir / "building.yaml").is_file() or not env_file.is_file():
            raise SystemExit(
                "No building is active (input/building.yaml or .env is missing). "
                "Activate one first; see 'Run building N' in CLAUDE.md."
            )
        return cls(building_dir, env_file, **kwargs)
