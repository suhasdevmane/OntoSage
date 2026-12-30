# -*- coding: utf-8 -*-
"""
onboarding_report.py — the unseen-building guarantee, machine-checked (V5-T32).

Answers one question for any building, connected or half-connected:
**which capabilities are unlocked right now, and for the locked ones, exactly
what is missing?** Nothing here is advisory prose — each capability declares
its prerequisites, the gatherer measures them against the LIVE building, and
the report names the specific missing artefact ("no events_data source in
database_registry.yaml") rather than a vague "not configured".

Capability prerequisites follow the three data shapes from the V5 spec:

  S1 scalar time-series  sensor triples (ref:hasTimeseriesId + ref:storedAt)
                         + rows in a registered DB
  S2 interval/events     an `events` table + a registered events_data source, or a register
                         of the same records in the graph
  S3 registers           dated records as triples (e.g. ComplianceCheck)

plus two non-data prerequisites the pillars actually need:

  history depth          DETECT needs ≥2 days per point (profiles + peers);
                         PREDICT needs ≥2 days, and its seasonal tier only
                         earns its keep past ~2 weeks — stated honestly
                         rather than pretending a fresh building can forecast
  geometry               route finding needs DWG-derived adjacency, not just
                         a PDF page

``build_unlock_report`` is a pure function over measured facts so it is
unit-testable offline; ``gather_facts`` does the live measuring.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from shared.utils import get_logger

logger = get_logger(__name__)

UNLOCKED, PARTIAL, LOCKED = "unlocked", "partial", "locked"


@dataclass
class CapabilityStatus:
    name: str
    shape: str  # S1 | S2 | S3 | geometry | policy
    state: str  # unlocked | partial | locked
    why: str
    missing: List[str] = field(default_factory=list)
    example_question: str = ""


#: (capability, shape, example question) — the closed list a building unlocks
CAPABILITIES = (
    ("readings", "S1", "What is the temperature in <room>?"),
    ("ranking", "S1", "Which room is quietest right now?"),
    ("predict", "S1", "Which room will have the lowest CO2 tomorrow?"),
    ("detect", "S1", "Any anomalies this week?"),
    ("diagnose", "S1", "Why was floor 2 freezing on Tuesday?"),
    ("bookings", "S2", "Which rooms are free this afternoon?"),
    ("workorders", "S2", "How many open work orders are there?"),
    ("access_counts", "S2", "How busy was the main entrance this morning?"),
    ("compliance_register", "S3", "Which compliance checks are overdue?"),
    ("wayfinding", "geometry", "Directions to <room> from <room>"),
    ("privacy_policies", "policy", "(governs every answer — role-based access)"),
)

#: What each kind of record is called in the events store, in the graph, and by people.
_RECORDS = {
    "bookings": ("booking", "Booking", "booking"),
    "workorders": ("workorder", "WorkOrder", "work order"),
    "access_counts": ("access", "", ""),
}

_NO_READINGS = (
    "a list of sensors (Model from lists) and an export of their readings (Readings): a sensor "
    "counts when it is in the model and has readings"
)

#: The names of what is measured, where the modality's own name is not what people say.
_CALLED = {"co2": "CO2", "pm25": "PM2.5", "pm2_5": "PM2.5", "pm10": "PM10", "tvoc": "TVOC"}


#: What to ask of the rooms, by what is measured in them. The first that the building has is used.
_ASKED_OF_ROOMS = (
    ("temperature", "is warmest", "temperature"),
    ("co2", "has the highest CO2", "CO2"),
    ("noise", "is quietest", "noise level"),
    ("humidity", "is most humid", "humidity"),
    ("occupancy", "is busiest", "number of people"),
)


def _example(name: str, example: str, modalities: List[str]) -> str:
    """The example question, about something this building measures."""
    held = next((a for a in _ASKED_OF_ROOMS if a[0] in modalities), None)
    if held is None:
        return example
    _m, compared, called = held
    return {
        "readings": f"What was the {called} in <room> yesterday?",
        "ranking": f"Which room {compared} right now?",
        "predict": f"What will the {called} in <room> be tomorrow?",
    }.get(name, example)


def _count(n: int, one: str, more: str = "") -> str:
    return f"{n:,} {one if n == 1 else more or one + 's'}"


def _measured(modalities: List[str]) -> str:
    """', of temperature, CO2 and 3 more': what the sensors measure."""
    named = [_CALLED.get(m, m.replace("_", " ")) for m in modalities]
    if not named:
        return ""
    shown = named if len(named) <= 5 else named[:4] + [f"{len(named) - 4} more"]
    return " of " + (
        " and ".join(shown) if len(shown) < 3 else ", ".join(shown[:-1]) + f" and {shown[-1]}"
    )


#: honest thresholds — a building below these gets PARTIAL, never a silent pass
MIN_HISTORY_DAYS_DETECT = 2.0
MIN_HISTORY_DAYS_PREDICT = 2.0
SEASONAL_QUALITY_DAYS = 14.0


def build_unlock_report(facts: Dict[str, Any]) -> List[CapabilityStatus]:
    """Pure: measured facts → per-capability unlock status with reasons."""
    out: List[CapabilityStatus] = []
    n_points = int(facts.get("backed_points", 0))
    n_spaces = int(facts.get("spaces", 0))
    history_days = float(facts.get("history_days", 0.0))
    modalities = list(facts.get("modalities_with_data", []))
    has_events_source = bool(facts.get("events_source_registered"))
    has_events_rows = int(facts.get("events_rows", 0)) > 0
    event_types = set(facts.get("event_types", []))
    n_register = int(facts.get("compliance_checks", 0))
    in_registers = facts.get("records") or {}
    adjacency_edges = int(facts.get("adjacency_edges", 0))
    n_policies = int(facts.get("access_policies", 0))

    for name, shape, example in CAPABILITIES:
        missing: List[str] = []
        state, why = LOCKED, ""

        if name in ("readings", "ranking", "diagnose"):
            if n_points == 0:
                missing.append(_NO_READINGS)
                why = "no sensor has readings yet"
            else:
                state = UNLOCKED
                why = f"{_count(n_points, 'sensor')} with readings{_measured(modalities)}"
                if name == "ranking" and n_spaces < 2:
                    state, why = PARTIAL, "only one room has readings"
                    missing.append("readings from a second room")
                if name == "diagnose" and not has_events_rows:
                    state = PARTIAL
                    why = "it compares the readings of the time that is asked about"
                    missing.append(
                        "the first search for unusual readings, which adds what else happened then"
                    )

        elif name == "predict":
            if n_points == 0:
                missing.append(_NO_READINGS)
                why = "no readings yet"
            elif history_days < MIN_HISTORY_DAYS_PREDICT:
                state = LOCKED
                why = f"readings over {history_days:.1f} days"
                missing.append(
                    f"{MIN_HISTORY_DAYS_PREDICT:g} days of readings, before which a forecast is a guess"
                )
            elif history_days < SEASONAL_QUALITY_DAYS:
                state = PARTIAL
                why = f"readings over {history_days:.0f} days, so a forecast is rough"
                missing.append(
                    f"about {SEASONAL_QUALITY_DAYS:g} days of readings, to tell one day of the "
                    "week from another"
                )
            else:
                state, why = UNLOCKED, f"readings over {history_days:.0f} days"

        elif name == "detect":
            if n_points == 0:
                missing.append(_NO_READINGS)
                why = "no readings yet"
            elif history_days < MIN_HISTORY_DAYS_DETECT:
                state = LOCKED
                why = f"readings over {history_days:.1f} days"
                missing.append(
                    f"{MIN_HISTORY_DAYS_DETECT:g} days of readings, to know what is usual"
                )
            elif not has_events_source:
                state = PARTIAL
                why = "unusual readings are found when somebody asks, and not kept"
                missing.append("a store for events: events_data in database_registry.yaml (Files)")
            else:
                state, why = (
                    UNLOCKED,
                    f"{_count(n_points, 'sensor')} searched, and what is found is kept",
                )

        elif shape == "S2":
            wanted, cls, called = _RECORDS[name]
            n_records = int(in_registers.get(cls, 0)) if cls else 0
            if n_records:
                state, why = UNLOCKED, f"{_count(n_records, called)} in the register"
            elif has_events_source and wanted in event_types:
                state = UNLOCKED
                why = f"{called} records are kept" if cls else "the doors are counted"
            else:
                state = PARTIAL if has_events_source else LOCKED
                why = "no counts at the doors yet" if not cls else f"no {called} records yet"
                missing.append(
                    f"a register of them (Records), or a database that holds them as '{wanted}' events"
                    if cls
                    else f"a database that holds them as '{wanted}' events (events_data, in Files)"
                )

        elif shape == "S3":
            if n_register == 0:
                missing.append("the register of checks with their due dates (Records)")
                why = "no checks yet"
            else:
                state, why = UNLOCKED, f"{_count(n_register, 'check')} with a due date"

        elif shape == "geometry":
            if adjacency_edges == 0:
                missing.append(
                    "a CAD drawing (.dwg or .dxf) of a floor (Files): a PDF does not say which "
                    "rooms touch"
                )
                why = "it is not known which rooms are next to each other"
            else:
                state = UNLOCKED
                why = f"{_count(adjacency_edges, 'pair')} of rooms that touch"

        elif shape == "policy":
            if n_policies == 0:
                missing.append("rules for each role (Access rules)")
                why = "everybody who can sign in may see everything"
            else:
                state, why = UNLOCKED, f"{_count(n_policies, 'rule')}"

        example = _example(name, example, modalities)
        out.append(
            CapabilityStatus(
                name=name,
                shape=shape,
                state=state,
                why=why,
                missing=missing,
                example_question=example,
            )
        )
    return out


def render_report(building_id: str, facts: Dict[str, Any], statuses: List[CapabilityStatus]) -> str:
    icon = {UNLOCKED: "✅", PARTIAL: "🟡", LOCKED: "⛔"}
    lines = [
        f"# Onboarding report — {building_id}",
        "",
        f"points backed: {facts.get('backed_points', 0)} · spaces: {facts.get('spaces', 0)} · "
        f"history: {float(facts.get('history_days', 0)):.1f} days · "
        f"events rows: {facts.get('events_rows', 0)} · "
        f"register checks: {facts.get('compliance_checks', 0)} · "
        f"policies: {facts.get('access_policies', 0)} · "
        f"adjacency edges: {facts.get('adjacency_edges', 0)}",
        "",
        "| capability | shape | state | why | to unlock |",
        "|---|---|---|---|---|",
    ]
    for s in statuses:
        lines.append(
            f"| {s.name} | {s.shape} | {icon.get(s.state, '?')} {s.state} | {s.why} "
            f"| {'; '.join(s.missing) or '—'} |"
        )
    n_unlocked = sum(1 for s in statuses if s.state == UNLOCKED)
    lines += [
        "",
        f"**{n_unlocked}/{len(statuses)} capabilities unlocked.** "
        "Locked rows name the exact missing artefact — none require code changes.",
        "",
    ]
    return "\n".join(lines)


async def gather_facts(
    building_id: str, namespace: str, sparql_exec=None, adapter_getter=None
) -> Dict[str, Any]:
    """Measure the live building. Every probe degrades to 0, never to a guess."""
    facts: Dict[str, Any] = {
        "backed_points": 0,
        "spaces": 0,
        "history_days": 0.0,
        "modalities_with_data": [],
        "events_source_registered": False,
        "events_rows": 0,
        "event_types": [],
        "compliance_checks": 0,
        "adjacency_edges": 0,
        "access_policies": 0,
        "records": {},
    }
    if sparql_exec is None:  # pragma: no cover - live wiring
        from orchestrator.services.deliberation.live import sparql_exec as sparql_exec
    if adapter_getter is None:  # pragma: no cover - live wiring
        from orchestrator.services.adapters.registry import adapter_registry

        adapter_getter = adapter_registry.get

    # S1 coverage from the capability schema (the same one ARBITER admits on)
    try:
        from orchestrator.services.deliberation.capability_schema import build_schema
        from orchestrator.services.deliberation.coverage_audit import load_modalities

        schema = await build_schema(
            building_id, namespace, sparql_exec, load_modalities(building_id)
        )
        facts["spaces"] = len(schema.spaces)
        modalities = set()
        points = 0
        for sc in schema.spaces:
            for modality, h in (sc.modalities or {}).items():
                if h.get("uuid") and h.get("stored_at"):
                    points += 1
                    modalities.add(modality)
        facts["backed_points"] = points
        facts["modalities_with_data"] = sorted(modalities)
    except Exception as exc:
        logger.warning(f"[onboarding] schema probe failed: {exc}")

    # history depth: ask one adapter for its span
    try:
        from datetime import datetime, timedelta

        from orchestrator.services.deliberation.candidates import Candidate
        from orchestrator.services.deliberation.fetch import fetch_series

        probe = []
        for sc in getattr(schema, "spaces", [])[:3]:
            for modality, h in (sc.modalities or {}).items():
                if h.get("uuid") and h.get("stored_at"):
                    probe.append(
                        Candidate(
                            space_iri=sc.space_iri,
                            label=sc.label,
                            floor=sc.floor,
                            sensors={modality: {"uuid": h["uuid"], "stored_at": h["stored_at"]}},
                        )
                    )
                    break
        if probe:
            mods = sorted({m for c in probe for m in c.sensors})
            series = await fetch_series(
                probe,
                mods,
                window_hours=24 * 60,
                per_uuid_limit=5000,
                adapter_getter=adapter_getter,
            )
            spans = []
            for pts in series.values():
                if len(pts) >= 2:
                    try:
                        a = datetime.fromisoformat(str(pts[0][0])[:19])
                        b = datetime.fromisoformat(str(pts[-1][0])[:19])
                        spans.append((b - a) / timedelta(days=1))
                    except ValueError:
                        continue
            facts["history_days"] = round(max(spans), 2) if spans else 0.0
    except Exception as exc:
        logger.warning(f"[onboarding] history probe failed: {exc}")

    # S2 events
    try:
        adapter = adapter_getter("bldg:events_data")
        facts["events_source_registered"] = adapter is not None
        if adapter is not None:
            res = await adapter.execute_query(
                "SELECT `event_type`, COUNT(*) AS n FROM `events` GROUP BY `event_type`"
            )
            rows = list(getattr(res, "data", None) or getattr(res, "rows", None) or [])
            types, total = [], 0
            for row in rows:
                etype = row.get("event_type") if isinstance(row, dict) else row[0]
                n = int(row.get("n") if isinstance(row, dict) else row[1])
                total += n
                base = str(etype).split(":", 1)[0]
                if base not in types:
                    types.append(base)
            facts["events_rows"] = total
            facts["event_types"] = types
    except Exception as exc:
        logger.warning(f"[onboarding] events probe failed: {exc}")

    # S3 register + policies (graph counts)
    for key, cls in (
        ("compliance_checks", "ComplianceCheck"),
        ("access_policies", "AccessPolicy"),
    ):
        try:
            q = (
                "SELECT (COUNT(?x) AS ?n) WHERE { ?x a "
                f"<http://ontosage.org/capabilities#{cls}> . "
                f'FILTER(STRSTARTS(STR(?x), "{namespace}")) }}'
            )
            res = await sparql_exec(q)
            b = (res or {}).get("results", {}).get("bindings", [])
            facts[key] = int(b[0]["n"]["value"]) if b else 0
        except Exception as exc:
            logger.warning(f"[onboarding] {cls} probe failed: {exc}")

    # S2 records kept as registers in the graph
    try:
        named = " ".join(f"o:{cls}" for _e, cls, _c in _RECORDS.values() if cls)
        res = await sparql_exec(
            "PREFIX o: <http://ontosage.org/capabilities#> SELECT ?t (COUNT(DISTINCT ?x) AS ?n) "
            f"WHERE {{ VALUES ?t {{ {named} }} ?x a ?t . "
            f'FILTER(STRSTARTS(STR(?x), "{namespace}")) }} GROUP BY ?t'
        )
        facts["records"] = {
            b["t"]["value"].rsplit("#", 1)[-1]: int(b["n"]["value"])
            for b in (res or {}).get("results", {}).get("bindings", [])
            if "t" in b
        }
    except Exception as exc:
        logger.warning(f"[onboarding] register probe failed: {exc}")

    # geometry adjacency
    try:
        from orchestrator.services.floor_plan_registry import get_floor_plan_registry
        from orchestrator.services.route_finder import RouteFinder

        registry = get_floor_plan_registry()
        manifests = []
        for bid, floor in registry.list_manifests() or []:
            m = registry.load_manifest(bid, floor)
            if m is not None:
                manifests.append(m)
        if manifests:
            rf = RouteFinder(manifests)
            facts["adjacency_edges"] = sum(len(n.neighbours) for n in rf.nodes.values()) // 2
    except Exception as exc:
        logger.warning(f"[onboarding] geometry probe failed: {exc}")

    return facts
