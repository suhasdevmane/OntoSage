"""Every building's registers lift, and join to that building's own rooms and floors.

Adding a register to a building is one Markdown file and no code. That is only true if the file
reads in the building it was written for: its layout, its status words, and room names in the
form that building uses ("5.12", "RM007"). This runs the product's own reader over every
register of every building on this machine.
"""

import pytest
from rdflib import Graph, Namespace

from orchestrator.services.record_documents import is_record_document, lift_document
from orchestrator.services.record_entity_links import PlaceIndex
from tests.building_files import BUILDINGS, ROOT, folder_of, namespace_of, own_turtle

pytestmark = pytest.mark.unit

BRICK = Namespace("https://brickschema.org/schema/Brick#")
MAPPINGS = ROOT / "ontology" / "record_documents"
#: A room class the building's own files use, without loading the whole of Brick to know it.
_SPACES = ("Room", "Space", "Laboratory", "Office", "Common_Space")


def _registers(building):
    folder = folder_of(building)
    if folder is None:
        return []
    return [p for p in sorted((folder / "documents").glob("*.md")) if is_record_document(p)]


def _places(building):
    """The place index the server builds, from the building's own files."""
    from rdflib import RDF, RDFS

    folder = folder_of(building)
    graph = Graph()
    for path in own_turtle(folder, building):
        graph.parse(path.as_uri(), format="turtle")
    rows = []
    for kind, classes in (("space", _SPACES), ("floor", ("Floor",))):
        for cls in classes:
            for place in graph.subjects(RDF.type, BRICK[cls]):
                for label in list(graph.objects(place, RDFS.label)) or [""]:
                    rows.append({"place": str(place), "kind": kind, "label": str(label)})
    return PlaceIndex.from_rows(namespace_of(folder), rows)


@pytest.mark.parametrize("building", BUILDINGS)
def test_every_register_reads_without_an_error(building):
    registers = _registers(building)
    if folder_of(building) is None:
        pytest.skip(f"{building} is not on this machine")
    assert registers, f"{building} has no register, so nothing shows that adding one works"
    failed = {}
    for path in registers:
        result = lift_document(path, namespace_of(folder_of(building)), MAPPINGS)
        if not result.ok:
            failed[path.name] = result.errors[:2]
    assert failed == {}


@pytest.mark.parametrize("building", ["bldg2", "bldg3"])
def test_rooms_named_in_a_register_are_joined_to_the_buildings_rooms(building):
    """A cell that holds nothing but a room's name must reach that room."""
    if folder_of(building) is None:
        pytest.skip(f"{building} is not on this machine")
    places, namespace = _places(building), namespace_of(folder_of(building))
    assert places.usable
    links, missed = 0, []
    for path in _registers(building):
        result = lift_document(path, namespace, MAPPINGS, places=places)
        links += result.links
        missed += [
            (path.name, i.value, i.reason)
            for i in result.unresolved
            if i.link == "located_in" and i.value.upper().startswith("RM") and " " not in i.value
        ]
    assert missed == []
    if building == "bldg3":
        assert links >= 13
