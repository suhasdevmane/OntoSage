# -*- coding: utf-8 -*-
"""What was read from each floor's drawings, for the console: the rooms, and which of them the
building's model knows.

A room is found in the model by its name. One that is not found has an area and neighbours, and
nothing that joins them to a sensor, so the page names it: the person who drew the plan or wrote
the list of rooms can then give it the same name in both.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from orchestrator.services.building_files import folder
from orchestrator.services.floor_plan_registry import _DRAWING, get_floor_plan_registry
from shared.models import FloorPlanManifest

#: A floor's rooms that were not found are named up to this many.
MOST_NAMED = 40


def _floor(plan: FloorPlanManifest) -> Dict[str, Any]:
    unknown = [s.label or s.zone_id for s in plan.spaces if not s.ontology_iri]
    return {
        "floor": plan.floor,
        "label": plan.floor_label,
        "drawings": [n for n in (plan.source_dwg, plan.source_pdf) if n],
        "rooms": len(plan.spaces),
        "found": len(plan.spaces) - len(unknown),
        "not_found": sorted(unknown)[:MOST_NAMED],
        "area_m2": round(plan.total_area_m2, 1) if plan.total_area_m2 else None,
        "picture": plan.rendered_image.thumbnail_url if plan.rendered_image else None,
        "read": plan.generated_at.isoformat() if plan.generated_at else None,
    }


def floors() -> List[Dict[str, Any]]:
    """Every floor that has a drawing, lowest first."""
    registry = get_floor_plan_registry()
    plans = (registry.load_manifest(bid, floor) for bid, floor in registry.list_manifests())
    return sorted((_floor(p) for p in plans if p), key=lambda f: f["floor"])


async def read_again(floor: Optional[int] = None) -> List[Dict[str, Any]]:
    """Read the drawings of one floor, or of all, as if they had just been sent."""
    registry, done = get_floor_plan_registry(), set()
    for path in sorted(folder().iterdir()):
        named = _DRAWING.match(path.name)
        if not named or not registry.owns(named["building"]):
            continue
        this = int(named["floor"])
        if this in done or (floor is not None and this != floor):
            continue
        done.add(this)
        await registry.read_floor(path, afresh=True)
    if floor is not None and floor not in done:
        raise ValueError(f"there is no drawing of floor {floor}")
    return floors()
