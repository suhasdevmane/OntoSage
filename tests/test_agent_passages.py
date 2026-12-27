# -*- coding: utf-8 -*-
"""The building's documents, cut at their headings and searched by paragraph (BUG-2161)."""

import asyncio

import pytest

from orchestrator.services.agent import by_meaning, passages

pytestmark = pytest.mark.unit

STATEMENT = """---
audience: everyone
---
# How the assistant is run

## What is kept

The assistant keeps three things.

- Conversation logs: kept for 6 months, then deleted.
- Usage counts: kept for 2 years.

## Who to ask

| Role | Contact |
|---|---|
| Data officer | data@example.org |

Synthetic demonstration record. Not a real policy.
"""

REGISTER = """---
record_type: permit
---
# Permits

Every permit is issued by the estates office before work starts.

| Permit | State |
|---|---|
| P-1 | open |
"""


def _by_heading(raw, name="assistant_statement"):
    return {p.heading or p.title: p for p in passages.of_text(raw, name)}


def test_a_document_is_cut_at_its_headings_and_each_item_is_searched_by_itself():
    found = _by_heading(STATEMENT)
    kept = found["What is kept"]
    assert kept.document == "assistant statement" and kept.title == "How the assistant is run"
    assert kept.blocks[1] == "Conversation logs: kept for 6 months, then deleted."
    assert "What is kept. Usage counts: kept for 2 years." in passages.texts_of(kept, 400)


def test_a_table_is_read_as_sentences_and_a_register_is_left_to_its_records():
    assert (
        "Role: Data officer; Contact: data@example.org" in _by_heading(STATEMENT)["Who to ask"].text
    )
    text = "\n".join(p.text for p in passages.of_text(REGISTER, "permits"))
    assert "issued by the estates office" in text
    assert "P-1" not in text


def test_how_a_record_was_made_is_not_told():
    assert "ynthetic" not in "".join(p.text for p in passages.of_text(STATEMENT, "s"))


def test_a_long_section_is_shown_in_parts_and_loses_nothing():
    items = [f"Rule {i}: " + "keep the way clear and tell the office. " * 4 for i in range(20)]
    found = passages.of_text("# Rules\n\n## Works\n\n" + "\n".join(f"- {i}" for i in items), "r")
    assert len(found) > 1
    assert all(p.heading == "Works" for p in found)
    assert sum(len(p.blocks) for p in found) == 20


def test_a_page_without_headings_is_cut_between_sentences():
    page = " ".join(f"Sentence number {i} says one thing about the plant." for i in range(60))
    [first, *rest] = passages.of_text(page, "manual")
    assert rest and first.blocks[0].endswith("plant.")
    assert all(len(b) <= 800 for p in [first, *rest] for b in p.blocks)


def test_a_document_that_cannot_be_read_costs_only_itself(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text(STATEMENT, encoding="utf-8")
    (tmp_path / "b.md").write_text(STATEMENT, encoding="utf-8")
    (tmp_path / "c.png").write_bytes(b"x")
    read = passages._read

    def reads(path):
        if path.stem == "b":
            raise OSError("broken")
        return read(path)

    monkeypatch.setattr(passages, "_read", reads)
    assert {p.document for p in passages.of_building("x", tmp_path)} == {"a"}
    assert passages.of_building("x", tmp_path / "none") == []


def _ranked(*pairs):
    return [
        (by_meaning.Entry(source, name, [name], {"n": name}, ""), score)
        for source, name, score in sorted(pairs, key=lambda p: -p[2])
    ]


def test_no_row_gives_way_to_a_paragraph():
    rows = [("topic", f"t{i}", 0.80 - i / 100) for i in range(8)]
    papers = [("document", f"d{i}", 0.79 - i / 100) for i in range(6)]
    before = [e.name for e, _ in by_meaning.chosen(_ranked(*rows))]
    after = [e.name for e, _ in by_meaning.chosen(_ranked(*rows, *papers))]
    assert [n for n in after if n.startswith("t")] == before
    assert [n for n in after if n.startswith("d")] == ["d0", "d1", "d2"]


def test_a_paragraph_far_from_the_question_is_not_shown():
    found = by_meaning.chosen(_ranked(("topic", "t", 0.9), ("document", "d", 0.3)))
    assert [e.name for e, _ in found] == ["t"]


class _Tools:
    building_id = "x"

    async def embed_many(self, texts):
        return [[1.0, 0.0] if "kept" in t or "record" in t else [0.0, 1.0] for t in texts]


def test_the_document_search_shows_the_section_that_holds_the_line(monkeypatch):
    entries = by_meaning.of_documents(passages.of_text(STATEMENT, "assistant_statement"))
    tools = _Tools()

    monkeypatch.setattr(by_meaning, "_file", lambda: None)
    monkeypatch.setattr(by_meaning, "_VECTORS", {})

    async def ask():
        shelf = await by_meaning.shelved(entries, tools.embed_many)
        monkeypatch.setattr(by_meaning, "ready", lambda *_: shelf)
        return await by_meaning.in_documents(tools, "do you keep a record of what I ask")

    found = asyncio.run(ask())
    assert found[0]["section"] == "What is kept"
    assert "6 months" in found[0]["says"]
