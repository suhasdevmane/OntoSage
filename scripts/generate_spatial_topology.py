#!/usr/bin/env python3
"""Link each sensor to its space, and each space to its floor, from what a building states.

Some ontologies carry sensors, spaces and floors without joining them, so a question about a
floor ("compare the temperature on floor 0 and floor 1") finds no sensor. This writes the two
statements the floor-scoped resolver needs:

    ?sensor brick:hasLocation ?space .   ?space brick:isPartOf ?floor .

It reads the building's own Turtle files, so no running stack is needed and nothing about a
building is written here:

  1. Floors (``brick:Floor``) and spaces (zone, room, space) come from the files.
  2. A sensor belongs to the space whose name is one segment of the sensor's own name
     (``bldg2.ZONE.AHU01.RM001A.Zone_Air_Temp`` belongs to ``RM001A``). A sensor whose name
     holds no space is left alone: a building-wide point is on no floor.
  3. A space's floor is the one the building STATES, for the space itself or for a room or
     zone joined to it. Until 25 December 2026 the spaces were spread evenly over the floors
     instead, which put 66 of one building's 126 zones, and 4 of another's 50, on a floor the
     building's own rooms contradict (BUG-1793).
  4. A space with no stated floor is reported and left out. ``--spread`` places those, and only
     those, evenly over the floors: a placeholder for a made-up building, never for a real one.

Usage:
    python scripts/generate_spatial_topology.py --folder bldg3 [--dry-run] [--spread]
"""
from __future__ import annotations

import argparse
import math
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

import yaml
from rdflib import RDF, Graph, Namespace
from rdflib.term import Node

BRICK = Namespace("https://brickschema.org/schema/Brick#")
REF = Namespace("https://brickschema.org/schema/Brick/ref#")
SPACE_CLASSES = (BRICK.HVAC_Zone, BRICK.Zone, BRICK.Room, BRICK.Space)
SUFFIX = "_spatial_topology.ttl"


def local(node: Node) -> str:
    """The last part of an identifier."""
    return re.split(r"[#/]", str(node))[-1]


def load(folder: Path) -> Graph:
    """The building's own files, without the shared schemas or a previous run of this script."""
    graph = Graph()
    for path in sorted(folder.glob("*.ttl")):
        if path.name.lower().startswith("brick") or path.name.endswith(SUFFIX):
            continue
        graph.parse(path)
    return graph


def _is_sensor(graph: Graph, node: Node) -> bool:
    """Brick ends the name of every sensor class in ``Sensor``; a setpoint or command does not."""
    return any(local(cls).endswith("Sensor") for cls in graph.objects(node, RDF.type))


def _joined(graph: Graph, node: Node) -> Tuple[Set[Node], Set[Node]]:
    """What ``node`` is part of, and what is part of it, whichever way round it was written."""
    above = set(graph.objects(node, BRICK.isPartOf)) | set(graph.subjects(BRICK.hasPart, node))
    below = set(graph.objects(node, BRICK.hasPart)) | set(graph.subjects(BRICK.isPartOf, node))
    return above, below


def stated_floor(graph: Graph, space: Node, floors: Set[Node]) -> Optional[Node]:
    """The one floor the building states for a space, its own first, then its rooms' or zones'."""
    above, below = _joined(graph, space)
    own = above & floors
    if not own:
        for other in (above | below) - floors:
            own |= _joined(graph, other)[0] & floors
    return next(iter(own)) if len(own) == 1 else None


def topology(graph: Graph, namespace: str) -> Tuple[Dict[str, str], Dict[str, str], List[str]]:
    """``(sensor -> space, space -> floor, spaces with no stated floor)`` by local name."""
    floors = {f for f in graph.subjects(RDF.type, BRICK.Floor) if str(f).startswith(namespace)}
    spaces = {
        local(s): s
        for cls in SPACE_CLASSES
        for s in graph.subjects(RDF.type, cls)
        if str(s).startswith(namespace)
    }
    located: Dict[str, str] = {}
    for sensor in set(graph.subjects(REF.hasExternalReference, None)):
        if not str(sensor).startswith(namespace) or not _is_sensor(graph, sensor):
            continue
        if (sensor, BRICK.hasLocation, None) in graph:
            continue  # it states its own place
        name = local(sensor)
        inside = next((seg for seg in re.split(r"[.\-/]", name) if seg in spaces), None)
        if inside and name not in spaces:
            located[name] = inside
    on_floor: Dict[str, str] = {}
    unstated: List[str] = []
    for name in sorted(set(located.values())):
        floor = stated_floor(graph, spaces[name], floors)
        if floor is None:
            unstated.append(name)
        else:
            on_floor[name] = local(floor)
    return located, on_floor, unstated


def spread(names: List[str], floors: List[str]) -> Dict[str, str]:
    """The named spaces, evenly over the floors, in order. A placeholder, and only on request."""
    per = max(1, math.ceil(len(names) / len(floors)))
    return {name: floors[min(i // per, len(floors) - 1)] for i, name in enumerate(names)}


def turtle(
    building: str,
    namespace: str,
    located: Dict[str, str],
    on_floor: Dict[str, str],
    placed: Iterable[str] = (),
) -> str:
    """The file to write."""
    placed = set(placed)
    lines = [
        f"# {building} spatial topology. GENERATED by scripts/generate_spatial_topology.py.",
        "# Joins sensor -> space -> floor, so a question about a floor finds its sensors.",
        "# Each floor is the one the building's own files state for the space or its room.",
        f"@prefix bldg: <{namespace}> .",
        f"@prefix brick: <{BRICK}> .",
        "",
    ]
    for name, floor in sorted(on_floor.items()):
        note = "  # placed evenly, not stated" if name in placed else ""
        lines.append(f"bldg:{name} brick:isPartOf bldg:{floor} .{note}")
    lines.append("")
    lines += [f"bldg:{s} brick:hasLocation bldg:{space} ." for s, space in sorted(located.items())]
    return "\n".join(lines) + "\n"


def main() -> int:
    """Write (or, with ``--dry-run``, describe) one building's spatial topology."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--folder", default="input", help="the building's folder (default: input)")
    ap.add_argument("--dry-run", action="store_true", help="describe, write nothing")
    ap.add_argument("--spread", action="store_true", help="place spaces with no stated floor")
    args = ap.parse_args()

    folder = Path(args.folder)
    config = yaml.safe_load((folder / "building.yaml").read_text(encoding="utf-8"))
    building, namespace = config["building_id"], config["ontology_namespace"]
    graph = load(folder)
    located, on_floor, unstated = topology(graph, namespace)
    if not located:
        raise SystemExit("[spatial] no sensor's name holds a known space; nothing to join")
    print(f"[spatial] sensors joined={len(located)} spaces with a stated floor={len(on_floor)}")
    if unstated:
        print(f"[spatial] no floor stated for {len(unstated)}: {', '.join(unstated[:10])}")
    if args.spread and unstated:
        floors = sorted(
            local(f) for f in graph.subjects(RDF.type, BRICK.Floor) if str(f).startswith(namespace)
        )
        on_floor.update(spread(unstated, floors))
    if args.dry_run:
        return 0
    out = folder / f"{building}{SUFFIX}"
    placed = unstated if args.spread else ()
    out.write_text(
        turtle(building, namespace, located, on_floor, placed), encoding="utf-8", newline="\n"
    )
    # Not uploaded from here: the file is loaded into its own named graph at the next start.
    # An upload without a graph name appended a second copy every time (CAVEAT-039).
    print(f"[spatial] wrote {out}; restart the stack to load it")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
