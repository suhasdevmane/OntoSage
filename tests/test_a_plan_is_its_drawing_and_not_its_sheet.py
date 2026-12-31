"""A floor plan's picture holds the drawing, at a size that a browser loads."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

fitz = pytest.importorskip("fitz")

from orchestrator.services import floor_plan_pipeline as fp  # noqa: E402

pytestmark = pytest.mark.unit


def _plan(path: Path, sheet: tuple, drawn: tuple = ()) -> Path:
    doc = fitz.open()
    page = doc.new_page(width=sheet[0], height=sheet[1])
    if drawn:
        page.draw_rect(fitz.Rect(*drawn), color=(0, 0, 0), width=4)
    doc.save(str(path))
    doc.close()
    return path


def test_a_small_drawing_on_a_large_sheet_is_cut_out(tmp_path: Path) -> None:
    """One floor was 15,749 by 12,966 points, white for two thirds of it."""
    pdf = _plan(tmp_path / "p.pdf", (5600, 4600), (100, 2100, 2600, 3700))
    info, warnings = fp._render_pdf(pdf, tmp_path, "bx", 3, 200)
    assert warnings == []
    assert max(info["width_px"], info["height_px"]) <= fp._LONGEST_SIDE + 1
    assert info["width_px"] / info["height_px"] == pytest.approx(2500 / 1600, rel=0.06)
    assert info["bounding_box"] == {"width_pt": 5600.0, "height_pt": 4600.0}
    small = fitz.Pixmap(str(tmp_path / "bx" / "floor_3_thumb.png"))
    assert small.width == pytest.approx(fp._THUMB_WIDTH, abs=2)


def test_a_drawing_that_fills_its_sheet_is_kept_whole_and_sharp(tmp_path: Path) -> None:
    pdf = _plan(tmp_path / "p.pdf", (842, 595), (5, 5, 837, 590))
    info, _ = fp._render_pdf(pdf, tmp_path, "bx", 0, 200)
    assert info["width_px"] == pytest.approx(842 * 200 / 72, rel=0.02)


def test_a_speck_on_the_sheet_is_not_the_drawing(tmp_path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=5600, height=4600)
    page.draw_rect(fitz.Rect(100, 3000, 2600, 4000), color=(0, 0, 0), width=4)
    page.draw_rect(fitz.Rect(5000, 200, 5008, 208), color=(0, 0, 0), width=4)
    doc.save(str(tmp_path / "p.pdf"))
    info, _ = fp._render_pdf(tmp_path / "p.pdf", tmp_path, "bx", 2, 200)
    assert info["width_px"] / info["height_px"] == pytest.approx(2500 / 1000, rel=0.08)


def test_an_empty_sheet_is_still_a_picture(tmp_path: Path) -> None:
    pdf = _plan(tmp_path / "p.pdf", (842, 595))
    info, warnings = fp._render_pdf(pdf, tmp_path, "bx", 0, 100)
    assert warnings == [] and info["width_px"] == pytest.approx(842 * 100 / 72, abs=2)


@pytest.mark.parametrize("made_of, kept", [(["pdf", "dwg"], True), (["pdf"], False), (None, False)])
def test_a_plan_with_areas_stays_in_use_while_the_pdf_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, made_of: object, kept: bool
) -> None:
    """After an update no room of the building had an area for three minutes."""
    pdfs, plans = tmp_path / "input", tmp_path / "plans"
    pdfs.mkdir()
    pdf = _plan(pdfs / "Mill floor 1.pdf", (842, 595), (5, 5, 837, 590))
    reader = fp.FloorPlanPipeline(
        pdf_dir=pdfs,
        manifest_dir=plans,
        graphdb_url="http://none:1",
        qdrant_url="http://none:1",
        openai_api_key="",
        llm_extract_enabled=False,
    )

    async def nothing(*_: object, **__: object) -> list:
        return []

    for step in ("_link_ontology", "_embed_and_index", "_get_redis"):
        monkeypatch.setattr(reader, step, nothing)
    in_use = reader._manifest_path("mill", 1)
    if made_of is not None:
        in_use.write_text(json.dumps({"data_sources": made_of, "mark": "before"}), "utf-8")

    read = asyncio.run(reader.ingest_file(pdf))
    assert read is not None and reader._reading_path("mill", 1).exists()
    assert (json.loads(in_use.read_text("utf-8")).get("mark") == "before") is kept
