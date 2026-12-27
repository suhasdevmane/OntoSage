# -*- coding: utf-8 -*-
"""The building's documents, section by section, as a reader finds things in them.

"Are you keeping a record of what I ask?" was answered "no", and the governance statement says
that conversations are kept for six months. The document search had found that statement: it cuts
a document every 400 words and shows the first 900 characters of a piece, and the line stood
further down. "Anything they should know before drilling?" found nothing of the asbestos rule for
the same reason (BUG-2161).

A document is cut here where its author cut it, at its headings, and each paragraph and list item
is searched by itself under its heading. What is shown is the section it stands in. A table that
is a register is left out: its rows are read, counted and searched as records.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, List, Optional, Sequence, Tuple

from shared.utils import get_logger

logger = get_logger(__name__)

KINDS = (".md", ".txt", ".pdf")
#: A section longer than this is shown in parts, each cut between two paragraphs.
_SHOWN = 1000
#: A paragraph of a file without headings, in characters: a page of a PDF is one long text.
_PARAGRAPH = 700
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
_RULE_RE = re.compile(r"^\s*\|?\s*:?-{2,}")
#: How a record was made is for the people who keep the building's files.
_HOW_IT_WAS_MADE_RE = re.compile(
    r"\b(?:synthetic|fictional|demonstration\s+record|simulated)\b", re.IGNORECASE
)
#: What a heading says in every document says nothing of any.
_NO_HEADING = frozenset({"overview", "introduction", "notes", "general", "retrieval", "scope"})


@dataclass(frozen=True)
class Passage:
    """A section of a document, or a part of a long one."""

    document: str
    title: str
    heading: str
    text: str
    blocks: Tuple[str, ...]  # its paragraphs and items, each searched by itself


def _plain(text: str) -> str:
    """Markdown without its marks."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return " ".join(re.sub(r"(\*\*|__|`)", "", text).split())


def _row_blocks(rows: Sequence[str]) -> List[str]:
    """The rows of a table as sentences: "role: Data Protection Officer; contact: ..."."""
    cells = [[_plain(c) for c in r.strip().strip("|").split("|")] for r in rows]
    cells = [c for c, r in zip(cells, rows) if not _RULE_RE.match(r)]
    if len(cells) < 2:
        return []
    names = cells[0]
    return [
        "; ".join(f"{n}: {v}" if n else v for n, v in zip(names, row) if v) for row in cells[1:]
    ]


def _blocks(lines: Sequence[str], keep_tables: bool) -> Iterator[str]:
    """The paragraphs, list items and table rows of a section, in order."""
    now: List[str] = []
    rows: List[str] = []
    for line in [*lines, ""]:
        if rows and not _ROW_RE.match(line):
            if keep_tables:
                yield from _row_blocks(rows)
            rows = []
        if _ROW_RE.match(line) or not line.strip() or _ITEM_RE.match(line):
            if now:
                yield _plain(" ".join(now))
            now = []
        if _ROW_RE.match(line):
            rows.append(line)
        elif line.strip() and not re.fullmatch(r"\s*[-*_]{3,}\s*", line):
            now.append(_ITEM_RE.sub("", line))
    if now:
        yield _plain(" ".join(now))


def _in_parts(blocks: Sequence[str]) -> Iterator[List[str]]:
    part: List[str] = []
    for block in blocks:
        if part and sum(map(len, part)) + len(block) > _SHOWN:
            yield part
            part = []
        part.append(block)
    if part:
        yield part


def _is_a_register(raw: str) -> bool:
    """Whether the tables of a document are lifted into records."""
    front = re.match(r"\A\ufeff?---\s*\n(.*?)\n---\s*\n", raw.replace("\r\n", "\n"), re.DOTALL)
    return bool(front and re.search(r"(?m)^(?:record_type|tables)\s*:", front.group(1)))


def of_text(raw: str, name: str) -> List[Passage]:
    """The passages of one document."""
    from orchestrator.services.passage_relevance import indexable_text

    keep_tables = not _is_a_register(raw)
    said = " ".join(name.replace("_", " ").replace("-", " ").split())
    title, heading, body = said, "", []  # type: str, str, List[str]
    out: List[Passage] = []

    def close() -> None:
        blocks = [
            b
            for b in _blocks(body, keep_tables)
            if len(b) > 3 and not _HOW_IT_WAS_MADE_RE.search(b)
        ]
        for part in _in_parts(blocks):
            out.append(Passage(said, title, heading, "\n".join(part), tuple(part)))

    text = indexable_text(raw)
    if not re.search(r"(?m)^#{1,6}\s+\S", text):
        # No headings, and a page of a PDF has few empty lines: cut between sentences. Notes
        # that are written a line for each thing are cut at their lines.
        lines = [_plain(line) for line in text.splitlines() if line.strip()]
        whole = sum(line[-1:] in ".!?:;" for line in lines)
        if len(lines) > 2 and whole >= 0.7 * len(lines):
            for line in lines:
                body += [line, ""]
            close()
            return out
        now = ""
        for piece in re.split(r"\n\s*\n|(?<=[.!?])\s+", text):
            piece = _plain(piece)
            if now and len(now) + len(piece) > _PARAGRAPH:
                body += [now, ""]
                now = piece
            else:
                now = f"{now} {piece}".strip()
        body.append(now)
        close()
        return out
    for line in text.splitlines():
        found = _HEADING_RE.match(line)
        if not found:
            body.append(line)
            continue
        close()
        body = []
        words = _plain(found.group(2))
        if len(found.group(1)) == 1:
            title, heading = words, ""
        else:
            heading = words
    close()
    return out


def texts_of(passage: Passage, most: int) -> List[str]:
    """What a passage is searched by: each of its blocks, under the words of its heading."""
    head = passage.heading
    if not head or head.lower() in _NO_HEADING:
        head = passage.title
    return [f"{head}. {block}"[:most] for block in passage.blocks]


def _read(path: Path) -> Optional[str]:
    from orchestrator.services.document_indexer import _read_document

    return _read_document(path)


def of_building(building_id: str, folder: Optional[Path] = None) -> List[Passage]:
    """The passages of every document of a building. One that cannot be read costs only itself."""
    if folder is None:
        from shared.building_paths import resolve_building_dir

        folder = resolve_building_dir(building_id, "documents")
    if folder is None or not Path(folder).is_dir():
        return []
    out: List[Passage] = []
    for path in sorted(Path(folder).iterdir()):
        if not path.is_file() or path.suffix.lower() not in KINDS:
            continue
        try:
            out += of_text(_read(path) or "", path.stem)
        except Exception as exc:
            logger.warning(f"[agent.passages] {path.name} not read: {type(exc).__name__}: {exc}")
    return out
