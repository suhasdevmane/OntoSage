# -*- coding: utf-8 -*-
"""What the building itself is: how big, how old, whose, what for, how many floors and rooms.

"How big is this building?" had no lookup. The model looked for a record called "building", found
a building tour, and asked which building was meant. The facts are literals on the building's own
node, and what can be counted or measured is counted here, from the model and the floor plans.

Building-agnostic: every literal the building states is given under its own property's name.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List

from shared.utils import get_logger

logger = get_logger(__name__)

_QUERY = """PREFIX brick: <https://brickschema.org/schema/Brick#>
SELECT DISTINCT ?p ?o WHERE {
  ?b a brick:Building ; ?p ?o .
  FILTER(isLiteral(?o)) FILTER(STRSTARTS(STR(?b), "%s"))
} ORDER BY ?p LIMIT 120"""
#: Said about the facts and not about the building.
_NOT_A_FACT = frozenset({"label", "factbasis", "definition", "example"})
_EMPTY_RE = re.compile(
    r"^\W*(?:n\.?/?a\.?|unkn?ow\w*(?:\W+n\.?/?a\.?)?|tbc|tbd|none|not\s+known)\W*$", re.I
)
#: The name of an unnamed node, which an export wrote down as if it were the value.
_NODE_ID_RE = re.compile(r"^(?:_:)?[a-z]?[0-9a-f]{24,}(?:b\d+)?$")


def _in_words(prop: str) -> str:
    """ "brick:yearBuilt" -> "year built"."""
    name = re.split(r"[#/]", prop)[-1]
    name = re.sub(r"^building(?=[A-Z])", "", name)
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).replace("_", " ").strip().lower()


async def look(tools: Any) -> Dict[str, Any]:
    """The facts the building states about itself, with its floors, rooms and mapped area."""
    from orchestrator.services.agent import toolbox as tb

    book = await tools._map()
    recorded: Dict[str, List[str]] = {}
    if tools._sparql is not None:
        read = (await tools._sparql(_QUERY % tools.namespace)) or {}
        for row in read.get("results", {}).get("bindings", []):
            name = _in_words(str(row["p"]["value"]))
            said = " ".join(str(row["o"]["value"]).split())
            if name.replace(" ", "") in _NOT_A_FACT or not said or _EMPTY_RE.match(said):
                continue
            if _NODE_ID_RE.match(said):
                continue
            if said not in recorded.setdefault(name, []):
                recorded[name].append(said[:400])
    rooms = [p for p in book.places.values() if p.kind == "room"]
    per = Counter(r.floor for r in rooms if r.floor is not None)
    counted: Dict[str, Any] = {"rooms": len(rooms)}
    floors = [f.said for f in book.floors()]
    if floors:
        counted["floors_and_levels"] = floors
    if per:
        counted["rooms_per_floor"] = {f"floor {n}": per[n] for n in sorted(per)}
    try:
        from orchestrator.services.building_metrics import _default_area_provider

        mapped = _default_area_provider(tools.building_id or "")
    except Exception as exc:  # a building without floor plans still has its other facts
        logger.debug(f"[agent.about] no mapped areas: {type(exc).__name__}: {exc}")
        mapped = []
    if mapped:
        counted["area_of_the_rooms_drawn_on_the_floor_plans_m2"] = {
            "in_all": round(sum(area for _, area, _ in mapped)),
            **{f"floor {n}": round(area) for n, area, _ in sorted(mapped)},
        }
        counted["note"] = (
            "that is the rooms drawn on the plans added up. An area recorded for the building is "
            "another figure: give it first, called recorded, and this one beside it"
        )
    if not recorded and not rooms:
        return {"status": tb.NOTHING_MATCHED, "note": "the model says nothing about the building"}
    return {
        "status": tb.OK,
        "recorded": {k: v[0] if len(v) == 1 else v for k, v in recorded.items()},
        "counted_here": counted,
    }
