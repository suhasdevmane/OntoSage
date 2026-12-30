# -*- coding: utf-8 -*-
"""The console's Files page: what a building can have, checked before it replaces anything."""

from __future__ import annotations

import asyncio
import io
import re
import zipfile
from pathlib import Path

import pytest

from orchestrator.services import building_files as bf

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
NS = "http://example.com/mill#"
MODEL = (
    "@prefix bldg: <{ns}> .\n@prefix brick: <https://brickschema.org/schema/Brick#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    'bldg:Mill a brick:Building ; rdfs:label "Mill House" .\n'
    'bldg:Floor1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf bldg:Mill .\n'
)


@pytest.fixture
def mill(tmp_path, monkeypatch):
    """An empty folder of a building that is not one of ours."""
    root = tmp_path / "input"
    root.mkdir()
    monkeypatch.setattr(bf.store, "writable_input_dir", lambda: root)
    for key, value in {
        "BUILDING_ID": "mill",
        "BUILDING_NAME": "Mill House",
        "BUILDING_NAMESPACE": NS,
        "BUILDING_PREFIX": "bldg",
        "BUILDING_TIMEZONE": "Europe/London",
    }.items():
        monkeypatch.setattr(bf.settings, key, value)
    return root


class Told:
    """The service's side of a change, writing down what it was asked."""

    def __init__(self):
        self.said = []
        self.hooks = bf.Hooks(
            graph_changed=self._graph,
            search_index=lambda out: self.said.append("search"),
            index_documents=lambda: self.said.append("documents") or "job-1",
            apply_rules=lambda: self.said.append("rules"),
        )

    async def _graph(self, _text=""):
        self.said.append("graph")


def _run(coroutine):
    return asyncio.run(coroutine)


# ------------------------------------------------------------------ the catalogue
def test_every_kind_says_what_it_is_for_and_where_it_is_shown():
    groups, kinds = bf.catalogue()
    known = {g["id"] for g in groups}
    for kind in kinds:
        assert kind.gives and kind.title, kind.match
        assert kind.group in known, kind.match
        assert kind.applies in (bf.NOW, bf.INDEXED, bf.RESTART), kind.match
        assert not kind.check or kind.check in bf._CHECKS, kind.match
        assert not kind.start or (ROOT / "config/file_templates" / kind.start).is_file()


def test_every_file_a_loader_asks_for_by_name_is_in_the_catalogue():
    """A file that code reads and the console does not know could only be added on the machine."""
    asked = set()
    for folder in ("orchestrator", "shared"):
        for path in (ROOT / folder).rglob("*.py"):
            if "tests" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            asked |= set(
                re.findall(r"resolve_building_file\([^)]*?\"([\w.]+\.(?:yaml|ttl))\"", text)
            )
    assert len(asked) > 5, "the pattern no longer finds the loaders"
    missing = sorted(n for n in asked if bf.kind_of(n) is None)
    assert missing == []


@pytest.mark.parametrize(
    "name", [k.match for k in bf.catalogue()[1] if k.start and "*" not in k.match]
)
def test_what_the_page_offers_to_begin_with_passes_its_own_check(mill, monkeypatch, name):
    monkeypatch.setattr(bf, "_stores_known", lambda: ["readings"])
    text = bf.start_text(name)
    assert text and "{ID}" not in text and "{NAMESPACE}" not in text
    said = bf.check(name, text.encode("utf-8"))
    assert said.ok, said.wrong


# ------------------------------------------------------------------ names
@pytest.mark.parametrize(
    "bad",
    ["", "../.env", "/etc/passwd", "a/b/c.md", ".trash/x.bak", "documents/../.env", "sub/x.ttl"],
)
def test_a_name_never_leaves_the_folder(mill, bad):
    with pytest.raises(ValueError):
        bf.safe_name(bad)


def test_an_uploaded_file_goes_where_its_kind_belongs(mill):
    assert bf.place_for("House rules.pdf") == "documents/House rules.pdf"
    assert bf.place_for("my model.ttl") == "my_model.ttl"
    assert bf.place_for("rules.yaml") == "rules.yaml"
    assert bf.place_for("Level 3.dwg") == "mill floor 3.dwg"
    assert bf.place_for("scan.pdf", floor=2) == "mill floor 2.pdf"
    with pytest.raises(ValueError, match="which floor"):
        bf.place_for("whole site.dwg")
    with pytest.raises(ValueError, match="nothing in the building's folder"):
        bf.place_for("photo.png")


def test_a_plan_of_the_other_kind_joins_the_one_that_is_there(mill, monkeypatch):
    from orchestrator.services import floor_plan_registry

    class Registry:
        def owns(self, name):
            return name.lower() in ("mill", "the mill")

    monkeypatch.setattr(floor_plan_registry, "get_floor_plan_registry", lambda: Registry())
    (mill / "The Mill floor 1.pdf").write_bytes(b"%PDF")
    assert bf.place_for("ground floor 1.dwg") == "The Mill floor 1.dwg"


# ------------------------------------------------------------------ checks
def test_a_model_of_another_building_is_refused(mill):
    """Saved, it would stop the service, and this console with it, at the next start."""
    said = bf.check("site.ttl", MODEL.format(ns="http://example.com/other#").encode())
    assert not said.ok
    assert bf.check("site.ttl", MODEL.format(ns=NS).encode()).ok


def test_a_mistake_is_said_with_its_line(mill):
    said = bf.check("rules.yaml", b"rules:\n  - id: a\n   bad: [\n")
    assert not said.ok and "line" in said.wrong[0]
    assert not bf.check("site.ttl", b"this is not turtle").ok
    assert not bf.check("unheard.of", b"x").ok


def test_building_settings_keep_the_building_they_are_of(mill, monkeypatch):
    monkeypatch.setattr(bf, "_stores_known", lambda: ["readings"])
    good = f"building_id: mill\nontology_namespace: '{NS}'\ntimezone: Europe/London\n"
    assert bf.check("building.yaml", good.encode()).ok
    assert not bf.check("building.yaml", good.replace(": mill", ": other").encode()).ok
    assert not bf.check("building.yaml", good.replace("London", "Lundun").encode()).ok
    stores = good + "storage:\n  databases: [elsewhere]\n"
    assert "elsewhere" in bf.check("building.yaml", stores.encode()).wrong[0]


# ------------------------------------------------------------------ saving
def test_a_saved_file_keeps_the_one_before_and_can_be_put_back(mill):
    told = Told()
    name = "documents/policy.md"
    for text in (b"# One\n", b"# Two\n"):
        assert _run(bf.save(name, text, told.hooks))["ok"]
    assert told.said == ["documents", "documents"]
    held = bf.read(name)
    assert held["text"] == "# Two\n" and len(held["versions"]) == 1
    before = bf.version_bytes(name, held["versions"][0]["id"])
    assert before == b"# One\n"
    _run(bf.save(name, before, told.hooks))
    assert (mill / name).read_bytes() == b"# One\n"


def test_a_file_with_a_mistake_replaces_nothing(mill):
    told = Told()
    (mill / "rules.yaml").write_text("rules: []\n")
    done = _run(bf.save("rules.yaml", b"rules: [", told.hooks))
    assert not done["ok"] and done["wrong"]
    assert (mill / "rules.yaml").read_text() == "rules: []\n" and told.said == []


def test_new_alerts_are_at_work_as_soon_as_they_are_saved(mill):
    told = Told()
    assert _run(bf.save("rules.yaml", b"rules: []\n", told.hooks))["ok"]
    assert told.said == ["rules"]


def test_a_removed_file_is_kept_and_what_is_needed_stays(mill):
    told = Told()
    _run(bf.save("documents/a.md", b"# A\n", told.hooks))
    _run(bf.remove("documents/a.md", told.hooks))
    assert not (mill / "documents/a.md").exists()
    assert bf.versions("documents/a.md")
    # The page offers it back under the name it had, and no longer once it is there again.
    gone = bf.listing()["removed"]
    assert [g["name"] for g in gone] == ["documents/a.md"]
    before = bf.version_bytes("documents/a.md", gone[0]["id"])
    assert _run(bf.save("documents/a.md", before, told.hooks))["ok"]
    assert (mill / "documents/a.md").read_text() == "# A\n" and not bf.listing()["removed"]
    (mill / "building.yaml").write_text("building_id: mill\n")
    with pytest.raises(ValueError):
        _run(bf.remove("building.yaml", told.hooks))


def test_the_list_leaves_out_what_is_the_machines_own(mill):
    for name in ("mill_publish_map.json", ".hidden", "building.yaml", "photo.png"):
        (mill / name).write_text("x: 1\n")
    said = bf.listing()
    assert [f["name"] for f in said["files"]] == ["building.yaml"]
    assert [o["name"] for o in said["others"]] == ["photo.png"]
    assert "rules.yaml" in {c["name"] for c in said["can_add"]}


# ------------------------------------------------------------------ zips
def test_a_folder_sent_as_a_zip_comes_apart_into_its_files():
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w") as held:
        held.writestr("mill/building.yaml", "a: 1")
        held.writestr("mill/documents/policy.md", "# P")
        held.writestr("mill/.env", "SECRET=1")
        held.writestr("__MACOSX/x", "")
    got = dict(bf.unpack("mill.zip", made.getvalue()))
    assert got == {"building.yaml": b"a: 1", "documents/policy.md": b"# P"}


def test_a_zip_that_cannot_be_opened_is_refused_in_words():
    with pytest.raises(ValueError, match="could not be opened as a zip"):
        bf.unpack("mill.zip", b"not a zip at all")
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w", zipfile.ZIP_STORED) as held:
        held.writestr("policy.md", "# Our policy")
    torn = made.getvalue().replace(b"# Our policy", b"# Xur policy", 1)
    with pytest.raises(ValueError, match="policy.md in the zip is damaged"):
        bf.unpack("mill.zip", torn)


def test_the_guide_in_a_new_folder_is_never_taken_for_a_document_of_the_building():
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w") as held:
        for name in ("README.md", "env.building", "model_example.ttl.txt", "building.yaml"):
            held.writestr(name, "x: 1")
        held.writestr("documents/README.md", "# Ours")
    assert [n for n, _ in bf.unpack("mill.zip", made.getvalue())] == [
        "building.yaml",
        "documents/README.md",
    ]
    with pytest.raises(ValueError, match="another name"):
        bf.place_for("README.md")


def test_the_download_of_everything_has_no_hidden_file(mill):
    (mill / ".trash").mkdir()
    (mill / ".trash" / "old.bak").write_text("x")
    (mill / "building.yaml").write_text("a: 1")
    with zipfile.ZipFile(io.BytesIO(bf.pack())) as held:
        assert held.namelist() == ["building.yaml"]
