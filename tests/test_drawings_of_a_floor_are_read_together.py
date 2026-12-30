# -*- coding: utf-8 -*-
"""A floor's PDF and its CAD drawing make one plan, whichever of them arrives and however."""

from __future__ import annotations

import asyncio

import pytest

from orchestrator.services.floor_plan_registry import FloorPlanRegistry

pytestmark = pytest.mark.unit


class Plan:
    """Enough of a manifest to see which drawings it was made of."""

    def __init__(self, floor, *of):
        self.floor, self.of = floor, list(of)


class Reader:
    def __init__(self, suffixes):
        self.suffixes, self.read = suffixes, []

    async def ingest_file(self, path):
        assert path.suffix in self.suffixes
        self.read.append(path.name)
        return Plan(int(path.stem.rsplit(" ", 1)[1]), path.suffix)


@pytest.fixture
def registry(tmp_path):
    made = FloorPlanRegistry.__new__(FloorPlanRegistry)
    made._pdf_pipeline, made._dwg_pipeline = Reader([".pdf"]), Reader([".dwg", ".dxf"])
    made._manifest_dir, made._reading = tmp_path / "plans", asyncio.Lock()
    made.linked, made.written, made.forgotten = [], [], []

    async def link(plan):
        made.linked.append(plan.of)

    async def write(plan):
        made.written.append(plan.of)

    async def forget(building, floor):
        made.forgotten.append((building, floor))

    made.link_unlinked_spaces, made._write_manifest, made._forget_spaces = link, write, forget
    made._merge = lambda dwg, pdf: (
        Plan(0, *(dwg.of if dwg else []), *(pdf.of if pdf else [])) if dwg or pdf else None
    )
    return made


def _folder(tmp_path, *names):
    folder = tmp_path / "input"
    folder.mkdir()
    for name in names:
        (folder / name).write_bytes(b"x")
    return folder


def test_one_new_drawing_is_read_with_the_floors_other_one(registry, tmp_path):
    folder = _folder(tmp_path, "Mill floor 1.pdf", "mill Floor 1.dwg", "Mill floor 2.pdf")
    plan = asyncio.run(registry.read_floor(folder / "mill Floor 1.dwg"))
    assert plan.of == [".dwg", ".pdf"]
    assert registry._pdf_pipeline.read == ["Mill floor 1.pdf"], "floor 2 is left alone"
    assert registry.linked == registry.written == [[".dwg", ".pdf"]]


def test_a_file_that_is_no_plan_of_a_floor_is_not_read(registry, tmp_path):
    folder = _folder(tmp_path, "site map.pdf")
    assert asyncio.run(registry.read_floor(folder / "site map.pdf")) is None
    assert registry.written == []


def test_when_a_drawing_goes_the_plan_is_made_of_what_is_left(registry, tmp_path):
    folder = _folder(tmp_path, "Mill floor 1.pdf")
    held = registry._manifest_dir / "mill"
    held.mkdir(parents=True)
    for name in ("floor_1.manifest.json", "floor_1.dwg_manifest.json", "floor_1.png"):
        (held / name).write_text("{}")
    plan = asyncio.run(registry.drop_drawing(folder / "Mill floor 1.dwg"))
    assert plan.of == [".pdf"]
    assert registry.forgotten == [("mill", 1)]
    assert sorted(p.name for p in held.iterdir()) == ["floor_1.png"], "the picture is the PDF's"


def test_the_last_drawing_of_a_floor_takes_its_plan_with_it(registry, tmp_path):
    folder = _folder(tmp_path)
    held = registry._manifest_dir / "mill"
    held.mkdir(parents=True)
    for name in ("floor_1.manifest.json", "floor_1.pdf_manifest.json", "floor_1.png"):
        (held / name).write_text("{}")
    assert asyncio.run(registry.drop_drawing(folder / "Mill floor 1.pdf")) is None
    assert list(held.iterdir()) == []


def test_read_afresh_forgets_what_the_drawings_of_that_floor_were_read_as(registry, tmp_path):
    folder = _folder(tmp_path, "Mill floor 1.pdf", "Mill floor 1.dxf", "Mill floor 2.pdf")
    held = registry._manifest_dir / "mill"
    held.mkdir(parents=True)
    for name in ("floor_1.pdf_manifest.json", "floor_1.dxf_manifest.json"):
        (held / name).write_text("{}")
    (held / "floor_2.pdf_manifest.json").write_text("{}")
    asyncio.run(registry.read_floor(folder / "Mill floor 1.pdf"))
    assert len(list(held.iterdir())) == 3, "an ordinary reading keeps them"
    asyncio.run(registry.read_floor(folder / "Mill floor 1.pdf", afresh=True))
    assert [p.name for p in held.iterdir()] == ["floor_2.pdf_manifest.json"]


def _room(name, iri=None):
    from shared.models import Space

    return Space(id=f"mill.{name}", zone_id=name, label=name, type="office", ontology_iri=iri)


@pytest.mark.parametrize(
    "in_model, expected, written",
    [
        (["http://x#a", "http://x#b"], ["http://x#a", "http://x#b"], 1),  # b came with the model
        (["http://x#b"], [None, "http://x#b"], 1),  # a is no longer in the model
        (["http://x#a"], ["http://x#a", None], 0),  # nothing new
        ([], ["http://x#a", None], 0),  # the graph is empty or silent: nothing is undone
    ],
)
def test_rooms_are_matched_again_when_the_model_changes(registry, in_model, expected, written):
    plan = Plan(1)
    plan.spaces = [_room("a", "http://x#a"), _room("b")]

    async def rooms():
        return [{"zone": {"value": iri}} for iri in in_model]

    async def link(plan):
        for s in plan.spaces:
            iri = f"http://x#{s.zone_id}"
            s.ontology_iri = s.ontology_iri or (iri if iri in in_model else None)

    registry._pdf_pipeline.rooms_of_the_model = rooms
    registry.link_unlinked_spaces = link
    registry.list_manifests = lambda: [("mill", 1)]
    registry.load_manifest = lambda building, floor: plan
    assert asyncio.run(registry.match_rooms()) == written == len(registry.written)
    assert [s.ontology_iri for s in plan.spaces] == expected
