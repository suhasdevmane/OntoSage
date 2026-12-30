# -*- coding: utf-8 -*-
"""The console's Model page: the building's model as three lists, given out and taken back.

``model_tables.py`` turns lists into a model and a model into lists. This says what the running
building has already, so that a list can name a room that another file describes, and keeps the
result in one file of its own, ``<building_id>_model.ttl``. Nothing here names a building.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from orchestrator.services import admin_config
from orchestrator.services import input_ttl_store as store
from orchestrator.services import model_tables as tables
from orchestrator.services.agent import catalogue
from orchestrator.services.deliberation.live import sparql_exec
from shared.config import settings

_ROOTS = {
    tables.ROOMS: "Location",
    tables.EQUIPMENT: "Equipment",
    tables.SENSORS: "Point",
}


def own_file() -> Path:
    """The file the lists are kept in."""
    return store.writable_input_dir() / f"{settings.BUILDING_ID}_model.ttl"


def _own_text() -> str:
    path = own_file()
    return path.read_text(encoding="utf-8") if path.is_file() else ""


async def words() -> tables.Vocabulary:
    """The words a list may use, with every class the building's graph knows."""
    known: Dict[str, Dict[str, str]] = {}
    for part, root in _ROOTS.items():
        found = await sparql_exec(
            "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> "
            f"SELECT DISTINCT ?c WHERE {{ ?c rdfs:subClassOf* <{tables.BRICK}{root}> "
            "FILTER(isIRI(?c)) } LIMIT 5000"
        )
        iris = [r["c"]["value"] for r in found["results"]["bindings"]]
        known[part] = {re.split(r"[#/]", iri)[-1]: iri for iri in iris}
    return tables.Vocabulary.load(known)


def _subjects(ttl: str) -> Set[str]:
    from rdflib import Graph

    return {str(s) for s in Graph().parse(data=ttl, format="turtle").subjects()} if ttl else set()


async def _elsewhere() -> Tuple[List[tables.Known], Dict[str, str]]:
    """What the other files of the model hold: its places, and reading id -> sensor."""
    book = await catalogue.current(sparql_exec, settings.BUILDING_NAMESPACE)
    mine = _subjects(_own_text())
    places = [
        tables.Known(p.said, p.iri, p.kind) for p in book.places.values() if p.iri not in mine
    ]
    whole = book.whole()
    if whole is not None and whole.iri not in mine:
        # A model may hold the plot of land as well; the lists speak of the building itself.
        places = [p for p in places if p.kind != "building" or p.iri == whole.iri]
    ids = {p.uuid: p.label or p.local for p in book.points.values() if p.iri not in mine}
    return places, ids


def stores() -> List[str]:
    """The stores of readings a sensor can name: those in use, or all when none is singled out."""
    known = admin_config.read_databases()
    used = admin_config.active_db_keys()
    return [str(d["key"]) for d in known if not used or d["key"] in used or d["source"] == "custom"]


async def lists(vocabulary: Optional[tables.Vocabulary] = None) -> Dict[str, List[Dict[str, str]]]:
    """The lists as they were last sent, read back from the file they made."""
    text = _own_text()
    if not text:
        return {part: [] for part in tables.COLUMNS}
    others = {k.iri: k.name for k in (await _elsewhere())[0]}
    return tables.lists_in(text, vocabulary or await words(), others)


async def present() -> Dict[str, Any]:
    """What the page shows: the lists, the columns in words, and what the rest of the model has."""
    vocabulary = await words()
    held = await lists(vocabulary)
    places, ids = await _elsewhere()
    count = {kind: sum(1 for p in places if p.kind == kind) for kind in ("floor", "room")}
    floors = {r["floor"] for r in held[tables.ROOMS]} - {p.name for p in places}
    return {
        "file": own_file().name,
        "made": bool(_own_text()),
        "counts": {"floors": len(floors), **{part: len(rows) for part, rows in held.items()}},
        "elsewhere": {
            "floors": count["floor"],
            "rooms": count["room"],
            "equipment": sum(1 for p in places if p.kind == "equipment"),
            "sensors": len(ids),
        },
        "stores": stores(),
        "lists": {part: rows[:200] for part, rows in held.items()},
        "columns": {
            part: [{"name": c.name, "says": c.says, "needed": c.needed} for c in columns]
            for part, columns in tables.COLUMNS.items()
        },
        "words": {part: sorted(shown.values()) for part, shown in vocabulary.shown.items()},
    }


async def form() -> Tuple[str, bytes]:
    """The three lists as one Excel file: as they are, or with an example line or two."""
    vocabulary = await words()
    held = await lists(vocabulary)
    return f"{settings.BUILDING_ID}_model.xlsx", tables.form(held, vocabulary)


async def make(sent: List[Tuple[str, bytes]]) -> tables.Made:
    """The model that the sent lists make. A list that is not sent stays as it was."""
    vocabulary = await words()
    parts = tables.as_sheets(await lists(vocabulary))
    given: Dict[str, Any] = {}
    for filename, content in sent:
        given.update(tables.read(filename, content))
    known, ids = await _elsewhere()
    made = tables.make(
        {**parts, **given},
        words=vocabulary,
        namespace=settings.BUILDING_NAMESPACE,
        building=settings.BUILDING_NAME or settings.BUILDING_ID,
        stores=stores(),
        known=known,
        ids=ids,
    )
    kept = [part for part in parts if part not in given]
    if kept:
        made.notes.append(f"the list of {' and of '.join(kept)} was not sent and stays as it was")
    return made
