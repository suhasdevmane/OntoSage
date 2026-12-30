# -*- coding: utf-8 -*-
"""What OntoSage reads in a building's files, before anything is started.

    python scripts/read_back.py bldg2             # a building's folder
    python scripts/read_back.py input --json      # the active one, for another program

Give it the folder you are filling in for a new building: its Turtle files, building.yaml and
database_registry.yaml. It says which building, floors, rooms and sensors were found, what each
unlabelled sensor is taken to read in, and what to put right, worst first. It needs no running
service and changes nothing. Exit status 1 when nothing could be answered from these files.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
_SHARED = re.compile(r"brick|rec|s223|schema", re.IGNORECASE)


def _yaml(path: Path) -> Dict[str, Any]:
    import yaml

    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}


def _graph(folder: Path, building_id: str, namespace: str) -> Any:
    """Everything the building's own Turtle files state, and which of them could not be read."""
    from rdflib import Graph

    graph, words, broken = Graph(), Graph(), []
    for path in sorted(folder.glob("*.ttl")):
        if _SHARED.search(path.stem.replace(building_id, "")):
            # The Brick vocabulary; but "direct_sensors.ttl" has those letters in it too.
            shared = not namespace or namespace not in path.read_text("utf-8", errors="replace")
        else:
            shared = False
        try:
            (words if shared else graph).parse(path.as_uri(), format="turtle")
        except Exception as exc:
            broken.append(f"{path.name}: {str(exc).splitlines()[0][:160]}")
    _infer(graph, words)
    return graph, broken


def _infer(graph: Any, words: Any) -> None:
    """Give each thing the wider classes of its own, as the running system's graph store does.

    Without it an open office was no room here and one in the running system.
    """
    from rdflib import RDF, RDFS, URIRef

    wider: Dict[Any, set] = {}
    for held in (words, graph):
        for narrow, wide in held.subject_objects(RDFS.subClassOf):
            if isinstance(wide, URIRef) and wide != narrow:
                wider.setdefault(narrow, set()).add(wide)

    def above(cls: Any) -> set:
        seen, left = set(), [cls]
        while left:
            for wide in wider.get(left.pop(), ()):
                if wide not in seen:
                    seen.add(wide)
                    left.append(wide)
        return seen

    known: Dict[Any, set] = {}
    for thing, cls in list(graph.subject_objects(RDF.type)):
        if cls not in known:
            known[cls] = above(cls)
        for wide in known[cls]:
            graph.add((thing, RDF.type, wide))


def _settings(read_back: Any, identity: Dict[str, Any], stores: Optional[Dict]) -> List[Any]:
    """What the settings files leave out that answers depend on."""
    out = []
    if not (identity.get("timezone") or identity.get("building_timezone")):
        out.append(
            read_back._finding(
                read_back.MISLEADS,
                "building.yaml states no timezone, so 'today' and 'at nine' may be another's",
                'add it, for example timezone: "America/New_York"',
            )
        )
    if stores is None:
        out.append(
            read_back._finding(
                read_back.MISLEADS,
                "there is no database_registry.yaml with a databases: block here",
                "copy the one in config/ and name each store the sensors are kept in",
            )
        )
    return out


def _files(read_back: Any, folder: Path, building_id: str) -> List[Any]:
    """What is wrong in the settings files, as the validators for each of them say it."""
    from orchestrator.services.input_validators import validate_building_input

    _, report = validate_building_input(building_id, folder)
    return [
        read_back._finding(
            read_back.MISLEADS,
            issue if name.split()[0] in issue else f"{name}: {issue}",
            "correct it; until then that line is not used",
        )
        for name, said in report["files"].items()
        if not said["ok"]
        for issue in said["issues"]
    ]


def _registers(read_back: Any, folder: Path, namespace: str) -> Tuple[List[str], List[Any]]:
    """What was read of the record documents in ``documents/``, and the ones that were refused.

    One wrong cell refuses a whole register, on purpose, and only the log of a running service
    said so: the manager who had written it was told that nothing is recorded.
    """
    from orchestrator.services.record_documents import lift_document

    read, wrong = [], []
    for path in sorted((folder / "documents").glob("*.md")):
        done = lift_document(path, namespace, REPO / "ontology" / "record_documents")
        if done.errors:
            more = f", and {len(done.errors) - 3} more" if len(done.errors) > 3 else ""
            wrong.append(
                read_back._finding(
                    read_back.MISLEADS,
                    f"no record of documents/{path.name} is read: "
                    + "; ".join(done.errors[:3])
                    + more,
                    "correct these cells; docs/RECORD_DOCUMENTS.md says what each may hold",
                )
            )
        elif done.instances or done.unanswered:
            left = f", {done.unanswered} not filled in yet" if done.unanswered else ""
            read.append(f"{path.name}: {done.instances} records{left}")
    return read, wrong


@dataclass
class Files:
    """A building's folder, opened: its identity, its stores and its model."""

    folder: Path
    identity: Dict[str, Any]
    building_id: str
    namespace: str
    graph: Any
    broken: List[str]
    stores: Optional[Dict[str, Any]]

    async def sparql(self, query: str) -> Dict[str, Any]:
        """Ask the model as the running system asks its graph."""
        return json.loads(self.graph.query(query).serialize(format="json"))


def open_files(name: str) -> Optional[Files]:
    """Read a building's folder without any service; None when there is no such folder."""
    folder = Path(name)
    folder = (folder if folder.is_dir() else REPO / name).resolve()
    if not folder.is_dir():
        print(f"there is no folder {name}", file=sys.stderr)
        return None
    identity = _yaml(folder / "building.yaml")
    building_id = str(identity.get("building_id") or folder.name)
    os.environ.setdefault("STRICT_SECRETS", "false")
    os.environ["BUILDING_ID"] = building_id

    from orchestrator.services import modality_units
    from shared import building_paths

    # The units a building states are read from THIS folder, wherever it stands.
    found = building_paths.resolve_building_file
    building_paths.resolve_building_file = lambda b, name, *a, **k: (
        (folder / name if (folder / name).is_file() else None)
        if b == building_id
        else found(b, name, *a, **k)
    )
    modality_units._STATED.clear()

    namespace = str(identity.get("ontology_namespace") or "")
    graph, broken = _graph(folder, building_id, namespace)
    registry = _yaml(folder / "database_registry.yaml").get("databases")
    stores = registry if isinstance(registry, dict) else None
    return Files(folder, identity, building_id, namespace, graph, broken, stores)


def main(argv: Optional[List[str]] = None) -> int:
    """Print the report for one folder."""
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("folder", help="the folder with the building's files")
    ask.add_argument("--json", action="store_true", help="print it for another program")
    given = ask.parse_args(argv)
    files = open_files(given.folder)
    if files is None:
        return 2
    from orchestrator.services.agent import read_back

    folder, identity, building_id = files.folder, files.identity, files.building_id
    namespace, stores, broken = files.namespace, files.stores, files.broken
    plans = sum(1 for p in folder.iterdir() if p.suffix.lower() in (".dwg", ".dxf"))
    report = asyncio.run(read_back.read_back(files.sparql, namespace, stores, building_id, plans))
    report["to_put_right"] += _settings(read_back, identity, stores)
    if identity:
        report["to_put_right"] += _files(read_back, folder, building_id)
    report["record_documents"], wrong = _registers(read_back, folder, namespace)
    report["to_put_right"] += wrong
    for line in broken:
        report["to_put_right"].insert(
            0,
            read_back._finding(read_back.STOPS, f"a file could not be read: {line}", "correct it"),
        )
    if not namespace:
        report["to_put_right"].insert(
            0,
            read_back._finding(
                read_back.STOPS,
                "building.yaml states no ontology_namespace",
                "add the namespace the Turtle files use",
            ),
        )
    print(
        json.dumps(report, indent=2, ensure_ascii=False)
        if given.json
        else read_back.in_words(report)
    )
    return 1 if any(f["weight"] == read_back.STOPS for f in report["to_put_right"]) else 0


def _quiet() -> None:
    """Keep the services' own start-up messages out of a report that a person reads."""
    import logging
    import warnings

    logging.disable(logging.WARNING)
    warnings.simplefilter("ignore")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    _quiet()
    raise SystemExit(main())
