# -*- coding: utf-8 -*-
"""A register goes out as a form and comes back as the document questions are answered from."""

from __future__ import annotations

import csv
import io

import pytest

from orchestrator.services import building_files as bf
from orchestrator.services import register_tables as rt
from orchestrator.services import sheets
from orchestrator.services.record_entity_links import PlaceIndex

pytestmark = pytest.mark.unit

NS = "http://example.com/mill#"
KINDS = sorted(p.stem for p in bf.mappings_dir().glob("*.yaml"))


@pytest.fixture
def mill(tmp_path, monkeypatch):
    """A new building: no register of any kind yet."""
    root = tmp_path / "input"
    (root / "documents").mkdir(parents=True)
    monkeypatch.setattr(bf.store, "writable_input_dir", lambda: root)
    for module in (bf, rt):
        monkeypatch.setattr(module.settings, "BUILDING_ID", "mill")
        monkeypatch.setattr(module.settings, "BUILDING_NAME", "Mill House")
        monkeypatch.setattr(module.settings, "BUILDING_NAMESPACE", "http://example.com/mill#")
    return root


def _filled(kind):
    """One row with something in every column, of the sort the column asks for."""
    row = {}
    for column in rt.register(kind).columns:
        if column.choices:
            row[column.name] = str(column.choices[0])
            continue
        spec = rt._mapping(kind).columns[column.name]
        said = {"date": "2026-05-04", "datetime": "2026-05-04T09:30", "integer": "3"}
        said.update({"decimal": "3.5", "boolean": "yes", "float": "3.5"})
        row[column.name] = said.get(str(getattr(spec, "datatype", "") or ""), "A 1")
    return row


def test_every_kind_of_record_can_be_filled_in():
    assert len(KINDS) > 20
    for kind in KINDS:
        held = rt.register(kind)
        assert held.title and held.columns, kind
        assert any(c.needed for c in held.columns), kind


@pytest.mark.parametrize("kind", KINDS)
def test_the_empty_form_has_its_columns(mill, kind):
    name, content = rt.form(kind, "csv")
    header = next(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
    assert name == f"mill_{kind}.csv"
    assert header == [c.name for c in rt.register(kind).columns]


def _asset_like():
    """A kind whose needed columns take any words, so that the test is not of one register."""
    for kind in KINDS:
        needed = [c for c in rt.register(kind).columns if c.needed]
        made = rt.take(kind, "f.csv", sheets.as_csv(list(_filled(kind)), [_filled(kind)]))
        if not made.wrong and len(needed) >= 2:
            return kind
    raise AssertionError("no register takes a filled-in row")


def test_a_filled_in_form_makes_the_register_and_a_row_can_be_added(mill):
    kind = _asset_like()
    row = _filled(kind)
    made = rt.take(kind, "f.csv", sheets.as_csv(list(row), [row]))
    assert (made.new, made.changed, made.gone) == (1, 0, 0) and made.wrong == []
    (mill / "documents" / made.name).write_text(made.text, encoding="utf-8")
    assert bf.check(f"documents/{made.name}", made.text.encode()).ok

    first = next(iter(row))
    more = rt.take(kind, "r.csv", sheets.as_csv(list(row), [{**row, first: "B 2"}]), add=True)
    assert (more.new, more.gone, len(more.rows)) == (1, 0, 2) and more.wrong == []

    whole = rt.take(kind, "r.csv", sheets.as_csv(list(row), [{**row, first: "B 2"}]))
    assert (whole.new, whole.gone) == (1, 1)


def test_a_form_without_a_needed_column_says_which(mill):
    kind = _asset_like()
    row = _filled(kind)
    needed = next(c.name for c in rt.register(kind).columns if c.needed)
    row.pop(needed)
    made = rt.take(kind, "f.csv", sheets.as_csv(list(row), [row]))
    assert any(needed in w for w in made.wrong)


def test_a_kind_there_is_none_of_is_said_in_words(mill):
    for bad in ("nothing_like_it", "../x", ""):
        with pytest.raises(ValueError, match="no kind of record"):
            rt.described(bad)


def test_what_is_typed_into_a_cell_cannot_run_in_a_spreadsheet():
    content = sheets.as_csv(["a"], [{"a": "=HYPERLINK(1)"}]).decode("utf-8-sig")
    assert "'=HYPERLINK" in content
    assert sheets.read("f.csv", content.encode(), ["a"])[0].rows == [{"a": "=HYPERLINK(1)"}]


def test_a_sheet_from_a_spreadsheet_program_is_read():
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    page = book.active
    for line in (["Our list", None], [None, None], ["room", "floor"], ["1.01", 1], [None, None]):
        page.append(line)
    out = io.BytesIO()
    book.save(out)
    got = sheets.read("x.xlsx", out.getvalue(), ["room", "floor"])[0]
    assert got.rows == [{"room": "1.01", "floor": "1"}] and got.lines == [4]


def test_every_column_says_what_to_write_in_it():
    """308 of the 499 columns had no words beside them, 'trade' and 'duty evidence' among them."""
    silent, names = [], set()
    for path in sorted(rt.files.mappings_dir().glob("*.yaml")):
        for column in rt.register(path.stem).columns:
            names |= {column.name, f"{path.stem}.{column.name}"}
            if not column.says and not column.choices:
                silent.append(f"{path.stem}.{column.name}")
    assert silent == []
    assert [k for k in rt._explained() if k not in names] == [], "words for a column nobody has"


@pytest.mark.parametrize(
    "written, order, read_as",
    [
        (["02/12/2026", "16/12/2026"], "", ["2026-12-02", "2026-12-16"]),
        (["12/02/2026", "12/16/2026"], "", ["2026-12-02", "2026-12-16"]),
        (["02.12.2026", "2026-12-16"], "day-first", ["2026-12-02", "2026-12-16"]),
        (["02/12/2026"], "month-first", ["2026-02-12"]),
        (["02/02/2026"], "", ["2026-02-02"]),
        (["02/12/2026"], "", None),
        (["16/12/2026", "12/16/2026"], "", None),
    ],
)
def test_a_date_is_read_as_spreadsheets_write_it_and_never_guessed(mill, written, order, read_as):
    row = {**_filled("work_order"), "completed_on": "", "hours": "2"}
    rows = [{**row, "ref": f"W{i}", "raised_on": w} for i, w in enumerate(written)]
    made = rt.take("work_order", "w.csv", sheets.as_csv(list(rows[0]), rows), dates=order)
    assert made.ask_dates is (read_as is None)
    if read_as is None:
        assert "read two ways" in made.wrong[0]
    else:
        assert made.wrong == [] and [r["raised_on"] for r in made.rows] == read_as


# ── a place the model does not have ──────────────────────────────────────────

_ROOMS = [
    {"place": "http://example.com/mill#R101", "kind": "space", "label": "Room 101"},
    {"place": "http://example.com/mill#L1", "kind": "floor", "label": "Level 1", "level": "1"},
]


def _booking(reference, room):
    when = {"start": "2026-05-04T09:30", "end": "2026-05-04T10:30", "expected_attendees": "4"}
    return {**_filled("booking"), **when, "reference": reference, "room": room}


def _bookings(*places):
    """Bookings, each of one place, in a form whose first record is on line 2."""
    rows = [_booking(f"B {n}", place) for n, place in enumerate(places, 1)]
    return sheets.as_csv(list(rows[0]), rows)


def _said(content, **kw):
    made = rt.take("booking", "b.csv", content, places=PlaceIndex.from_rows(NS, _ROOMS), **kw)
    assert not made.wrong
    return made, [n for n in made.notes if "of the model" in n]


def test_a_place_the_model_does_not_have_is_said_with_its_line(mill):
    _made, said = _said(_bookings("Room 101", "Room 110", "Level 1", "Room 110"))
    assert len(said) == 1
    assert '"Room 110" (line 3)' in said[0] and "Room 101" not in said[0]
    assert said[0].count("Room 110") == 1  # once, however many rows name it


def test_nothing_is_said_when_every_place_is_there_or_the_graph_cannot_say(mill):
    assert _said(_bookings("Room 101"))[1] == []
    made = rt.take("booking", "b.csv", _bookings("Room 110"), places=None)
    assert not [n for n in made.notes if "of the model" in n]


def test_a_row_added_later_is_not_blamed_for_the_rows_before_it(mill):
    made, _ = _said(_bookings("Room 110"))
    (mill / "documents" / made.name).write_text(made.text, encoding="utf-8")
    row = _booking("B 99", "Room 101")
    assert _said(sheets.as_csv(list(row), [row]), add=True)[1] == []


def test_a_long_list_of_unknown_places_is_cut_and_counted(mill):
    _made, said = _said(_bookings(*[f"Room {n}" for n in range(200, 212)]))
    assert "and 4 more" in said[0]


def test_the_name_of_equipment_is_not_called_an_unknown_room(mill):
    rows = [{**_filled("work_order"), "asset_name": "Boiler"}]
    made = rt.take(
        "work_order",
        "w.csv",
        sheets.as_csv(list(rows[0]), rows),
        places=PlaceIndex.from_rows(NS, _ROOMS),
    )
    assert not [n for n in made.notes if "of the model" in n]
