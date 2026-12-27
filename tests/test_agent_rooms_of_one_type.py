"""Rooms of one type that go by different names (CAVEAT-2168).

"How many meeting rooms are there?" was 10 by one lookup and 18 by another: ten are called
"Meeting Room" and eight, of the same Brick class, "Seminar Room". Neither lookup said so.
"""

import asyncio

import pytest
import rdflib

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import suitable
from orchestrator.services.agent import toolbox as tb
from tests.building_files import runner

pytestmark = pytest.mark.unit

NS = "http://example.org/college#"
ROOMS = [("1.0%d" % n, "Meeting Room", "Conference_Room") for n in range(1, 4)]
ROOMS += [("2.0%d" % n, "Seminar Room", "Conference_Room") for n in range(1, 3)]
ROOMS += [("2.09", "Office", "Office")]


@pytest.fixture()
def box():
    async def none():
        return []

    cat.invalidate()
    reg.invalidate()
    text = [
        f"@prefix b: <{NS}> .",
        "@prefix brick: <https://brickschema.org/schema/Brick#> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        'b:B a brick:Building ; rdfs:label "College" .',
        'b:F1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf b:B .',
        'b:F2 a brick:Floor ; rdfs:label "Floor 2" ; brick:isPartOf b:B .',
    ]
    for number, name, kind in ROOMS:
        text.append(
            f'b:Room_{number.replace(".", "_")} a brick:{kind}, brick:Room ; '
            f'rdfs:label "Room {number} — {name}" ; brick:isPartOf b:F{number[0]} .'
        )
    graph = rdflib.Graph()
    graph.parse(data="\n".join(text), format="turtle")
    yield tb.Toolbox(
        sparql=runner(graph),
        reader=None,
        record_classes=none,
        namespace=NS,
        building_id="college",
        tz="UTC",
    )
    cat.invalidate()
    reg.invalidate()


def _rooms(box):
    return asyncio.run(box._map()).rooms_on(None)


def test_rooms_asked_for_by_their_own_name_are_the_ones_called_so(box):
    got = suitable.of_kind(_rooms(box), "seminar rooms")
    assert sorted(r.said for r in got) == ["Room 2.01", "Room 2.02"]


def test_meeting_rooms_stand_for_every_room_of_the_kind(box):
    got = suitable.of_kind(_rooms(box), "meeting rooms")
    assert len(got) == 5
    assert suitable.called(got) == {"Meeting Room": 3, "Seminar Room": 2}


def test_a_word_of_the_type_itself_leaves_nobody_out(box):
    assert len(suitable.of_kind(_rooms(box), "conference rooms")) == 5


def test_rooms_that_each_have_a_name_of_their_own_are_not_listed_as_kinds(box):
    rooms = _rooms(box)[:3]
    named = [
        cat.Place(iri=f"{NS}x{i}", kind="room", label=n)
        for i, n in enumerate(("Ada", "Grace", "Alan", "Edsger", "Barbara", "Tony", "Donald"))
    ]
    assert suitable.called(named) == {}
    assert suitable.called(rooms) != {}


def test_a_count_says_what_the_others_of_the_type_are_called(box):
    got = asyncio.run(box.find_places("meeting rooms"))
    assert got["matched"] == 3
    assert got["others_of_the_same_type"] == {"count": 2, "called": {"Seminar Room": 2}}
    assert "say both" in got["note"]


def test_the_only_name_for_a_kind_adds_nothing(box):
    got = asyncio.run(box.find_places("offices"))
    assert got["matched"] == 1 and "others_of_the_same_type" not in got
