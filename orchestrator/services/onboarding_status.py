# -*- coding: utf-8 -*-
"""onboarding_status.py — can this building answer questions yet, and what is missing?

TODO-072. The portability claim is that a building is onboarded entirely through
the Admin Console from an empty ``input/``: set identity, upload the TTL, connect
the datasource, add documents, add floor plans. Every one of those steps already
had an endpoint. What did not exist was a way to ASK whether they had been done —
so "is this building ready?" could only be answered by running questions at it
and seeing what came back, which conflates a missing step with a bad answer.

This module answers it directly, and answers it from the LIVE SYSTEM rather than
from a checklist someone ticked: the ontology step counts spaces in the graph,
the time-series step compares sensors the graph DECLARES against UUIDs that
actually have rows, and the floor-plan step reports the share of spaces linked to
an ontology IRI. A step is "done" because the data is there, not because a file
was uploaded.

Two steps are marked ``blocking``: without an identity and without an ontology
the system cannot answer anything at all. Documents and floor plans are
enrichment — their absence narrows what can be answered rather than breaking it,
and saying so is more useful than a red cross that implies failure.

Relationship to ``onboarding_report`` (V5-T32), which sits next to this and
answers an adjacent question: that module reports which CAPABILITIES a building
has unlocked ("ranking", "forecasting") and what each locked one still needs;
this module reports which SETUP STEPS have been done. They are two halves of one
screen — what have I configured, and what does that let the building do — so
``collect_status`` returns the capability report alongside its own steps rather
than measuring the same building twice in two places.

Building-agnostic: every value is resolved from the ACTIVE building
(settings.BUILDING_ID / BUILDING_NAMESPACE, its input folder, its graph). No
building is named here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from shared.config import settings
from shared.utils import get_logger

logger = get_logger(__name__)

DOC_EXTS = frozenset({".md", ".txt", ".pdf"})
FLOOR_PLAN_EXTS = frozenset({".pdf", ".dwg", ".dxf"})


#: What to do about a missing step, in the words of the console's pages.
_ADD_MODEL = "Send a Brick file on Files, or fill in the lists on Model from lists."
_ADD_READINGS = (
    "Send exports on Readings, or connect the database that holds them on Databases. A sensor's "
    "id in the model has to be the id it has there."
)
_ADD_PLANS = "Send a PDF, DWG or DXF of each floor on Files, with the floor in the file's name."


def _many(n: int, one: str, more: str = "") -> str:
    """'1 room', '2 rooms'."""
    return f"{n:,} {one if n == 1 else more or one + 's'}"


def _step(
    key: str,
    label: str,
    done: bool,
    detail: str,
    blocking: bool = False,
    hint: str = "",
) -> Dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "done": bool(done),
        "detail": detail,
        "blocking": bool(blocking),
        "hint": hint if not done else "",
    }


def _input_root() -> Path:
    return Path(getattr(settings, "INPUT_ROOT", "") or "/app/input")


def _identity_step() -> Dict[str, Any]:
    """Identity is the one thing nothing else can be resolved without."""
    from orchestrator.services import admin_config

    try:
        cfg = admin_config.read_building_config() or {}
    except Exception as exc:
        return _step(
            "identity",
            "Building identity",
            False,
            f"could not read building.yaml: {exc}",
            blocking=True,
            hint="Set the building name and ontology namespace.",
        )
    bid = (cfg.get("building_id") or "").strip()
    name = (cfg.get("building_name") or "").strip()
    ns = (cfg.get("ontology_namespace") or "").strip()
    # A namespace left at the shipped example is not an identity: every TTL the
    # admin uploads would be validated against a namespace nobody owns.
    placeholder = (not ns) or ns.startswith("http://example.org/")
    done = bool(bid and name and not placeholder)
    detail = f"{name or '(no name)'} — {bid or '(no id)'}, namespace {ns or '(unset)'}"
    return _step(
        "identity",
        "Building identity",
        done,
        detail,
        blocking=True,
        hint="Set the building name and a real ontology namespace before uploading TTL.",
    )


async def _ontology_step() -> Dict[str, Any]:
    """Spaces in the graph — the unit almost every question is scoped to."""
    from orchestrator.services.ontology_manager import run_sparql_select

    ns = (getattr(settings, "BUILDING_NAMESPACE", "") or "").strip()
    # Every kind of space, and not only brick:Room: a lobby or a cafe is no Room in Brick, and a
    # list of 18 rooms was answered with "16 rooms in the model".
    query = (
        "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> "
        "PREFIX brick: <https://brickschema.org/schema/Brick#> "
        "SELECT (COUNT(DISTINCT ?space) AS ?spaces) WHERE { "
        "  ?space a ?cls . ?cls rdfs:subClassOf* brick:Space . "
        f'  FILTER(STRSTARTS(STR(?space), "{ns}")) '
        "}"
    )
    try:
        result = await run_sparql_select(query)
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "query rejected")
        rows = result.get("rows") or []
        spaces = int((rows[0].get("spaces") if rows else 0) or 0)
    except Exception as exc:
        logger.warning(f"[onboarding] ontology probe failed: {type(exc).__name__}: {exc}")
        return _step(
            "ontology",
            "Ontology (TTL)",
            False,
            f"the knowledge graph did not answer ({type(exc).__name__}: {exc})",
            blocking=True,
            hint=_ADD_MODEL,
        )
    return _step(
        "ontology",
        "Ontology (TTL)",
        spaces > 0,
        (
            f"{_many(spaces, 'room or other space', 'rooms and other spaces')} in the model"
            if spaces
            else "the model has no rooms yet"
        ),
        blocking=True,
        hint=_ADD_MODEL,
    )


async def _timeseries_step(answerability: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Both halves: a sensor is a triple AND its readings are rows somewhere.

    Reported together on purpose — a graph full of sensors with no rows behind
    them is the failure mode that looks like success on every other screen.
    """
    from orchestrator.services import admin_config

    try:
        dbs = admin_config.read_databases() or []
    except Exception as exc:
        dbs = []
        logger.warning(f"[onboarding] datasource read failed: {exc}")
    declared = int((answerability or {}).get("total_declared") or 0)
    with_data = int((answerability or {}).get("total_with_data") or 0)
    if not dbs:
        return _step(
            "timeseries",
            "Sensor data",
            False,
            "no database is connected",
            blocking=False,
            hint=_ADD_READINGS,
        )
    # CAVEAT-233: "has rows" and "is still reporting" are different facts about the same
    # sensor, and the first one alone reads as a claim about the second. Historical-only is a
    # legitimate state (an archived snapshot answers historical questions correctly), so this
    # narrows what the building can answer rather than failing the step.
    reporting = (answerability or {}).get("total_reporting")
    window = int((answerability or {}).get("reporting_window_h") or 24)
    if not declared:
        detail = "the model has no sensors yet"
    else:
        detail = f"{with_data:,} of {_many(declared, 'sensor')} in the model have readings"
        if reporting is not None:
            detail += f", {reporting:,} of them in the last {window} hours"
    return _step(
        "timeseries",
        "Sensor data",
        declared > 0 and with_data > 0,
        detail,
        blocking=False,
        hint=_ADD_READINGS,
    )


def _empty_forms() -> List[str]:
    """Documents that are a form nobody has filled in; a new building starts with one."""
    from orchestrator.services import register_tables

    try:
        held = register_tables.listing()
    except Exception as exc:
        logger.warning(f"[onboarding] registers could not be read: {type(exc).__name__}: {exc}")
        return []
    return [r["document"] for r in held if r["document"] and r["to_fill_in"] and not r["rows"]]


def _documents_step() -> Dict[str, Any]:
    d = _input_root() / "documents"
    files = (
        [p for p in d.iterdir() if p.is_file() and p.suffix.lower() in DOC_EXTS]
        if d.is_dir()
        else []
    )
    empty = [n for n in _empty_forms() if any(p.name == n for p in files)] if files else []
    held = len(files) - len(empty)
    detail = _many(held, "document") if held else "no documents yet"
    if empty:
        detail += f"; {', '.join(empty)} is a form that waits to be filled in"
    return _step(
        "documents",
        "Documents",
        held > 0,
        detail,
        blocking=False,
        hint="Fill in a register on Records, or send policies and manuals on Files.",
    )


def _floor_plans_step() -> Dict[str, Any]:
    """Manifests, and the share of spaces that resolved to an ontology IRI.

    The link rate is the number that matters: an unlinked space has geometry
    nothing can join to a sensor, which is why it sat undetected at exactly 50%
    across every floor until BUG-147.
    """
    try:
        from orchestrator.services.floor_plan_registry import get_floor_plan_registry

        registry = get_floor_plan_registry()
        pairs = registry.list_manifests() or []
        total = linked = 0
        for bid, floor in pairs:
            manifest = registry.load_manifest(bid, floor)
            if manifest is None:
                continue
            for space in manifest.spaces or []:
                total += 1
                if (space.ontology_iri or "").strip():
                    linked += 1
    except Exception as exc:
        logger.warning(f"[onboarding] floor-plan probe failed: {exc}")
        return _step(
            "floor_plans",
            "Floor plans",
            False,
            f"unavailable: {exc}",
            hint=_ADD_PLANS,
        )
    if not pairs:
        return _step(
            "floor_plans",
            "Floor plans",
            False,
            "no drawings yet",
            hint=_ADD_PLANS,
        )
    rate = (linked / total * 100) if total else 0.0
    return _step(
        "floor_plans",
        "Floor plans",
        total > 0,
        f"{_many(len(pairs), 'floor')}, {linked:,} of {_many(total, 'room')} found in the model "
        f"({rate:.0f}%)",
        hint=_ADD_PLANS,
    )


async def collect_status(answerability: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Per-step readiness for the ACTIVE building.

    ``answerability`` is the batch result the Databases tab already computes; it
    is passed in rather than recomputed so opening this screen does not fire a
    second round of probes at every datasource.
    """
    steps: List[Dict[str, Any]] = [
        _identity_step(),
        await _ontology_step(),
        await _timeseries_step(answerability),
        _documents_step(),
        _floor_plans_step(),
    ]
    blocking_done = all(s["done"] for s in steps if s["blocking"])
    return {
        "building_id": getattr(settings, "BUILDING_ID", ""),
        "name": getattr(settings, "BUILDING_NAME", "") or "",
        "can_answer": blocking_done,
        "complete": all(s["done"] for s in steps),
        "steps_done": sum(1 for s in steps if s["done"]),
        "steps_total": len(steps),
        "steps": steps,
    }


async def later_steps(accounts: int) -> Dict[str, str]:
    """What is there of the things to do once a building answers; nothing said for what is not."""
    out: Dict[str, str] = {}
    try:
        from orchestrator.services import opening_admin
        from orchestrator.services.agent import catalogue
        from orchestrator.services.deliberation.live import sparql_exec

        book = await catalogue.current(sparql_exec, settings.BUILDING_NAMESPACE)
        said = opening_admin.read(opening_admin.whole_of(book))
        if said["hours"]:
            out["opening"] = f"the usual week is set, {_many(len(said['closures']), 'closure')}"
    except Exception as exc:
        logger.warning(f"[onboarding-status] opening hours not read: {exc}")
    try:
        from orchestrator.services.policy_admin import list_policies

        rules = len(await list_policies(settings.BUILDING_ID))
        if rules:
            out["access"] = _many(rules, "rule")
    except Exception as exc:
        logger.warning(f"[onboarding-status] rules not read: {exc}")
    if accounts > 1:
        out["users"] = _many(accounts, "account")
    return out


async def abilities() -> Dict[str, Any]:
    """What the building can be asked with what it has, and what each other ability waits for."""
    return {"capabilities": await _capability_report()}


async def read_back_report() -> Dict[str, Any]:
    """What the lookups found in this building's model, and what to put right in it.

    The steps say that a file was loaded. This says what was understood of it: sensors in no
    place, stores that are not registered, and what a sensor without a unit is taken to read in.
    Degrades to an empty report, like the capabilities above.
    """
    try:
        from orchestrator.services import admin_config
        from orchestrator.services.agent import catalogue, read_back
        from orchestrator.services.deliberation.live import sparql_exec

        stores = {
            str(d.get("key") or d.get("name") or ""): d for d in admin_config.read_databases()
        }
        namespace = getattr(settings, "BUILDING_NAMESPACE", "") or ""
        return await read_back.read_back(
            sparql_exec,
            namespace,
            {key: d for key, d in stores.items() if key} or None,
            getattr(settings, "BUILDING_ID", ""),
            sum(1 for p in _input_root().rglob("*") if p.suffix.lower() in (".dwg", ".dxf")),
            await catalogue.current(sparql_exec, namespace),
        )
    except Exception as exc:
        logger.warning(f"[onboarding] read-back unavailable: {type(exc).__name__}: {exc}")
        return {}


async def _capability_report() -> List[Dict[str, Any]]:
    """What the configured steps actually let this building DO (V5-T32).

    Reuses onboarding_report rather than re-deriving it: that module already
    declares each capability's prerequisites and names the specific missing
    artefact for the locked ones ("no events_data source in
    database_registry.yaml") instead of a vague "not configured". Surfacing it
    here is the point — it had no caller outside a CLI script, so the admin who
    most needed it never saw it.

    Degrades to an empty list: a screen that shows the setup steps is still
    useful when the deeper probe cannot run.
    """
    try:
        from orchestrator.services.onboarding_report import (
            build_unlock_report,
            gather_facts,
        )

        facts = await gather_facts(
            getattr(settings, "BUILDING_ID", ""),
            getattr(settings, "BUILDING_NAMESPACE", "") or "",
        )
        return [
            {
                "name": s.name,
                "state": s.state,
                "why": s.why,
                "missing": list(s.missing),
                "example_question": s.example_question,
            }
            for s in build_unlock_report(facts)
        ]
    except Exception as exc:
        logger.warning(f"[onboarding] capability report unavailable: {exc}")
        return []
