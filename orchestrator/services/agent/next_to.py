# -*- coding: utf-8 -*-
"""The rooms beside a room: from the building's floor plans, and from its graph where it says so.

"Compare it with next door" took the model 28 seconds of thought, and then it took the room with
the number below (BUG-1926). A number is no neighbour in every building. The floor plans hold
which rooms share a wall, and RealEstateCore has a property for it, so the names are looked up
and handed over with the question.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Set, Tuple

from shared.utils import get_logger

from . import catalogue as cat

logger = get_logger(__name__)

#: "next door", "the room next to it", "the neighbouring rooms", "on either side".
ASKED_RE = re.compile(
    r"\bnext[\s-]+door\b|\bnext\s+to\b|\bneighbou?r(?:s|ing)?\b|\badjacent\b|\bbeside\b"
    r"|\b(?:either|each|both)\s+sides?\b",
    re.IGNORECASE,
)

_STATED = """SELECT ?s ?o WHERE { ?s <https://w3id.org/rec#adjacentElement> ?o }"""


@dataclass
class Neighbours:
    """Which rooms share a wall, both ways round."""

    beside: Dict[str, Set[str]] = field(default_factory=dict)
    loaded_at: float = 0.0

    def add(self, one: str, other: str) -> None:
        if one and other and one != other:
            self.beside.setdefault(one, set()).add(other)
            self.beside.setdefault(other, set()).add(one)


def _drawn() -> List[Tuple[str, List[str]]]:
    """Every space on the building's floor plans with the ids of those beside it."""
    from orchestrator.services.floor_plan_registry import get_floor_plan_registry

    registry = get_floor_plan_registry()
    out: List[Tuple[str, List[str]]] = []
    for building, floor in registry.list_manifests():
        manifest = registry.load_manifest(building, floor)
        for space in getattr(manifest, "spaces", None) or []:
            out.append((str(space.zone_id), [str(z) for z in space.adjacent_spaces or []]))
    return out


async def _load(run: cat.RunQuery, book: cat.Catalogue) -> Neighbours:
    held = Neighbours()

    def _room(name: str) -> str:
        match = book.resolve(name)
        main = match.main if match.status == cat.FOUND else None
        return main.iri if main and main.kind in ("room", "zone") else ""

    try:
        for row in cat.bindings(await run(_STATED)):
            if row.get("s") in book.places and row.get("o") in book.places:
                held.add(row["s"], row["o"])
    except Exception as exc:
        logger.warning(f"[agent.next_to] the graph was not read: {type(exc).__name__}: {exc}")
    try:
        drawn = await asyncio.get_running_loop().run_in_executor(None, _drawn)
        known = {zone: _room(zone) for zone, _ in drawn}
        for zone, others in drawn:
            for other in others:
                held.add(known.get(zone, ""), known.get(other, ""))
    except Exception as exc:
        logger.warning(f"[agent.next_to] no floor plans read: {type(exc).__name__}: {exc}")
    held.loaded_at = time.monotonic()
    logger.info(f"[agent.next_to] {len(held.beside)} rooms with a room beside them")
    return held


_KEPT = cat.Kept("neighbours", lambda n: bool(n.beside))


async def names(run: cat.RunQuery, book: cat.Catalogue, place: Any, key: str) -> List[str]:
    """What the rooms beside a room are called."""
    held = await _KEPT.get(key, lambda: _load(run, book))
    return sorted(book.places[i].said for i in held.beside.get(place.iri, ()) if i in book.places)


def invalidate() -> None:
    """Forget what is held, after the graph or the floor plans changed."""
    _KEPT.forget()
