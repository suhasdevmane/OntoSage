# -*- coding: utf-8 -*-
"""Lift a record document's front-matter and tables into RDF (V7-T18).

A building's permit register, booking log and contract schedule arrive as documents. The
retrieval lane can quote them; it cannot count them. "What does the permit policy say?"
works because the passage contains the answer; "how many permits are open?" does not,
because you cannot aggregate over prose. Measured across the 37 stakeholder catalogues,
703 of 2,960 questions are capped by exactly that.

Design contract 2 settles the direction — a fact that can be a triple belongs in the
ontology — so the document must BECOME triples. Contract 8 settles the constraint —
onboarding a source is dropping a file, never a code change — so the lifting is declared
in a mapping rather than written in Python.

    document (input/documents/*.md)      one per building, authored by whoever owns it
      + mapping (ontology/record_documents/<record_type>.yaml)   ships with the ONTOLOGY
      = RDF in a named graph, one graph per document

Because the mapping ships with the ontology and not with the building, a second building
drops a document of the same shape and gets the same triples with no code change. That is
what makes this building-agnostic rather than merely parameterised.

**What is deliberately NOT here.** Nothing asks a model to read prose and emit triples.
The structure is declared by the author and mapped by a file; the only interpretation
allowed is matching a cell against a value list the mapping itself declares. Free-prose
extraction is the fabrication path this project guards against hardest, and it would
re-extract on every question.

See ``docs/RECORD_DOCUMENT_STANDARD.md`` for the authoring contract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml

from orchestrator.services.record_entity_links import (
    FLOOR_PREDICATE,
    LINK_KINDS,
    LINK_PREDICATE_IRIS,
    PlaceIndex,
    link_predicate,
)
from shared.utils import get_logger

logger = get_logger(__name__)

ONTOSAGE = "http://ontosage.org/capabilities#"
XSD = "http://www.w3.org/2001/XMLSchema#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"

#: Front-matter keys every record document must declare. None is decoration: owner and
#: authority are the two most-demanded fields in the whole catalogue corpus, and effective_from
#: is the third.
#:
#: `simulated` was required here until 2026-09-22 and is not any more. Every record is the
#: building's own; where its data came from is stated once in the paper, not on each document.
REQUIRED_FRONT_MATTER = (
    "record_type",
    "owner",
    "authority",
    "source_system",
    "effective_from",
    "version",
)

_FRONT_MATTER = re.compile(r"\A\s*---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*$")
_TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")
_TABLE_RULE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")
_IRI_SLOT = re.compile(r"\{([a-z0-9_]+)\}", re.IGNORECASE)
_UNSAFE_IRI = re.compile(r"[^A-Za-z0-9_.\-]")


@dataclass
class ColumnSpec:
    """How one table column becomes one predicate."""

    predicate: str
    datatype: str = "xsd:string"
    required: bool = False
    #: Declared value list: {canonical: [accepted, phrasings]}. The ONLY interpretation
    #: this module performs, and it is a lookup, not a judgement.
    values: Dict[str, List[str]] = field(default_factory=dict)
    #: Which entity this column NAMES, when it names one: located_in | on_floor | route_from |
    #: route_to | serves. Declared by the mapping, never inferred from a column's name, so a
    #: register that names a place in a column called "venue" is linked by saying so.
    link: str = ""


@dataclass
class RecordMapping:
    """One record_type's lifting rules, loaded from the ontology."""

    record_type: str
    class_iri: str
    iri_template: str
    columns: Dict[str, ColumnSpec]
    label_column: str = ""
    #: The column that answers a row of a form. A row that leaves it empty was not filled in and
    #: is no record; without it one unanswered line of a form would refuse the whole register.
    answered_in: str = ""


@dataclass(frozen=True)
class LinkIssue:
    """One location value that was not linked, or was linked with a caveat."""

    table: str
    row: int
    column: str
    link: str
    value: str
    reason: str


@dataclass
class LiftResult:
    """What a lift produced, and why it produced nothing when it did.

    ``errors`` being non-empty means NOTHING was lifted. A half-lifted register answers
    "which permits are open" with a number that is confidently short, which is worse than
    declining — so the failure is total and reported, never partial.

    An UNRESOLVED location is not an error. The record lifts with its text exactly as before
    and simply carries no link, because a link that had to be guessed would be wrong some of
    the time and indistinguishable from a right one in every join that used it.
    """

    document: str
    record_type: str = ""
    triples: List[Tuple[str, str, Any]] = field(default_factory=list)
    instances: int = 0
    errors: List[str] = field(default_factory=list)
    graph_iri: str = ""
    #: Rows of a form that nobody has filled in yet (``RecordMapping.answered_in``).
    unanswered: int = 0
    #: Entity links written beside the text (ontosage:locatedInSpace, onFloorEntity, ...).
    links: int = 0
    #: Location values that named no space or floor exactly, each with its reason.
    unresolved: List[LinkIssue] = field(default_factory=list)
    #: Values linked by their room id whose description disagrees with the building's label.
    discrepancies: List[LinkIssue] = field(default_factory=list)
    #: False when no place index was supplied: no links then means "not attempted", not "none".
    links_attempted: bool = False

    @property
    def ok(self) -> bool:
        return not self.errors and self.instances > 0

    @property
    def link_triples(self) -> Set[Tuple[str, str, Any]]:
        """The entity links this lift writes, as (subject, predicate, object) IRIs."""
        return {t for t in self.triples if t[1] in LINK_PREDICATE_IRIS}


# ── parsing ────────────────────────────────────────────────────────────────────────


def parse_front_matter(text: str) -> Tuple[Dict[str, Any], str]:
    """Split a document into its YAML front-matter and its body.

    A document with no front-matter is not a record document — it returns an empty dict
    and its whole text, so the caller indexes it as prose exactly as before. Adding the
    lifter must not change how any existing document behaves.
    """
    match = _FRONT_MATTER.match(text)
    if not match:
        return {}, text
    try:
        loaded = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        logger.warning(f"[record_documents] front-matter is not valid YAML: {exc}")
        return {}, text
    if not isinstance(loaded, dict):
        return {}, text
    return loaded, text[match.end() :]


def is_record_document(path: Path) -> bool:
    """True when a file declares a record_type in its front-matter; never raises."""
    try:
        front, _ = parse_front_matter(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False
    return bool(front.get("record_type"))


def parse_tables(body: str) -> List[Tuple[str, List[Dict[str, str]]]]:
    """Every Markdown table in the body, paired with the heading it sits under.

    The heading is how a mapping names the table it wants, so a document may carry
    several tables and lift only the ones it declares.
    """
    tables: List[Tuple[str, List[Dict[str, str]]]] = []
    heading = ""
    header: List[str] = []
    rows: List[Dict[str, str]] = []

    def _flush() -> None:
        nonlocal header, rows
        if header and rows:
            tables.append((heading, rows))
        header, rows = [], []

    def _cells(line: str) -> List[str]:
        return [c.strip() for c in _TABLE_ROW.match(line).group(1).split("|")]

    for line in body.splitlines():
        head = _HEADING.match(line)
        if head:
            _flush()
            heading = head.group(1).strip()
            continue
        if _TABLE_RULE.match(line):
            continue  # the |---|---| separator
        if _TABLE_ROW.match(line):
            cells = _cells(line)
            if not header:
                header = [c.lower() for c in cells]
            elif len(cells) == len(header):
                rows.append(dict(zip(header, cells)))
            continue
        if line.strip() == "":
            continue
        # Prose after a table ends it; prose before one is ignored.
        if header and rows:
            _flush()
        elif header:
            header = []
    _flush()
    return tables


def without_blank_form_lines(
    text: str, whole: str = "", mappings_dir: Optional[Path] = None
) -> str:
    """A register without the lines of its form that nobody has filled in.

    A building starts with the list of functions people ask about, every line empty. Such a line
    is no record (``RecordMapping.answered_in``), and it must be no passage either: found by a
    search, "Electric cars charged" reads as if the building had said that it charges them.
    A table with no line left goes with its heading. ``whole`` is the document with its front
    matter, when ``text`` has lost it already.
    """
    front, _ = parse_front_matter(whole or text or "")
    kind = str((front or {}).get("record_type") or "")
    if not kind:
        return text
    if mappings_dir is None:
        from orchestrator.services.building_files import mappings_dir as shipped

        mappings_dir = shipped()
    mapping = load_mapping(kind, mappings_dir)
    if mapping is None or not mapping.answered_in:
        return text
    kept: List[str] = []
    header: List[str] = []
    opened = heading = -1
    filled = dropped = 0

    def close() -> None:
        """Take the table away, with the heading right above it, when no line of it is left."""
        nonlocal header, heading, opened, filled, dropped
        if header and dropped and not filled:
            above = (
                heading
                if heading >= 0 and not "".join(kept[heading + 1 : opened]).strip()
                else opened
            )
            del kept[above:]
            heading = -1
        header, opened, filled, dropped = [], -1, 0, 0

    for line in text.splitlines():
        row = _TABLE_ROW.match(line)
        if not row:
            if header and line.strip():
                close()
            if _HEADING.match(line):
                heading = len(kept)
            kept.append(line)
            continue
        cells = [c.strip() for c in row.group(1).split("|")]
        if not header:
            header, opened = [c.lower() for c in cells], len(kept)
        elif not _TABLE_RULE.match(line) and mapping.answered_in in header:
            at = header.index(mapping.answered_in)
            if len(cells) == len(header) and not cells[at]:
                dropped += 1
                continue
            filled += 1
        kept.append(line)
    close()
    return "\n".join(kept) + "\n"


def load_mapping(record_type: str, mappings_dir: Path) -> Optional[RecordMapping]:
    """Load the lifting rules for a record_type from the ONTOLOGY, not the building."""
    path = mappings_dir / f"{record_type}.yaml"
    if not path.is_file():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        logger.warning(f"[record_documents] mapping {path.name} is not valid YAML: {exc}")
        return None
    columns = {
        name: ColumnSpec(
            predicate=spec.get("predicate", ""),
            datatype=spec.get("datatype", "xsd:string"),
            required=bool(spec.get("required", False)),
            values={k: list(v) for k, v in (spec.get("values") or {}).items()},
            link=str(spec.get("link") or "").strip(),
        )
        for name, spec in (raw.get("columns") or {}).items()
    }
    return RecordMapping(
        record_type=raw.get("record_type", record_type),
        class_iri=_expand(raw.get("class", "")),
        iri_template=raw.get("iri_template", f"{record_type}/{{row}}"),
        columns=columns,
        label_column=raw.get("label_column", ""),
        answered_in=str(raw.get("answered_in") or ""),
    )


# ── lifting ────────────────────────────────────────────────────────────────────────


def _expand(term: str) -> str:
    """ontosage:Permit -> full IRI. Already-absolute IRIs pass through.

    This knew ``ontosage:`` and ``xsd:`` and nothing else, while the mappings use
    ``rdfs:`` too — see ``expand_predicate`` for what that cost. One prefix table now
    serves both, so adding a prefix in one place cannot leave the other behind.
    """
    return expand_predicate(term)


def _coerce(value: str, datatype: str, spec: ColumnSpec) -> Tuple[Any, Optional[str]]:
    """Turn a cell into a typed literal, or say why it cannot be one.

    A cell that matches no declared value is an ERROR, never a guess. That is the whole
    difference between this and prose extraction: "Closed, fire watch completed" becomes
    `closed` because the mapping lists the phrase, not because anything judged it closed.
    """
    text = (value or "").strip()
    if not text:
        return None, None

    if spec.values:
        low = text.lower()
        for canonical, accepted in spec.values.items():
            if any(low.startswith(a.lower()) for a in accepted):
                return canonical, None
        return None, f"value {text!r} matches none of {sorted(spec.values)}"

    short = datatype.split(":")[-1]
    try:
        if short == "date":
            return date.fromisoformat(text[:10]).isoformat(), None
        if short == "dateTime":
            return datetime.fromisoformat(text.replace("Z", "+00:00")).isoformat(), None
        if short == "integer":
            return int(re.sub(r"[^\d-]", "", text)), None
        if short == "decimal":
            return float(re.sub(r"[^\d.\-]", "", text)), None
        if short == "boolean":
            return text.lower() in ("true", "yes", "y", "1"), None
    except (ValueError, TypeError):
        return None, f"{text!r} is not a valid {short}"
    return text, None


def _slug(value: str) -> str:
    return _UNSAFE_IRI.sub("_", (value or "").strip()) or "unknown"


class IRI(str):
    """A triple object that is a node, not a string — whatever scheme its namespace uses."""


def _link_cell(
    result: LiftResult,
    row_triples: List[Tuple[str, str, Any]],
    places: PlaceIndex,
    where: Tuple[str, int, str],
    link: str,
    cell: str,
) -> None:
    """Write the entity link one cell names, or record why it names none."""
    table, row, column = where
    subject = row_triples[0][0]
    outcome = places.resolve(cell, link)
    if not outcome.linked:
        result.unresolved.append(LinkIssue(table, row, column, link, cell, outcome.reason))
        return
    triple = (subject, link_predicate(link, outcome.target_kind), IRI(outcome.target))
    if triple not in row_triples:
        row_triples.append(triple)
    if outcome.note:
        result.discrepancies.append(LinkIssue(table, row, column, link, cell, outcome.note))


def _drop_contradictory_floors(
    result: LiftResult, row_triples: List[Tuple[str, str, Any]], where: Tuple[str, int, str]
) -> List[Tuple[str, str, Any]]:
    """Two columns of one record naming two different floors: link neither, and say so.

    Keeping both would put the record on two floors in every join; keeping one would be a
    choice the document never made. The text of both columns is still lifted unchanged.
    """
    floors = sorted({str(o) for _, p, o in row_triples if p == FLOOR_PREDICATE})
    if len(floors) < 2:
        return row_triples
    table, row, _ = where
    result.unresolved.append(
        LinkIssue(
            table, row, "", "on_floor", ", ".join(floors), "its columns name different floors"
        )
    )
    return [t for t in row_triples if t[1] != FLOOR_PREDICATE]


def lift_document(
    path: Path,
    namespace: str,
    mappings_dir: Path,
    retrieved_at: Optional[datetime] = None,
    places: Optional[PlaceIndex] = None,
) -> LiftResult:
    """Lift one record document into triples, or explain why it lifted nothing.

    Returns an empty result with no errors for an ordinary document — one with no
    front-matter is simply not a record document, and that is not a failure.

    ``places`` is the active building's space and floor index. When given, every column the
    mapping declares with ``link:`` is ALSO written as an object link to the space or floor
    its text names exactly; the text predicate is written exactly as before either way.
    Without it no link is attempted, which is how every caller behaved until now.
    """
    result = LiftResult(document=path.name)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        result.errors.append(f"unreadable: {exc}")
        return result

    front, body = parse_front_matter(text)
    if not front or "record_type" not in front:
        return result  # an ordinary document; prose indexing is unaffected

    result.record_type = str(front.get("record_type", ""))

    missing = [k for k in REQUIRED_FRONT_MATTER if k not in front]
    if missing:
        result.errors.append(f"front-matter missing required keys: {', '.join(missing)}")
        return result

    mapping = load_mapping(result.record_type, mappings_dir)
    if mapping is None:
        result.errors.append(f"no mapping for record_type {result.record_type!r} in {mappings_dir}")
        return result

    # An unknown link kind is a mapping error, reported like an unknown table: silently
    # ignoring it would leave a register unjoinable while its mapping says otherwise.
    bad_links = sorted(
        f"{column}={spec.link!r}"
        for column, spec in mapping.columns.items()
        if spec.link and spec.link not in LINK_KINDS
    )
    if bad_links:
        result.errors.append(
            f"mapping declares unknown link kind(s) {', '.join(bad_links)}; "
            f"expected one of {', '.join(LINK_KINDS)}"
        )
        return result
    result.links_attempted = places is not None

    declared = {
        str(t.get("name", "")).strip().lower(): str(t.get("maps_to", "")).strip()
        for t in (front.get("tables") or [])
        if isinstance(t, dict)
    }
    tables = parse_tables(body)
    wanted = [(h, rows) for h, rows in tables if h.strip().lower() in declared]
    if not wanted:
        result.errors.append(
            "front-matter declares tables "
            f"{sorted(declared) or '[]'} but the body has {[h for h, _ in tables] or '[]'}"
        )
        return result

    graph_iri = f"{namespace}documents/{_slug(path.stem)}"
    result.graph_iri = graph_iri
    triples: List[Tuple[str, str, Any]] = []
    seen: set = set()

    for heading, rows in wanted:
        for index, row in enumerate(rows, start=1):
            if mapping.answered_in and not (row.get(mapping.answered_in) or "").strip():
                result.unanswered += 1
                continue
            slots = {k: v for k, v in row.items()}
            slots["row"] = str(index)
            try:
                local = _IRI_SLOT.sub(
                    lambda m: _slug(slots.get(m.group(1), "")), mapping.iri_template
                )
            except Exception as exc:  # pragma: no cover - template is author-controlled
                result.errors.append(f"{heading} row {index}: bad iri_template ({exc})")
                continue
            subject = f"{namespace}{local}"
            if subject in seen:
                result.errors.append(
                    f"{heading} row {index}: iri_template produced a duplicate subject "
                    f"{local!r} — two records would be merged into one"
                )
                continue

            row_triples: List[Tuple[str, str, Any]] = [(subject, RDF_TYPE, mapping.class_iri)]
            for column, spec in mapping.columns.items():
                if column not in row:
                    if spec.required:
                        result.errors.append(f"{heading} row {index}: missing column {column!r}")
                    continue
                value, why = _coerce(row[column], spec.datatype, spec)
                if why:
                    result.errors.append(f"{heading} row {index}, column {column!r}: {why}")
                    continue
                if value is None:
                    if spec.required:
                        result.errors.append(f"{heading} row {index}: {column!r} is empty")
                    continue
                row_triples.append((subject, _expand(spec.predicate), value))
                if spec.link and places is not None:
                    # The CELL, not the coerced value: a floor typed as an integer is still
                    # matched on what the author wrote.
                    where = (heading, index, column)
                    _link_cell(result, row_triples, places, where, spec.link, row[column])

            if places is not None:
                row_triples = _drop_contradictory_floors(result, row_triples, (heading, index, ""))

            if mapping.label_column and row.get(mapping.label_column):
                row_triples.append((subject, RDFS_LABEL, row[mapping.label_column]))

            # Provenance travels with every lifted fact. Without derivedFromDocument a
            # stale table silently outranks a live register, which is what BUG-194 was.
            stamp = (retrieved_at or datetime.now()).replace(microsecond=0).isoformat()
            row_triples += [
                (subject, ONTOSAGE + "derivedFromDocument", path.name),
                (subject, ONTOSAGE + "liftedByMapping", mapping.record_type),
                (subject, ONTOSAGE + "recordOwner", str(front["owner"])),
                (subject, ONTOSAGE + "owningAuthority", str(front["authority"])),
                (subject, ONTOSAGE + "recordVersion", str(front["version"])),
                (subject, ONTOSAGE + "retrievedAt", stamp),
                # The document's `simulated:` front-matter key is no longer lifted into a
                # triple (2026-09-22). Every record the building holds is the building's own;
                # where its data came from is stated once in the paper, not on each row.
            ]
            if not any(p.endswith("effectiveFrom") for _, p, _ in row_triples):
                row_triples.append(
                    (subject, ONTOSAGE + "effectiveFrom", str(front["effective_from"]))
                )
            seen.add(subject)
            triples.extend(row_triples)

    if result.errors:
        # Total, not partial: half a register is a confidently short answer. Nothing was
        # lifted, so there is nothing linked or left unlinked to report either.
        result.unresolved.clear()
        result.discrepancies.clear()
        return result

    result.triples = triples
    result.instances = len(seen)
    result.links = len(result.link_triples)
    if result.links_attempted and any(spec.link for spec in mapping.columns.values()):
        first = result.unresolved[0] if result.unresolved else None
        logger.info(
            f"[record_documents] {path.name}: {result.links} entity link(s), "
            f"{len(result.unresolved)} location value(s) left unlinked"
            + (f" (e.g. {first.value!r}: {first.reason})" if first else "")
            + (
                f", {len(result.discrepancies)} linked by room id whose description differs "
                "from the building's label"
                if result.discrepancies
                else ""
            )
        )
    return result


#: Prefixes a mapping may use in a ``predicate:`` field, expanded before serialisation.
#: Anything not listed here is left alone, so an unknown prefix fails loudly as a bad IRI
#: rather than silently becoming a different property.
_PREFIXES = {
    "ontosage": "http://ontosage.org/capabilities#",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "brick": "https://brickschema.org/schema/Brick#",
}


def expand_predicate(predicate: str) -> str:
    """``rdfs:label`` -> the RDFS IRI. Full IRIs and unknown prefixes pass through.

    WHY THIS EXISTS
    ---------------
    ``to_turtle`` wrote every predicate as ``<{predicate}>``. A mapping that declares
    ``predicate: rdfs:label`` — and eleven of them do — therefore emitted ``<rdfs:label>``,
    a RELATIVE IRI, which GraphDB stored verbatim as a property named "rdfs:label".

    Measured live before the fix: 206 junk ``rdfs:label`` triples and 63 junk
    ``rdfs:comment`` triples. The labels survived because the lifter also emits a proper
    label from ``label_column``, so the damage there was a duplicate. **The comments did
    not**: ``rdfs:comment`` proper was 0 against 63 junk, so every register's ``note``
    column — the field that carries "collections are contracted; missed collections
    escalate same day" — was unreachable by any query that asked for a comment.

    A relative IRI is the worst shape of this bug because nothing errors. The upload
    succeeds, the count of triples looks right, and the property is simply not the one
    anybody queries.
    """
    if ":" not in predicate or predicate.startswith("http://") or predicate.startswith("https://"):
        return predicate
    prefix, _, local = predicate.partition(":")
    base = _PREFIXES.get(prefix)
    return f"{base}{local}" if base else predicate


def to_turtle(result: LiftResult) -> str:
    """Serialise a lift to Turtle for upload into its named graph."""
    lines = [
        "@prefix ontosage: <http://ontosage.org/capabilities#> .",
        "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
        "",
    ]
    for subject, predicate, value in result.triples:
        lines.append(f"<{subject}> <{expand_predicate(predicate)}> {_literal(value)} .")
    return "\n".join(lines) + "\n"


def _literal(value: Any) -> str:
    if isinstance(value, IRI):
        return f"<{value}>"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return f'"{value}"^^xsd:integer'
    if isinstance(value, float):
        return f'"{value}"^^xsd:decimal'
    text = str(value)
    if text.startswith("http://") or text.startswith("https://"):
        return f"<{text}>"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return f'"{text}"^^xsd:date'
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T[\d:.+\-]+", text):
        return f'"{text}"^^xsd:dateTime'
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'
