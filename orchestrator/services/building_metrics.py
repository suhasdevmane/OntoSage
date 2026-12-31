"""Live building metrics — answer count/area questions from the graph, not frozen prose.

Every number this returns is computed at call time: sensor/point/zone counts from a live
SPARQL ``COUNT`` against GraphDB, floor areas from the DWG-derived floor-plan manifests.
Nothing is hardcoded, so a figure can never drift out of sync with the ontology the way a
literal in ``capability.yaml`` does.

Portability: scoped to the ACTIVE building's namespace (resolved from ``building_id``), so a
new building is measured from its own triples with no code change. Both the SPARQL executor
and the area provider are injectable, so the snapshot is unit-testable offline.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Collection, Dict, List, Optional, Tuple

from shared.utils import get_logger

logger = get_logger(__name__)

# A building-WIDE inventory / size question. Deliberately narrow: it must name a
# building-scoped inventory noun (sensors/points/devices/cameras/meters) or a
# building-total-area phrase. Per-floor and per-room questions are excluded so they
# keep using the SPARQL/spatial paths that can scope to a floor.
#: A CLASS qualifier may sit between "how many" and the noun — "how many CO2 sensors",
#: "how many air temperature sensors". Requiring the noun to follow immediately meant
#: "How many CO2 sensors are there?" missed this entirely, reached the generated-SPARQL
#: path, came back with a LIMITed 72 rows, and the model divided by RDF-type multiplicity
#: to announce "8 unique CO2 sensors". The graph holds 280 (BUG-431). Two qualifier words
#: are allowed, which covers every Brick class name shape this repo has seen.
_INVENTORY_RE = re.compile(
    r"(how many\s+(?:[A-Za-z0-9][\w.-]*\s+){0,2}(sensors?|points?|devices?|cameras?|meters?"
    r"|floors?|rooms?)"
    r"|(sensor|point|device)\s+count"
    r"|number of\s+(?:[A-Za-z0-9][\w.-]*\s+){0,2}(sensors?|points?|devices?|cameras?"
    r"|floors?|rooms?)"
    r"|total\s+(number of\s+)?(sensors?|points?|devices?|floors?|rooms?)"
    r"|how (big|large|tall) is the building"
    r"|how many floors"
    r"|total\s+(net\s+)?(internal\s+)?floor\s*area"
    r"|total\s+area\s+of\s+the\s+building)",
    re.IGNORECASE,
)

#: A CONDITION qualifier is not a class qualifier, and the census cannot answer it. Counting
#: every sensor in reply to "how many sensors are broken?" is the same failure BUG-427 fixed
#: for calibration: a census answering a question about state. These keep the normal path.
_CONDITION_QUALIFIER_RE = re.compile(
    r"\b(broken|faulty|failed|failing|offline|off-?line|down|dead|stuck|drifting|"
    r"unresponsive|missing|disconnected|overdue|expired|out of service|unserviceable|"
    r"uncalibrated|defective|degraded|alarmed|alarming|in alarm|reporting|silent)\b",
    re.IGNORECASE,
)
# A specific floor/zone/room scope → NOT building-wide; let the normal path handle it.
# A room id is a dotted number standing alone: "PM2.5" is a pollutant, not room 2.5 (BUG-1586),
# and reading it as one sent "how many PM2.5 sensors does the building have?" to a lane that
# answered "one".
_FLOOR_SCOPE_RE = re.compile(
    r"(floor\s*\d|\bzone\b|\broom\b|(?<![A-Za-z\d.])\d{1,2}\.\d{1,2}(?![\d.]))", re.IGNORECASE
)


def is_inventory_count_question(query: str) -> bool:
    """True for building-WIDE count/size questions that must be answered from a live
    SPARQL COUNT / DWG area (e.g. 'how many sensors are there?', 'total floor area').

    Excludes floor/zone/room-scoped questions ('how many sensors on floor 5', 'how many
    rooms on floor 3') — those keep the normal SPARQL/spatial routing so they can scope.
    """
    q = query or ""
    if not _INVENTORY_RE.search(q):
        return False
    if _FLOOR_SCOPE_RE.search(q):
        return False
    # A count of instruments in a CONDITION is not a census of the building (BUG-427).
    # "How many sensors are overdue for calibration?" is a building-wide count question by
    # shape, so this claimed it and routed to the live-metrics grounding, which counts
    # sensors, zones and floors — none of them the number asked for. The condition is
    # declared in the graph on 1,929 sensors and a deterministic SPARQL count returns 194.
    from orchestrator.services.routing_contract import _METROLOGY_RE

    if _METROLOGY_RE.search(q):
        return False
    # Nor a count of instruments in any other CONDITION. The census counts what exists; it
    # cannot filter on state, and answering "how many sensors are broken?" with the total
    # is the same mistake in a different field.
    if _CONDITION_QUALIFIER_RE.search(q):
        return False
    return True


#: "how many CO2 sensors" carries a class qualifier; "how many sensors" does not.
_CLASS_QUALIFIED_RE = re.compile(
    r"\b(?:how many|number of)\s+([A-Za-z0-9][\w.-]*(?:\s+[A-Za-z0-9][\w.-]*)?)\s+"
    r"(sensors?|points?|devices?|cameras?|meters?)\b",
    re.IGNORECASE,
)
#: Words that sit in that slot without naming a class.
_NOT_A_CLASS = frozenset({"the", "a", "an", "of", "these", "those", "many", "other", "such"})


def names_a_specific_class(query: str) -> bool:
    """True when a count question names a KIND of device rather than all of them.

    The building-wide metrics snapshot answers "how many sensors are there?" with the
    building's totals, which is right. Asked "how many CO2 sensors are there?" it answers
    with the same totals — 2,721 — which is not. The class census counts by class and holds
    the correct figure (CO2_Sensor 280), so the qualified form belongs to it.
    """
    m = _CLASS_QUALIFIED_RE.search(query or "")
    if not m:
        return False
    words = [w for w in m.group(1).split() if w.lower() not in _NOT_A_CLASS]
    return bool(words)


SparqlExec = Callable[[str], Awaitable[dict]]
# (floor, area_m2, space_count) per floor
AreaProvider = Callable[[str], List[Tuple[int, float, int]]]

_RDFS = "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
_BRICK = "PREFIX brick: <https://brickschema.org/schema/Brick#>\n"

_CACHE_TTL_S = 300.0


@dataclass
class BuildingMetricsSnapshot:
    """A point-in-time, fully live view of the building's countable facts."""

    total_points: Optional[int] = None
    total_sensors: Optional[int] = None
    zone_count: Optional[int] = None
    floor_count: Optional[int] = None
    #: Which classes the floor count swept in, most specific first: [(local name, n), ...].
    #: A count is only honest if it can say what it counted -- see `_floor_breakdown`.
    floor_kinds: List[Tuple[str, int]] = field(default_factory=list)
    room_count: Optional[int] = None
    sensor_types: List[Tuple[str, int]] = field(default_factory=list)  # (class, count)
    total_area_m2: Optional[float] = None
    per_floor_area: List[Tuple[int, float, int]] = field(default_factory=list)
    # CAVEAT-007: declared-in-ontology vs actually-streaming are different facts.
    # reporting_sensors = DISTINCT declared sensors with at least one stored reading
    # inside the last `reporting_window_h` hours, checked live against every
    # registered time-series backend of the ACTIVE building. None = check unavailable.
    reporting_sensors: Optional[int] = None
    reporting_window_h: int = 24
    generated_at: float = 0.0

    def has_counts(self) -> bool:
        return self.total_points is not None or self.total_sensors is not None

    def has_area(self) -> bool:
        return self.total_area_m2 is not None


class BuildingMetrics:
    """Computes and briefly caches a live :class:`BuildingMetricsSnapshot`."""

    def __init__(
        self,
        sparql_exec: Optional[SparqlExec] = None,
        area_provider: Optional[AreaProvider] = None,
        reporting_provider: Optional[Callable[[int], Awaitable[Optional[int]]]] = None,
    ):
        self._exec = sparql_exec or _default_sparql_exec
        self._areas = area_provider or _default_area_provider
        self._reporting = reporting_provider or _default_reporting_provider
        self._cache: dict[str, BuildingMetricsSnapshot] = {}

    async def snapshot(
        self, building_id: str, namespace: Optional[str] = None
    ) -> BuildingMetricsSnapshot:
        """Return a live snapshot for ``building_id`` (cached ~5 min).

        Never raises: each metric is computed independently and left ``None`` on failure,
        so a degraded GraphDB yields a partial snapshot rather than an error.
        """
        cached = self._cache.get(building_id)
        if cached and (time.monotonic() - cached.generated_at) < _CACHE_TTL_S:
            if cached.reporting_sensors is None and self._reporting is _default_reporting_provider:
                # The freshness scan outlived the answer that started it (BUG-1691) and has
                # since finished in the background: take its figure, do not wait for one.
                hit = _FRESH_CACHE.get(cached.reporting_window_h)
                if hit and hit[1] is not None:
                    cached.reporting_sensors = len(hit[1])
            # Recorded on the CACHED path too. A figure is evidence because a query produced
            # it, not because the query ran in this particular second -- and recording only
            # on a miss would have made the honesty check pass or fail depending on the cache
            # clock, which is the least defensible failure mode available (CAVEAT-769).
            record_snapshot_figures(cached)
            return cached

        ns = namespace or _resolve_namespace(building_id)
        snap = BuildingMetricsSnapshot(generated_at=time.monotonic())

        snap.total_points = await self._count(
            f"{_RDFS}{_BRICK}SELECT (COUNT(DISTINCT ?s) AS ?n) WHERE {{ "
            f"?s a ?t . ?t rdfs:subClassOf* brick:Point . "
            f'FILTER(STRSTARTS(STR(?s), "{ns}")) }}'
        )
        snap.total_sensors = await self._count(
            f"{_RDFS}{_BRICK}SELECT (COUNT(DISTINCT ?s) AS ?n) WHERE {{ "
            f"?s a ?t . ?t rdfs:subClassOf* brick:Sensor . "
            f'FILTER(STRSTARTS(STR(?s), "{ns}")) }}'
        )
        snap.zone_count = await self._count(
            f"{_RDFS}{_BRICK}SELECT (COUNT(DISTINCT ?s) AS ?n) WHERE {{ "
            f"?s a ?t . ?t rdfs:subClassOf* brick:Location . "
            f'FILTER(STRSTARTS(STR(?s), "{ns}")) }}'
        )
        # THE COUNT AND WHAT IT SWEPT IN.
        #
        # This reported "Floors: 8" for a six-storey building, in the same answer as
        # "6,129 m2 across 6 floors" -- two numbers, both correct, describing different
        # things, presented as if they described one.
        #
        # The data was right and Brick was right. `brick:Rooftop` and `brick:Parking_Level`
        # are subclasses of `brick:Floor`/`brick:Storey` in Brick 1.4, the building asserts
        # exactly those specific types, and RDFS inference correctly makes both a
        # brick:Floor. Retyping them -- the obvious fix -- would have made the model LESS
        # accurate to satisfy a count.
        #
        # So the count says what it includes, which is the same remedy this codebase
        # already applies to `Particulate_Matter_Sensor` sweeping in TVOC (CAVEAT-286).
        # Nothing here names a class: the breakdown is read from the graph, so a building
        # with a mezzanine or a basement gets its own vocabulary in the answer.
        snap.floor_kinds = await self._floor_breakdown(ns)
        snap.floor_count = (
            sum(n for _k, n in snap.floor_kinds)
            if snap.floor_kinds
            else await self._count(
                f"{_RDFS}{_BRICK}SELECT (COUNT(DISTINCT ?s) AS ?n) WHERE {{ "
                f'?s a brick:Floor . FILTER(STRSTARTS(STR(?s), "{ns}")) }}'
            )
        )
        snap.room_count = await self._count(
            f"{_RDFS}{_BRICK}SELECT (COUNT(DISTINCT ?s) AS ?n) WHERE {{ "
            f'?s a brick:Room . FILTER(STRSTARTS(STR(?s), "{ns}")) }}'
        )
        snap.sensor_types = await self._sensor_types(ns)

        try:
            floors = self._areas(building_id) or []
            if floors:
                snap.per_floor_area = sorted(floors)
                snap.total_area_m2 = round(sum(a for _, a, _ in floors), 1)
        except Exception as e:
            logger.warning(f"[building_metrics] area provider failed: {e}")

        try:
            snap.reporting_sensors = await self._reporting(snap.reporting_window_h)
        except Exception as e:
            logger.warning(f"[building_metrics] reporting-coverage check failed: {e}")

        self._cache[building_id] = snap
        record_snapshot_figures(snap)
        return snap

    async def _count(self, sparql: str) -> Optional[int]:
        try:
            data = await self._exec(sparql)
            b = _bindings(data)
            if b:
                return int(b[0].get("n", {}).get("value", 0))
        except Exception as e:
            logger.warning(f"[building_metrics] count query failed: {e}")
        return None

    async def _floor_breakdown(self, ns: str) -> List[Tuple[str, int]]:
        """Each thing counted as a floor, under the MOST SPECIFIC class it asserts.

        Grouped by the asserted type rather than the inferred one, so a storey counts once
        as a storey and a rooftop once as a rooftop. Returns [] when nothing can be read,
        and the caller then falls back to the plain count -- an unexplained number beats no
        number, and both beat a wrong one.
        """
        # Grouped by the type the BUILDING ASSERTS, read from the named graphs its own
        # files were loaded into. Inferred triples live outside those, so this returns
        # `Floor x6, Rooftop x1, Parking_Level x1` -- what the author wrote.
        #
        # The first version asked instead for the "most specific" class, via a
        # FILTER NOT EXISTS over subclasses, and returned `Rooftop 1, Parking_Level 1` and
        # NO STOREYS AT ALL. Brick 1.4 asserts `Floor rdfs:subClassOf Storey` AND
        # `Storey rdfs:subClassOf Floor` -- they are mutually subclassed, so neither is
        # ever the most specific and the filter eliminated both. "Most specific" is not a
        # well-defined idea in a hierarchy with a cycle in it, and Brick has one here.
        query = (
            f"{_RDFS}{_BRICK}"
            "SELECT ?t (COUNT(DISTINCT ?s) AS ?n) WHERE { "
            "  GRAPH ?g { ?s a ?t } "
            "  ?s a brick:Floor . "
            "  ?t rdfs:subClassOf* brick:Floor . "
            f'  FILTER(STRSTARTS(STR(?s), "{ns}")) '
            "} GROUP BY ?t ORDER BY DESC(?n)"
        )
        try:
            res = await self._exec(query)
        except Exception as exc:
            logger.warning(f"[building_metrics] floor breakdown failed: {exc}")
            return []
        out: List[Tuple[str, int]] = []
        for b in _bindings(res):
            local = str(b.get("t", {}).get("value", "")).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
            try:
                n = int(b.get("n", {}).get("value", 0))
            except (TypeError, ValueError):
                continue
            if local and n:
                out.append((local, n))

        # Floor and Storey are mutually subclassed in Brick, so a building asserting either
        # means the same thing. Merged rather than listed twice.
        storeys = sum(n for k, n in out if k in ("Floor", "Storey"))
        merged = [(k, n) for k, n in out if k not in ("Floor", "Storey")]
        if storeys:
            merged.insert(0, ("Floor", storeys))
        return merged

    async def _sensor_types(self, ns: str, top: int = 10) -> List[Tuple[str, int]]:
        """Best-effort breakdown by the sensor's declared Brick class (indicative)."""
        q = (
            f"{_RDFS}{_BRICK}SELECT ?t (COUNT(DISTINCT ?s) AS ?n) WHERE {{ "
            f"?s a ?t . ?t rdfs:subClassOf* brick:Sensor . "
            f'FILTER(STRSTARTS(STR(?s), "{ns}")) '
            f"FILTER(STRSTARTS(STR(?t), STR(brick:))) }} "
            f"GROUP BY ?t ORDER BY DESC(?n) LIMIT {top}"
        )
        try:
            data = await self._exec(q)
            out: List[Tuple[str, int]] = []
            for row in _bindings(data):
                cls = row.get("t", {}).get("value", "")
                local = cls.rsplit("#", 1)[-1].rsplit("/", 1)[-1].replace("_", " ")
                n = int(row.get("n", {}).get("value", 0))
                if local and local.lower() != "sensor":
                    out.append((local, n))
            return out
        except Exception as e:
            logger.warning(f"[building_metrics] sensor-type breakdown failed: {e}")
            return []


# ── default providers (production wiring) ────────────────────────────────────


async def _default_sparql_exec(sparql: str) -> dict:
    """Query the active GraphDB repository over the Docker network (async httpx)."""
    import httpx

    from shared.config import settings

    endpoint = (
        f"http://{settings.GRAPHDB_HOST}:{settings.GRAPHDB_PORT}"
        f"/repositories/{settings.GRAPHDB_REPOSITORY}"
    )
    auth = (settings.GRAPHDB_USER, settings.GRAPHDB_PASSWORD) if settings.GRAPHDB_USER else None
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.post(
            endpoint,
            auth=auth,
            data={"query": sparql},
            headers={"Accept": "application/sparql-results+json"},
        )
        r.raise_for_status()
        return r.json()


def _default_area_provider(building_id: str) -> List[Tuple[int, float, int]]:
    """Per-floor (floor, area_m2, space_count) from the DWG/PDF floor-plan manifests."""
    from orchestrator.services.floor_plan_registry import get_floor_plan_registry

    reg = get_floor_plan_registry()
    out: List[Tuple[int, float, int]] = []
    for floor in range(0, 30):  # buildings rarely exceed this; missing floors return None
        try:
            manifest = reg.load_manifest(building_id, floor)
        except Exception:
            manifest = None
        if manifest is None:
            continue
        area = getattr(manifest, "total_area_m2", None)
        spaces = getattr(manifest, "spaces", None) or []
        if area:
            out.append((floor, float(area), len(spaces)))
    return out


def _wide_table_for(storage_key: str, declared: Collection[str] = ()) -> str:
    """The wide table behind a store, from schema discovery.

    It is the one whose columns are named by the sensors ``declared`` for the store, or by uuids.

    Returns "" when it cannot be established, which the caller reports as UNKNOWN freshness
    rather than as zero — an undiscovered table and a silent building are different facts.
    """
    try:
        from orchestrator.services.adapters.registry import adapter_registry

        disc = adapter_registry._discoveries.get(  # noqa: SLF001 - no public accessor yet
            storage_key
        ) or adapter_registry._discoveries.get(
            str(storage_key).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
        )
        schema = getattr(disc, "schema", None)
        tables = list(getattr(schema, "tables", []) or [])
        if not tables:
            return ""
        # The wide table is the one whose COLUMNS are sensors. Picking the largest table
        # would pick whichever happens to have most rows, which is not the same question.
        import re as _re

        shape = _re.compile(
            r"^[0-9A-Za-z]{8}-[0-9A-Za-z]{4}-[0-9A-Za-z]{4}-[0-9A-Za-z]{4}-[0-9A-Za-z]{12}$"
        )
        best, best_n = "", 0
        for t in tables:
            cols = [c[0] for c in (getattr(schema, "columns", {}) or {}).get(t, [])]
            n = sum(1 for c in cols if str(c) in declared or shape.match(str(c)))
            if n > best_n:
                best, best_n = t, n
        return best
    except Exception as exc:
        logger.debug(f"[building_metrics] wide-table discovery unavailable: {exc}")
        return ""


async def reporting_uuids_by_store(window_hours: int = 24) -> Optional[Dict[str, set]]:
    """``{storage key: declared uuids with a reading in the last window_hours}``.

    Building-agnostic: the declared uuid→storage mapping comes from the ACTIVE
    building's sensor-map cache (``settings.SENSOR_MAP_PATH``), and each storage
    key resolves through the adapter registry — the same config-driven routing the
    SQL pipeline uses. Never raises; returns ``None`` when the check can't run.

    Freshness is computed PER UUID, never per table (CAVEAT-233). A table-level
    ``MAX(datetime)`` would call a store live when a single sensor in it is: bldg1's
    ``noise_data`` has a table max of "now" and one current stream out of 236.

    Exposed as a map rather than a count so every surface that reports coverage can report
    the matching freshness beside it, from the one measurement — see
    :func:`_default_reporting_provider` for the count the metrics block uses.
    """
    import json
    from pathlib import Path

    from shared.config import settings

    try:
        smap = json.loads(Path(settings.SENSOR_MAP_PATH).read_text(encoding="utf-8"))
    except Exception:
        return None

    declared: dict[str, set] = {}  # storage key -> declared uuids
    for v in smap.values():
        if isinstance(v, dict) and v.get("uuid") and v.get("storage"):
            declared.setdefault(str(v["storage"]), set()).add(str(v["uuid"]))
    if not declared:
        return None

    try:
        from orchestrator.services.adapters.registry import adapter_registry
    except Exception:
        return None
    if not adapter_registry.is_available:
        return None

    # A store appears in this map only if its probe SUCCEEDED. Absent means "not measured",
    # which the callers must not render as zero: an unreachable datasource would otherwise be
    # indistinguishable from a building whose sensors have all gone quiet.
    by_store: Dict[str, set] = {}
    # Created per call: a module-level semaphore binds to the first event loop that waits on it.
    slots = asyncio.Semaphore(4)

    async def _probe(storage_key: str, uuids: set) -> None:
        try:
            adapter = adapter_registry.get(storage_key)
            if adapter is None or not hasattr(adapter, "execute_query"):
                return
            table = getattr(adapter, "table", None)
            if table:  # narrow (uuid, datetime, value) table — each series' newest row
                # A series has a reading in the window exactly when its NEWEST one is in it, and
                # the (uuid, datetime) key gives the newest without reading the window's rows.
                # Reading them took 41 s on one table of 512 series and filled the database's
                # cache while the questions behind it waited; this takes 0.13 s, same series.
                sql = (
                    f"SELECT `uuid` FROM `{table}` GROUP BY `uuid` "
                    f"HAVING MAX(`datetime`) >= NOW() - INTERVAL {int(window_hours)} HOUR"
                )
                async with slots:
                    res = await adapter.execute_query(sql)
                if res.success:
                    fresh = {str(r.get("uuid")) for r in res.data} & uuids
                    by_store.setdefault(storage_key, set()).update(fresh)
            else:  # wide table — uuids are COLUMNS; sample recent rows
                # The table name comes from schema DISCOVERY, not from a literal. `sensor_data`
                # was hardcoded here, which is a building literal in core code (contract rule 3)
                # and silently wrong for any building whose wide table is named differently.
                wide = _wide_table_for(storage_key, uuids)
                if not wide:
                    logger.warning(
                        f"[building_metrics] no wide table discovered for '{storage_key}'; "
                        "freshness for this store is UNKNOWN rather than zero"
                    )
                    return
                sql = (
                    f"SELECT * FROM `{wide}` "
                    f"WHERE `datetime` >= NOW() - INTERVAL {int(window_hours)} HOUR "
                    "ORDER BY `datetime` DESC LIMIT 25"
                )
                async with slots:
                    res = await adapter.execute_query(sql)
                if res.success:
                    seen: set = set()
                    for row in res.data:
                        seen |= {k for k, val in row.items() if val is not None}
                    by_store.setdefault(storage_key, set()).update(seen & uuids)
        except Exception as e:
            logger.warning(f"[building_metrics] reporting check failed for '{storage_key}': {e}")

    # CONCURRENTLY, a few at a time (BUG-1691). The stores were probed one after another:
    # measured on bldg1 2026-11-05, 21 stores took 64.7 s cold (occupancy 22.5 s, noise 15.9 s,
    # floors 0-4 11.8 s), and the inventory answer waited for all of it. Four at once keeps
    # the total near the slowest store without opening twenty-one scans on the database.
    await asyncio.gather(*(_probe(k, u) for k, u in declared.items()))
    return by_store


#: (window_hours) -> (monotonic stamp, flattened fresh-uuid set). The measurement costs one
#: query per store, which is cheap for a page render and far too expensive per chat turn --
#: the coverage schema is rebuilt on every deliberate/diagnosis request.
_FRESH_CACHE: Dict[int, Tuple[float, Optional[set]]] = {}
_FRESH_TTL_S = 300.0
#: One measurement in flight per window, shared by every caller. A caller that stops waiting
#: does not cancel it: the scan finishes in the background and fills the cache, so the next
#: question within the TTL gets the figure instead of starting another full scan.
_FRESH_INFLIGHT: Dict[int, "asyncio.Future[Optional[set]]"] = {}


async def fresh_uuids(window_hours: int = 24, timeout_s: float = 20.0) -> Optional[set]:
    """Every declared uuid with a reading inside the window, flattened and CACHED.

    Returns ``None`` when the check cannot run (no sensor map, no adapters) or did not finish
    within ``timeout_s``. Callers must treat ``None`` as "no freshness information", NEVER as
    "nothing is fresh" -- reading an unavailable measurement as an empty one would silently mark
    every sensor in the building stale, which is the degrade-to-a-legal-value failure this
    codebase keeps paying for. A timed-out measurement keeps running and is cached when done.
    """
    import time

    hit = _FRESH_CACHE.get(window_hours)
    if hit and (time.monotonic() - hit[0]) < _FRESH_TTL_S:
        return hit[1]
    task = _FRESH_INFLIGHT.get(window_hours)
    if task is None or task.done():
        task = asyncio.ensure_future(_measure_fresh(window_hours))
        _FRESH_INFLIGHT[window_hours] = task
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout_s)
    except asyncio.TimeoutError:
        logger.info(
            f"[building_metrics] freshness still measuring after {timeout_s:.0f}s — "
            "answering without it; the result is cached when the scan completes"
        )
        return None
    except Exception as exc:
        logger.debug(f"[building_metrics] freshness unavailable: {exc}")
        return None


async def _measure_fresh(window_hours: int) -> Optional[set]:
    """One full measurement, flattened and cached. None (unavailable) stays None, never empty."""
    import time

    try:
        by_store = await reporting_uuids_by_store(window_hours)
    except Exception as exc:
        logger.debug(f"[building_metrics] freshness unavailable: {exc}")
        by_store = None
    flat = None if by_store is None else (set().union(*by_store.values()) if by_store else set())
    _FRESH_CACHE[window_hours] = (time.monotonic(), flat)
    return flat


#: How long an inventory answer waits for the freshness figure (BUG-1691).
_REPORTING_WAIT_S = 15.0


async def _default_reporting_provider(window_hours: int = 24) -> Optional[int]:
    """Total DISTINCT declared sensors reporting inside the window (the snapshot's number).

    Bounded and shared (BUG-1691): "How many floors does the building have?" waited 96 s
    on a cold scan of every store before saying "8". The figure is a footnote to the
    inventory, so the answer goes out without it when the scan is slow, and the scan's result
    is cached for the next question.
    """
    flat = await fresh_uuids(window_hours, timeout_s=_REPORTING_WAIT_S)
    return None if flat is None else len(flat)


def _resolve_namespace(building_id: str) -> str:
    """Active building's ontology namespace; falls back to the process-global default."""
    try:
        from orchestrator.services.building_context import resolve_building_context

        return resolve_building_context(building_id).namespace
    except Exception:
        from shared.config import settings

        return settings.BUILDING_NAMESPACE


def _bindings(data: dict) -> list:
    if not isinstance(data, dict):
        return []
    res = data.get("results", {})
    if isinstance(res, dict):
        b = res.get("bindings", [])
        return b if isinstance(b, list) else []
    return []


#: The source name this lane's figures are filed under in the turn's evidence record.
EVIDENCE_SOURCE = "building_metrics"


def snapshot_figures(snap: BuildingMetricsSnapshot) -> Dict[str, float]:
    """Every figure this snapshot computed, as ``{field: number}``.

    Pure, so the contract between what is COUNTED and what is RECORDED can be pinned by a
    unit test rather than inferred from a live turn. Field names come from the snapshot and
    from the graph (a Brick class local name) -- never from the rendered prose, which would
    let the answer vouch for itself.

    Keys are omitted rather than zeroed when a metric could not be computed: ``None`` means
    the query failed, and filing it as 0 would offer the binder a figure the building never
    produced.
    """
    out: Dict[str, float] = {}

    def put(name: str, value) -> None:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[name] = float(value)

    put("points_described", snap.total_points)
    put("sensors_declared", snap.total_sensors)
    put("zones", snap.zone_count)
    put("floors", snap.floor_count)
    put("rooms", snap.room_count)
    put("streams_reporting", snap.reporting_sensors)
    put("reporting_window_hours", snap.reporting_window_h)
    put("mapped_area_m2", snap.total_area_m2)
    if snap.per_floor_area:
        put("mapped_floors", len(snap.per_floor_area))
        for floor, area, spaces in snap.per_floor_area:
            put(f"floor_{floor}_area_m2", area)
            put(f"floor_{floor}_spaces", spaces)
        put("mapped_spaces", sum(s for _f, _a, s in snap.per_floor_area))
    # The breakdown the answer names: "6 storeys plus 1 rooftop". Each part is a COUNT the
    # graph returned, so each part is evidence -- and the storey subtotal is stated in the
    # prose while living in no single field, which is exactly how it came to look invented.
    storeys = sum(n for k, n in snap.floor_kinds if k in ("Floor", "Storey"))
    if storeys:
        put("storeys", storeys)
    for kind, n in snap.floor_kinds:
        put(f"floor_kind_{kind}", n)
    for cls, n in snap.sensor_types:
        put(f"sensor_type_{str(cls).replace(' ', '_')}", n)
    return out


def record_snapshot_figures(snap: BuildingMetricsSnapshot) -> None:
    """File this snapshot's counts as evidence for the turn that asked for it (CAVEAT-769).

    Never raises. A building's answer must not fail because the honesty record could not be
    written -- the binder degrades to record-only when it cannot see evidence, which is the
    safe direction, and an exception here would be the unsafe one.
    """
    try:
        from orchestrator.services.evidence import computed

        computed.record(EVIDENCE_SOURCE, snapshot_figures(snap))
    except Exception as e:  # pragma: no cover - defensive
        logger.debug(f"[building_metrics] evidence recording skipped: {e}")


def asked_figure_lead(snap: BuildingMetricsSnapshot, building_name: str, question: str) -> str:
    """The one figure a count question asked for, as a first line, or "" (BUG-1595).

    "How many floors does the building have?" was answered with seven figures, the floors fifth
    and stated as "8" (six storeys plus a rooftop and a parking level). The figure asked for comes
    first, in the words of the question; the full block stays beneath it.
    """
    q = (question or "").lower()
    if re.search(r"\bhow many\s+(?:floors|storeys|stories|levels)\b|\bnumber of floors\b", q):
        if snap.floor_count is None:
            return ""
        storeys = sum(n for k, n in snap.floor_kinds if k in ("Floor", "Storey"))
        extra = snap.floor_count - storeys if storeys else 0
        if storeys and extra > 0:
            return (
                f"**{building_name} has {storeys} storeys.** Its model also counts "
                f"{extra} other level{'s' if extra != 1 else ''} (such as a rooftop or parking "
                f"level) as floors, {snap.floor_count} in all."
            )
        return f"**{building_name} has {snap.floor_count} floors.**"
    if re.search(r"\bhow many\s+rooms\b|\bnumber of rooms\b", q) and snap.room_count is not None:
        return f"**{building_name} has {snap.room_count:,} rooms** in its model."
    if (
        re.search(r"\bhow many\s+sensors\b|\bnumber of sensors\b", q)
        and snap.total_sensors is not None
    ):
        return f"**{snap.total_sensors:,} sensors are declared** in {building_name}'s model."
    return ""


def render_metrics_block(
    snap: BuildingMetricsSnapshot, building_name: str, question: str = ""
) -> str:
    """Render the snapshot as an authoritative, human-readable markdown block.

    Every reader sees this block, so it is worded for someone who has never heard of an
    ontology, a triple or a "point" (2026-09-17 user decision): the source is named as the
    building's own model, and the point count as the readings and settings it describes.
    """
    # Recorded here as well as in `snapshot`, so "every figure this block states was filed as
    # evidence" is true of the RENDER and not only of the fetch. A caller that assembles a
    # snapshot itself still gets a bindable answer, and a repeat record overwrites.
    record_snapshot_figures(snap)
    lead = asked_figure_lead(snap, building_name, question)
    lines = ([lead, ""] if lead else []) + [
        f"**Live building figures for {building_name}** "
        "(computed now from the building's own model):"
    ]
    if snap.total_points is not None:
        lines.append(
            f"- Readings and settings described in the building model: "
            f"**{snap.total_points:,}**"
        )
    if snap.total_sensors is not None:
        # CAVEAT-007: never present the ontology count as operational reality —
        # say what is DECLARED and, when known, how many actually reported data.
        sensors_line = f"- Sensors declared in the building model: **{snap.total_sensors:,}**"
        lines.append(sensors_line)
        if snap.reporting_sensors is not None:
            # SAYS WHAT IT COUNTS. This read "Sensors that reported data in the last 24 h:
            # 2,763" directly beneath "Sensors declared in the building model: 2,720" --
            # more instruments reporting than exist.
            #
            # Neither number was wrong; they count different UNITS. The declared figure
            # counts SUBJECTS typed brick:Sensor. The reporting figure counts timeseries
            # UUIDS, and a sensor may carry more than one reference: this building has
            # 2,720 sensors against 2,780 uuids attached to them, and 2,841 uuids in the
            # graph. A stream is not an instrument, and putting the two on adjacent lines
            # with the same noun invited exactly the reading it got.
            lines.append(
                f"- Data streams that reported in the last {snap.reporting_window_h} h: "
                f"**{snap.reporting_sensors:,}** (live check across the connected "
                f"databases — a sensor can carry more than one stream, so this is not "
                f"comparable to the sensor count above)"
            )
    if snap.zone_count is not None:
        lines.append(f"- Zones / locations: **{snap.zone_count:,}**")
    if snap.floor_count is not None:
        # Named, when the count is not all storeys. "Floors: 8" beside "across 6 floors"
        # in the same answer is not a rounding difference; it is two questions answered as
        # though they were one.
        extra = [(k, n) for k, n in snap.floor_kinds if k not in ("Floor", "Storey")]
        if extra:
            storeys = sum(n for k, n in snap.floor_kinds if k in ("Floor", "Storey"))
            others = ", ".join(
                f"{n} {k.replace('_', ' ').lower()}" + ("s" if n > 1 else "") for k, n in extra
            )
            lines.append(
                f"- Floors: **{snap.floor_count}** — {storeys} storey"
                f"{'s' if storeys != 1 else ''} plus {others} "
                f"(the building model counts these as floors)"
            )
        else:
            lines.append(f"- Floors: **{snap.floor_count}**")
    if snap.room_count is not None:
        lines.append(f"- Rooms: **{snap.room_count:,}**")
    if snap.total_area_m2 is not None:
        floors = len(snap.per_floor_area)
        lines.append(
            f"- Mapped floor area: **{snap.total_area_m2:,.0f} m²** across {floors} floors"
        )
    if snap.sensor_types:
        top = ", ".join(f"{name} ({n})" for name, n in snap.sensor_types[:6])
        lines.append(f"- Most common sensor types: {top}")
    return "\n".join(lines)


# Process-wide singleton (mirrors the repo's other service singletons).
_instance: Optional[BuildingMetrics] = None


def get_building_metrics() -> BuildingMetrics:
    global _instance
    if _instance is None:
        _instance = BuildingMetrics()
    return _instance
