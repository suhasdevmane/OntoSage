"""Each building's own files, wherever they are: parked in ``bldgN/`` or active in ``input/``.

Tests that read a building's files must pass in both states (Workflow rule 8: a commit is made
with every building parked, development happens with one active). Four test files read the
parked path only and fail while that building is active (CAVEAT-1771).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parents[1]
BUILDINGS = ("bldg1", "bldg2", "bldg3")

_SHARED_TTL = re.compile(r"brick|rec|s223|schema", re.IGNORECASE)


def _declared_id(folder: Path) -> str:
    config = folder / "building.yaml"
    if not config.is_file():
        return ""
    m = re.search(r"^building_id:\s*[\"']?([\w-]+)", config.read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else ""


def folder_of(building_id: str) -> Optional[Path]:
    """The folder that holds a building's files now, or None when neither place does."""
    active = ROOT / "input"
    if _declared_id(active) == building_id:
        return active
    parked = ROOT / building_id
    return parked if (parked / "building.yaml").is_file() else None


def compose_of(building_id: str) -> Path:
    """The building's compose file: under its own name when parked, plain when it is active."""
    parked = ROOT / f"docker-compose.{building_id}.yml"
    if not parked.is_file() and _declared_id(ROOT / "input") == building_id:
        return ROOT / "docker-compose.yml"
    return parked


def namespace_of(folder: Path) -> str:
    """The building's own ontology namespace."""
    text = (folder / "building.yaml").read_text(encoding="utf-8")
    m = re.search(r"^ontology_namespace:\s*[\"']?([^\"'\s]+)", text, re.M)
    return m.group(1) if m else ""


def own_turtle(folder: Path, building_id: str) -> List[Path]:
    """The building's own Turtle files, without the shared schemas beside them."""
    return [
        p
        for p in sorted(folder.glob("*.ttl"))
        if not _SHARED_TTL.search(p.stem.replace(building_id, ""))
    ]


def graph_of(folder: Path, building_id: str) -> Any:
    """An in-memory graph of everything the building's own files state."""
    from rdflib import Graph

    graph = Graph()
    for path in own_turtle(folder, building_id):
        graph.parse(path.as_uri(), format="turtle")
    return graph


def runner(graph: Any) -> Any:
    """An async SPARQL function over an in-memory graph, in the shape the product injects."""

    async def run(query: str) -> Dict[str, Any]:
        return json.loads(graph.query(query).serialize(format="json"))

    return run


def local(term: Any) -> str:
    """The last part of an IRI."""
    return str(term).rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def subjects(graph: Any, predicates: Iterable[str], target: Any) -> List[Any]:
    """Every subject that points at ``target`` by any of the given predicate IRIs."""
    from rdflib import URIRef

    return [s for p in predicates for s in graph.subjects(URIRef(p), target)]
