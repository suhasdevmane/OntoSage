"""The rooms beside a room come from the floor plans and the graph, and not from their numbers.

Plan of 24 December 2026, v3, step S5, BUG-1926: "compare it with next door" was answered with
the room numbered one below, after 28 seconds of thought.
"""

import asyncio

import pytest
from rdflib import Graph

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import next_to, together
from orchestrator.services.agent import toolbox as tb
from tests.building_files import runner

pytestmark = pytest.mark.unit

NS = "http://example.org/n#"
TTL = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix rec: <https://w3id.org/rec#> . @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:B a brick:Building ; rdfs:label "Block N" .
b:L2 a brick:Floor ; rdfs:label "Floor 2" ; brick:isPartOf b:B .
b:R1 a brick:Office ; rdfs:label "Room 2.01" ; brick:isPartOf b:L2 .
b:R2 a brick:Office ; rdfs:label "Room 2.02" ; brick:isPartOf b:L2 ; rec:adjacentElement b:R7 .
b:R7 a brick:Office ; rdfs:label "Room 2.07" ; brick:isPartOf b:L2 .
b:R9 a brick:Office ; rdfs:label "Room 2.09" ; brick:isPartOf b:L2 .
"""


@pytest.fixture
def box(monkeypatch):
    # "2Z001" is a corridor the drawing has and the graph has not.
    drawn = [("2.01", ["2Z001"]), ("2.09", ["2.01"]), ("2Z001", [])]
    monkeypatch.setattr(next_to, "_drawn", lambda: drawn)
    graph = Graph().parse(data=TTL, format="turtle")
    tb.forget_graph()
    yield tb.Toolbox(sparql=runner(graph), reader=None, namespace=NS, building_id="bn")
    tb.forget_graph()


def beside(box, question, *said):
    return asyncio.run(box.rooms_beside(question, said))


def test_a_neighbour_is_read_from_the_plan_or_the_graph(box):
    assert "Beside Room 2.01, by the building's floor plan: Room 2.09." in beside(
        box, "Compare it with next door", "Room 2.01"
    )
    # Stated once, from the other room's side.
    assert ": Room 2.02." in beside(box, "What about the rooms either side of 2.07?")


def test_the_room_is_the_one_in_the_question_and_then_the_last_spoken_of(box):
    assert "Beside Room 2.07" in beside(box, "Is the room next to 2.07 free?", "Room 2.01")
    assert "Beside Room 2.01" in beside(box, "And next door?", "the building", "2.01 is at 21 °C")


def test_nothing_is_said_when_nothing_is_asked_or_no_room_is_known(box):
    assert beside(box, "Compare it with floor 2", "Room 2.01") == ""
    assert beside(box, "And next door?", "the building") == ""


def test_a_building_that_does_not_say_is_not_guessed_for(box, monkeypatch):
    monkeypatch.setattr(next_to, "_drawn", lambda: [])
    box._sparql = runner(
        Graph().parse(data=TTL.replace("rec:adjacentElement", "b:x"), format="turtle")
    )
    assert "Nothing in this building's data says" in beside(box, "And next door?", "Room 2.01")


def test_a_numbered_room_on_the_map_is_not_looked_for_again(box):
    """BUG-1929: every numbered name was read again each hour by the question that came next."""
    from orchestrator.services.referent_resolver import RESOLVED, ReferentResolver

    asked = []

    async def sparql(query):
        asked.append(query)
        return {"results": {"bindings": []}}

    def look(token):
        return asyncio.run(ReferentResolver(sparql).resolve(f"Is room {token} warm?", [], NS))

    look("9.91")
    before = len(asked)
    assert before  # no map is held yet, and the graph is asked as it always was
    book = asyncio.run(box._map())
    book.places[NS + "Room2.44"] = cat.Place(NS + "Room2.44", "room", "Room 2.44")
    assert look("2.44").status == RESOLVED and len(asked) == before
    assert look("9.91").status != RESOLVED and len(asked) > before


def test_a_relation_says_from_how_many_hours_it_was_worked_out():
    """ "A correlation of 1.0 over last week" came from 31 of its 168 hours."""

    class Tools:
        async def call(self, tool, given):
            held = {i: float(i) for i in range(self.hours)}
            return {"status": tb.OK, "place": "Room 2.01", "_every_slice": held,
                    "_slices_possible": 48}  # fmt: skip

    tools = Tools()
    for tools.hours, said in ((20, True), (47, False)):
        got = asyncio.run(together.look(tools, "Room 2.01", "co2", "people", "a", "b"))
        assert got["correlation_r"] == 1.0
        assert (f"worked out from {tools.hours} of the 48 hours" in got["in_words"]) is said


def test_a_place_the_catalogue_does_not_hold_is_no_neighbour(box):
    book = asyncio.run(box._map())
    held = asyncio.run(next_to._load(box._sparql, book))
    assert all(iri in book.places for iri in held.beside)
    assert cat.local_name(next(iter(held.beside[NS + "R1"]))) == "R9"
