# -*- coding: utf-8 -*-
"""The building's registers (contracts, work orders, bookings and 37 more) as forms to fill in.

A register is a Markdown document with a YAML header, and a mapping that turns each of its rows into
facts (``record_documents.py``). That is easy to keep and hard to begin: the manager who has the
contracts in a spreadsheet had to learn the columns, the words each column accepts and the header.
This gives the form out as a spreadsheet, takes it back, says which cell is wrong and why, and
writes the document. The rows are checked by the lifting itself, so what passes here is read there.

The kinds are the files of ``ontology/record_documents``; nothing here names a building.
"""

from __future__ import annotations

import functools
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import yaml

from orchestrator.services import building_files as files
from orchestrator.services import record_documents as records
from orchestrator.services import sheets
from orchestrator.services.record_entity_links import PlaceIndex
from shared.config import settings

_REPO = Path(__file__).resolve().parents[2]
#: What the header of a register says about where it comes from, and the words the form asks with.
ABOUT = (
    ("owner", "Who keeps this register, as a role", "Facilities Manager"),
    ("authority", "Whose decision its content is", "Estates"),
    ("source_system", "Where it was taken from", "Spreadsheet"),
)
_IN_WORDS = {
    "date": "A date, as 2027-03-31.",
    "dateTime": "A date and time, as 2027-03-31T09:00.",
    "integer": "A whole number.",
    "decimal": "A number, without its unit.",
    "boolean": "Yes or No.",
}
_LINKS = {
    "located_in": "The room it is in, by its number or name in the building's model.",
    "on_floor": "The floor it is on.",
    "serves": "The room or floor it serves.",
    "route_from": "Where the route starts.",
    "route_to": "Where the route ends.",
}


@dataclass
class Register:
    """One kind of record: its form, and the document the building has of it."""

    kind: str
    title: str
    columns: List[sheets.Column]
    document: str = ""
    rows: List[Dict[str, str]] = field(default_factory=list)
    about: Dict[str, str] = field(default_factory=dict)


# ------------------------------------------------------------------ the kinds
def _title(path: Path) -> str:
    """The kind's name in words, from the first line of its mapping."""
    first = path.read_text(encoding="utf-8").splitlines()[0]
    named = re.match(r"#\s*(.+?)\s*->", first)
    return named[1] if named else path.stem.replace("_", " ").capitalize()


@functools.lru_cache(maxsize=1)
def _explained() -> Dict[str, str]:
    """What to write in the columns that their kind does not explain (config/record_columns.yaml)."""
    path = files.config_file("record_columns.yaml")
    held = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return {str(k): str(v) for k, v in ((held or {}).get("columns") or {}).items()}


def _column(kind: str, name: str, spec: records.ColumnSpec) -> sheets.Column:
    says = (
        _explained().get(f"{kind}.{name}")
        or _LINKS.get(spec.link)
        or _IN_WORDS.get(spec.datatype.split(":")[-1])
        or _explained().get(name, "")
    )
    choices = tuple(words[0] for words in spec.values.values() if words)
    return sheets.Column(name, says if not choices else "", spec.required, choices)


def _mapping(kind: str) -> records.RecordMapping:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", kind or ""):
        raise ValueError(f"there is no kind of record called '{kind}'")
    found = records.load_mapping(kind, files.mappings_dir())
    if found is None:
        raise ValueError(f"there is no kind of record called '{kind}'")
    return found


def _documents() -> Dict[str, Path]:
    """The building's document of each kind it has one of."""
    held = files.folder() / "documents"
    out: Dict[str, Path] = {}
    for path in sorted(held.glob("*.md")) if held.is_dir() else []:
        front, _ = records.parse_front_matter(path.read_text(encoding="utf-8", errors="replace"))
        if front.get("record_type"):
            out.setdefault(str(front["record_type"]), path)
    return out


def _table_of(path: Path) -> Tuple[Dict[str, Any], str, List[Dict[str, str]]]:
    """A document's header, the name of the table it declares, and that table's rows."""
    front, body = records.parse_front_matter(path.read_text(encoding="utf-8", errors="replace"))
    declared = [
        str(t.get("name", "")).strip() for t in front.get("tables") or [] if isinstance(t, dict)
    ]
    wanted = {d.lower() for d in declared}
    rows: List[Dict[str, str]] = []
    for heading, held in records.parse_tables(body):
        if heading.strip().lower() in wanted:
            rows += held
    return front, declared[0] if declared else "", rows


def register(kind: str) -> Register:
    """One kind of record, with the rows the building has of it."""
    mapping, path = _mapping(kind), files.mappings_dir() / f"{kind}.yaml"
    out = Register(kind, _title(path), [_column(kind, n, s) for n, s in mapping.columns.items()])
    held = _documents().get(kind)
    if held is not None:
        front, _name, out.rows = _table_of(held)
        out.document = held.name
        out.about = {k: str(front.get(k) or "") for k, _, _ in ABOUT}
        named = {c.name for c in out.columns}
        extra = [c for c in (out.rows[0] if out.rows else {}) if c not in named]
        out.columns += [sheets.Column(c, "Kept in the document and not read.") for c in extra]
    return out


def listing() -> List[Dict[str, Any]]:
    """Every kind of record, and what the building has of it."""
    held = _documents()
    out = []
    for path in sorted(files.mappings_dir().glob("*.yaml")):
        mapping = records.load_mapping(path.stem, files.mappings_dir())
        if mapping is None:
            continue
        rows = _table_of(held[path.stem])[2] if path.stem in held else []
        answered = mapping.answered_in
        filled = [r for r in rows if not answered or (r.get(answered) or "").strip()]
        out.append(
            {
                "kind": path.stem,
                "title": _title(path),
                "document": held[path.stem].name if path.stem in held else "",
                "rows": len(filled),
                "to_fill_in": len(rows) - len(filled),
                "columns": len(mapping.columns),
            }
        )
    return sorted(out, key=lambda r: r["title"].lower())


def described(kind: str) -> Dict[str, Any]:
    """One kind for the page: its columns in words, its rows, and the questions about it."""
    held = register(kind)
    return {
        "kind": kind,
        "title": held.title,
        "document": held.document,
        "columns": [
            {"name": c.name, "says": c.says, "needed": c.needed, "choices": list(c.choices)}
            for c in held.columns
        ],
        "rows": held.rows[:200],
        "row_count": len(held.rows),
        "about": [
            {"name": n, "says": says, "value": held.about.get(n) or usual}
            for n, says, usual in ABOUT
        ],
    }


# ------------------------------------------------------------------ the form
def form(kind: str, as_what: str = "xlsx") -> Tuple[str, bytes]:
    """The form as a file: with the rows there are, or empty, or with the lines to answer."""
    held = register(kind)
    rows = held.rows or _lines_to_answer(kind)
    name = f"{settings.BUILDING_ID}_{kind}"
    if as_what == "csv":
        return f"{name}.csv", sheets.as_csv([c.name for c in held.columns], rows)
    intro = f"{held.title}. A star marks a column that has to be filled in in every row."
    return f"{name}.xlsx", sheets.as_workbook([(held.title, held.columns, rows)], intro)


def _lines_to_answer(kind: str) -> List[Dict[str, str]]:
    """The lines a new building's form comes with, for a kind that lists what to answer."""
    for root in (Path("/app/config"), _REPO / "config"):
        for path in (root / "building_template" / "documents").glob("*.md"):
            front, _name, rows = _table_of(path)
            if front.get("record_type") == kind:
                return rows
    return []


# ------------------------------------------------------------------ taking it back
def _in_a_table(cell: str) -> str:
    """A cell that keeps its row whole: a bar or a line break in it would end the cell or the row."""
    return re.sub(r"\s*[\r\n]+\s*", "; ", str(cell or "").strip()).replace("|", "/")


def _table(columns: Sequence[str], rows: Sequence[Dict[str, str]]) -> str:
    lines = [f"| {' | '.join(columns)} |", f"|{'---|' * len(columns)}"]
    lines += [f"| {' | '.join(_in_a_table(r.get(c, '')) for c in columns)} |" for r in rows]
    return "\n".join(lines)


def _new_document(kind: str, title: str, table: str, about: Dict[str, str]) -> str:
    front = {
        "record_type": kind,
        **{k: (about.get(k) or usual) for k, _, usual in ABOUT},
        "effective_from": date.today().isoformat(),
        "version": "1.0",
        "tables": [{"name": title, "maps_to": kind}],
    }
    header = yaml.safe_dump(front, sort_keys=False, allow_unicode=True)
    return f"---\n{header}---\n\n# {title}: {settings.BUILDING_NAME}\n\n## {title}\n\n{table}\n"


def _next_version(said: str) -> str:
    """3.2 becomes 3.3, and anything that is no such number stays."""
    parts = re.fullmatch(r"(.*?)(\d+)", said.strip())
    return f"{parts[1]}{int(parts[2]) + 1}" if parts else said


def _in_place(text: str, name: str, table: str, about: Dict[str, str]) -> str:
    """The document with its declared table replaced. The rest of what it says stays as it is."""
    lines, out, i, done = text.splitlines(), [], 0, False
    under = False
    while i < len(lines):
        head = re.match(r"^#{1,6}\s+(.*?)\s*$", lines[i])
        if head:
            under = head[1].strip().lower() == name.lower()
        if under and lines[i].lstrip().startswith("|"):
            if not done:
                out.append(table)
                done = True
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                i += 1
            continue
        out.append(lines[i])
        i += 1
    if not done:
        out += ["", f"## {name}", "", table]
    text = "\n".join(out) + "\n"
    head, _, body = text.partition("\n---")
    for key, _says, _usual in ABOUT:
        if about.get(key):
            head = re.sub(
                rf"(?m)^{key}:.*$", lambda _m: f"{key}: {yaml.safe_dump(about[key]).strip()}", head
            )
    head = re.sub(
        r"(?m)^version:\s*(.+)$",
        lambda m: f'version: "{_next_version(m[1].strip(chr(34) + chr(39)))}"',
        head,
    )
    return f"{head}\n---{body}"


@dataclass
class Taken:
    """What an uploaded form comes to: the document it makes, and what is wrong with it."""

    name: str
    text: str
    rows: List[Dict[str, str]]
    wrong: List[str]
    notes: List[str]
    new: int = 0
    changed: int = 0
    gone: int = 0
    #: A date such as 03/04/2026 is in it, and nothing says whether the day comes first.
    ask_dates: bool = False


#: How many names of unknown places a note gives before it counts the rest.
_PLACES_SHOWN = 8

_DATE = re.compile(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?:[ T]+(\d{1,2}):(\d{2})(?::\d{2})?)?")


def _dates(kind: str, rows: List[Dict[str, str]], order: str) -> Tuple[List[Dict[str, str]], bool]:
    """The rows with dates such as 31/03/2027 written as 2027-03-31, and whether to ask.

    Which of the two numbers is the day is taken from the dates that can be read in one way only.
    When there are none, or they disagree, it is not guessed.
    """
    kept_as = {n: s.datatype.split(":")[-1] for n, s in _mapping(kind).columns.items()}
    cells = [(r, c, _DATE.fullmatch((r.get(c) or "").strip())) for r in rows for c in kept_as]
    found = [(r, c, m) for r, c, m in cells if m and kept_as[c] in ("date", "dateTime")]
    pairs = [(int(m[1]), int(m[2])) for _r, _c, m in found]
    shown = {"day-first" for a, b in pairs if a > 12} | {"month-first" for a, b in pairs if b > 12}
    if order not in ("day-first", "month-first"):
        order = shown.pop() if len(shown) == 1 else ""
    if not order and any(a != b for a, b in pairs):
        return rows, True
    out = {id(r): dict(r) for r in rows}
    for row, column, m in found:
        day, month = (m[2], m[1]) if order == "month-first" else (m[1], m[2])
        at = f"T{int(m[4]):02d}:{m[5]}" if m[4] and kept_as[column] == "dateTime" else ""
        out[id(row)][column] = f"{m[3]}-{int(month):02d}-{int(day):02d}{at}"
    return list(out.values()), False


def take(
    kind: str,
    filename: str,
    content: bytes,
    *,
    add: bool = False,
    about: Optional[Dict[str, str]] = None,
    dates: str = "",
    places: Optional[PlaceIndex] = None,
) -> Taken:
    """Read a filled-in form and make the document of it. Nothing is written here.

    ``add`` keeps the rows there are and puts the form's rows with them; a row with the same first
    column takes the place of the one before. Otherwise the form is the whole register.
    ``places`` are the rooms and floors of the model; with them, a name in the form that is none
    of these is said.
    """
    held, about = register(kind), about or {}
    known = [c.name for c in held.columns]
    sent = next(iter(sheets.read(filename, content, known)))
    missing = [c.name for c in held.columns if c.needed and c.name not in sent.header]
    unknown = [h for h in sent.header if h not in known]
    rows, ask_dates = _dates(kind, sent.rows, dates)
    key = known[0]
    before = {r.get(key, ""): r for r in held.rows}
    after = {r.get(key, ""): r for r in rows}
    if add:
        rows = [after.pop(r.get(key, ""), r) for r in held.rows] + [
            r for r in rows if r.get(key, "") not in before
        ]
    columns = [c for c in known if any(r.get(c) for r in rows) or c in sent.header]
    columns += unknown
    out = Taken(held.document or f"{kind}_register.md", "", rows, [], [], ask_dates=ask_dates)
    now = {r.get(key, ""): r for r in rows}
    out.new = sum(1 for k in now if k not in before)
    out.gone = sum(1 for k in before if k not in now)
    out.changed = sum(
        1
        for k, r in now.items()
        if k in before and any((r.get(c) or "") != (before[k].get(c) or "") for c in columns)
    )
    if ask_dates:
        out.wrong.append("a date in it can be read two ways, such as 03/04/2027")
    if missing:
        out.wrong.append(f"these columns are needed and are not in the file: {', '.join(missing)}")
    if unknown:
        out.notes.append(f"these columns are kept and not read: {', '.join(unknown)}")
    table = _table(columns, rows)
    if held.document:
        path = files.folder() / "documents" / held.document
        name = _table_of(path)[1] or held.title
        out.text = _in_place(path.read_text(encoding="utf-8"), name, table, about)
    else:
        out.text = _new_document(kind, held.title, table, about)
    if not out.wrong:
        given = {v.strip() for r in after.values() for v in r.values() if v}
        out.wrong, notes = _checked(out, sent if not add else None, places, given)
        out.notes += notes
    return out


def _not_in_the_model(issues: Sequence[records.LinkIssue], line_of: Callable[[int], str]) -> str:
    """The places named in a form that are no room or floor of the model, or ''.

    Such a row is kept, and it is linked to nothing: a room number with a slip in it made a row
    that no question about the room found, and only the server's log said so.
    """
    first: Dict[str, int] = {}
    for issue in issues:
        # The name of a piece of equipment is looked for among the rooms too, and is seldom one.
        if not issue.column.endswith("name"):
            first.setdefault(issue.value.strip(), issue.row)
    if not first:
        return ""
    shown = [f'"{name}" ({line_of(row)})' for name, row in list(first.items())[:_PLACES_SHOWN]]
    more = len(first) - len(shown)
    said = ", ".join(shown) + (f" and {more} more" if more else "")
    return (
        f"no room or floor of the model has this name, so a question about the place may miss "
        f"its row: {said}"
    )


def _checked(
    taken: Taken,
    sent: Optional[sheets.Sheet],
    places: Optional[PlaceIndex] = None,
    given: Optional[Set[str]] = None,
) -> Tuple[List[str], List[str]]:
    """What the lifting says of the document; its row numbers put as the spreadsheet's lines."""
    with tempfile.TemporaryDirectory() as made:
        path = Path(made) / taken.name
        path.write_text(taken.text, encoding="utf-8")
        read_as = records.lift_document(
            path, settings.BUILDING_NAMESPACE, files.mappings_dir(), places=places
        )

    def line_of(number: int) -> str:
        if sent is None or number > len(sent.lines):
            return f"row {number}"
        return f"line {sent.lines[number - 1]}"

    def by_line(said: str) -> str:
        found = re.match(r".*? row (\d+)(.*)", said, re.S)
        return f"{line_of(int(found[1]))}{found[2]}" if found else said

    if read_as.errors:
        return [by_line(e) for e in read_as.errors], []
    notes = [f"{read_as.instances} records are read"]
    if read_as.unanswered:
        notes.append(f"{read_as.unanswered} lines are not filled in and are left out")
    lost = len(taken.rows) - read_as.instances - read_as.unanswered
    if lost > 0:
        return [f"{lost} rows are not read; look for a row with more cells than the header"], []
    # Of rows that were there before this form, nothing new is to be said.
    issues = [i for i in read_as.unresolved if given is None or i.value.strip() in given]
    astray = _not_in_the_model(issues, line_of)
    return [], notes + ([astray] if astray else [])
