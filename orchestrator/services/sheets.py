# -*- coding: utf-8 -*-
"""Tables that people keep in a spreadsheet: read into rows of text, and given out as a form.

One reader for the registers and for the lists a model is made from, so that both take what people
have: CSV with commas or semicolons, tab-separated text, or an Excel file with several sheets and a
title above the header.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SUFFIXES = (".csv", ".tsv", ".txt", ".xlsx")
#: A header may stand below a title, but not further down than this.
_TITLE_LINES = 15
#: A spreadsheet runs a cell that starts with one of these. Text that people wrote is given out
#: with an apostrophe before it, as a spreadsheet itself writes such text, and read without it.
_RUNS = ("=", "+", "-", "@")


class NotATable(ValueError):
    """The file holds no table that can be read. The message is for the person who sent it."""


@dataclass
class Sheet:
    """One table: its name, its header, and its rows as header -> cell, with their line numbers."""

    name: str
    header: List[str]
    rows: List[Dict[str, str]] = field(default_factory=list)
    lines: List[int] = field(default_factory=list)


@dataclass(frozen=True)
class Column:
    """One column of a form: what it is called, what goes in it, and whether it may be empty."""

    name: str
    says: str = ""
    needed: bool = False
    choices: Tuple[str, ...] = ()


def plain(name: Any) -> str:
    """A heading as it is compared: small letters, one word, no star for a needed column."""
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").lower().replace("*", "")).strip("_")


def _cell(value: Any) -> str:
    """One cell as text. A date is written as the registers write it, and 12.0 is 12."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        midnight = value.time() == time(0, 0)
        return value.date().isoformat() if midnight else value.isoformat(timespec="minutes")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value).strip()
    return text[1:] if text[:1] == "'" and text[1:2] in _RUNS else text


def _of(name: str, grid: List[List[str]], known: Sequence[str]) -> Optional[Sheet]:
    """The table in one sheet, or None when the sheet holds none.

    The header is the line that shares most names with the ones wanted; without any, the first
    line with two cells filled in.
    """
    wanted = {plain(k) for k in known}
    top = grid[:_TITLE_LINES]
    score = [len(wanted & {plain(c) for c in row}) for row in top]
    if wanted and score and max(score) > 0:
        at = score.index(max(score))
    else:
        at = next((i for i, row in enumerate(top) if sum(1 for c in row if c) >= 2), -1)
    if at < 0:
        return None
    header = [plain(c) for c in grid[at]]
    out = Sheet(name, [h for h in header if h])
    for number, row in enumerate(grid[at + 1 :], start=at + 2):
        cells = {h: c for h, c in zip(header, row) if h}
        if any(cells.values()):
            out.rows.append(cells)
            out.lines.append(number)
    return out


def _mark(text: str, known: Sequence[str]) -> str:
    """What stands between the cells: the sign that cuts one line into the most names looked for.

    Counting signs alone took the semicolons people write inside their sentences for the commas
    between the cells.
    """
    from orchestrator.services.readings_file import _delimiter

    wanted, best = {plain(k) for k in known}, (0, "")
    for line in text.splitlines()[:_TITLE_LINES]:
        for mark in ("\t", ";", ",", "|"):
            named = len(wanted & {plain(c) for c in line.split(mark)}) if mark in line else 0
            best = max(best, (named, mark))
    return best[1] if best[0] > 1 else _delimiter(text)


def _grid_of_text(content: bytes, known: Sequence[str]) -> List[List[str]]:

    for code in (
        ("utf-16",) if content[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252")
    ):
        try:
            text = content.decode(code)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise NotATable("its letters could not be read; save it as CSV UTF-8")
    rows = csv.reader(io.StringIO(text, newline=""), delimiter=_mark(text[:200_000], known))
    return [[_cell(c) for c in row] for row in rows]


def read(filename: str, content: bytes, known: Sequence[str] = ()) -> List[Sheet]:
    """Every table in an uploaded file. ``known`` are the headings that are looked for."""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUFFIXES:
        raise NotATable(f"a {suffix or 'file without an ending'} is no table; send .xlsx or .csv")
    if suffix == ".xlsx":
        import openpyxl

        try:
            book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:
            raise NotATable(f"the Excel file could not be opened ({type(exc).__name__})") from exc
        grids = [
            (ws.title, [[_cell(c) for c in row] for row in ws.iter_rows(values_only=True)])
            for ws in book.worksheets
        ]
    else:
        grids = [(Path(filename).stem, _grid_of_text(content, known))]
    found = [s for s in (_of(name, grid, known) for name, grid in grids) if s is not None]
    if not found:
        raise NotATable("no table was found in it")
    return found


# ------------------------------------------------------------------ giving out
def _given_out(value: Any) -> str:
    text = "" if value is None else str(value)
    if text[:1] in _RUNS and not re.fullmatch(r"[-+]?[\d.,]+", text):
        return "'" + text
    return text


def as_csv(columns: Sequence[str], rows: Sequence[Dict[str, Any]]) -> bytes:
    """A table as CSV that a spreadsheet opens with the right letters."""
    out = io.StringIO(newline="")
    sheet = csv.writer(out)
    sheet.writerow(columns)
    sheet.writerows([_given_out(r.get(c)) for c in columns] for r in rows)
    return out.getvalue().encode("utf-8-sig")


def as_workbook(
    parts: Sequence[Tuple[str, Sequence[Column], Sequence[Dict[str, Any]]]], intro: str = ""
) -> bytes:
    """An Excel form: a sheet for each table, lists to choose from, and a page that explains it."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    book = openpyxl.Workbook()
    book.remove(book.active)
    bold, wrap = Font(bold=True), Alignment(wrap_text=True, vertical="top")
    shade = PatternFill("solid", fgColor="DDE8E4")
    for name, columns, rows in parts:
        ws = book.create_sheet(re.sub(r"[\\/*?:\[\]]+", " ", name)[:31])
        ws.append([c.name + (" *" if c.needed else "") for c in columns])
        for r in rows:
            ws.append([_given_out(r.get(c.name)) for c in columns])
        for i, column in enumerate(columns, start=1):
            letter = get_column_letter(i)
            ws[f"{letter}1"].font, ws[f"{letter}1"].fill = bold, shade
            longest = max(
                [len(column.name) + 2, *(len(str(r.get(column.name) or "")) for r in rows)]
            )
            ws.column_dimensions[letter].width = min(48, max(12, longest + 2))
            listed = ",".join(column.choices)
            if column.choices and len(listed) < 250 and "," not in "".join(column.choices):
                pick = DataValidation(type="list", formula1=f'"{listed}"', allow_blank=True)
                pick.showErrorMessage = False  # a word that means the same is taken as well
                ws.add_data_validation(pick)
                pick.add(f"{letter}2:{letter}1000")
        ws.freeze_panes = "A2"
    ws = book.create_sheet("How to fill it in")
    ws.append([intro or "A star marks a column that has to be filled in."])
    ws["A1"].font = bold
    ws.append([])
    ws.append(["Sheet", "Column", "Needed", "What goes in it"])
    for cell in ws[3]:
        cell.font, cell.fill = bold, shade
    for name, columns, _rows in parts:
        for c in columns:
            says = c.says + (f" One of: {', '.join(c.choices)}." if c.choices else "")
            ws.append([name, c.name, "yes" if c.needed else "", says.strip()])
    for letter, width in zip("ABCD", (18, 24, 9, 100)):
        ws.column_dimensions[letter].width = width
    for row in ws.iter_rows(min_row=4):
        for cell in row:
            cell.alignment = wrap
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
