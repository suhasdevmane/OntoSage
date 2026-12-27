"""A floor drawing that has not changed is not read again on every start (BUG-1885).

A floor drawn both as .dwg and as .dxf kept one manifest for the two, so each found the other's
fingerprint in it and both were converted and parsed at every boot.
"""

import asyncio
from pathlib import Path

import pytest

from orchestrator.services import dwg_pipeline as dp
from shared.models import Space

pytestmark = pytest.mark.unit


@pytest.fixture
def pipe(tmp_path, monkeypatch):
    plans = tmp_path / "input"
    plans.mkdir()
    for name in ("Mill floor 1.dwg", "Mill floor 1.dxf"):
        (plans / name).write_text(name)
    made = dp.DWGPipeline(input_dir=plans, manifest_dir=tmp_path / "made")
    made.read = []

    def parse(path, building_id, floor, cfg, sha):
        made.read.append(path.name)
        spaces = [
            Space(id=f"{building_id}.{n}", zone_id=n, label=n, type="office", floor=floor)
            for n in made.rooms(path)
        ]
        return spaces, [], {}, "mm", {}, []

    made.rooms = lambda path: ["1.01", "1.02"] if path.suffix == ".dxf" else ["1.01"]
    monkeypatch.setattr(made, "_parse_dxf", parse)
    monkeypatch.setattr(made, "_convert_to_dxf", lambda path: (path, []))
    return made


def names(manifests):
    return [(m.source_dwg, [s.zone_id for s in m.spaces]) for m in manifests]


def test_both_drawings_of_a_floor_are_read_once(pipe):
    first = asyncio.run(pipe.ingest_all())
    assert pipe.read == ["Mill floor 1.dwg", "Mill floor 1.dxf"]
    again = asyncio.run(pipe.ingest_all())
    assert len(pipe.read) == 2 and names(again) == names(first)
    assert names([pipe.load_manifest("mill", 1)]) == [("Mill floor 1.dxf", ["1.01", "1.02"])]


def test_a_drawing_that_changed_is_read_again(pipe):
    asyncio.run(pipe.ingest_all())
    (pipe._input_dir / "Mill floor 1.dxf").write_text("a wall was moved")
    asyncio.run(pipe.ingest_all())
    assert pipe.read[2:] == ["Mill floor 1.dxf"]


def test_a_change_to_the_reading_reaches_drawings_already_read(pipe, monkeypatch):
    asyncio.run(pipe.ingest_all())
    monkeypatch.setattr(dp, "_made_by", lambda cfg: "2.0.0+another")
    asyncio.run(pipe.ingest_all())
    assert len(pipe.read) == 4


def test_a_drawing_that_gave_no_room_is_tried_again(pipe):
    pipe.rooms = lambda path: []
    asyncio.run(pipe.ingest_all())
    asyncio.run(pipe.ingest_all())
    assert len(pipe.read) == 4


def test_the_dwg_stands_when_the_dxf_is_taken_away(pipe):
    asyncio.run(pipe.ingest_all())
    Path(pipe._input_dir / "Mill floor 1.dxf").unlink()
    assert pipe.load_manifest("mill", 1).source_dwg == "Mill floor 1.dwg"
