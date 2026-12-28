# -*- coding: utf-8 -*-
"""The biggest room of a kind, from the areas measured on the floor plans. The building is made up.

"What is the name of the largest server room?" was told that no record holds the size of one: the
floor plans have it, and only a table the model did not think of read them.
"""

import asyncio
from datetime import datetime

import pytest

from orchestrator.services.agent import tables
from orchestrator.services.agent import toolbox as tb
from tests.test_agent_toolbox import Reader, runner

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
TTL = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
brick:Server_Room rdfs:subClassOf brick:Location . brick:Office rdfs:subClassOf brick:Location .
b:L7 a brick:Floor ; rdfs:label "Level 7" .
b:Room7.01 a brick:Server_Room ; rdfs:label "Room 7.01" ; brick:isPartOf b:L7 .
b:Room7.02 a brick:Server_Room ; rdfs:label "Room 7.02" ; brick:isPartOf b:L7 .
b:Room7.03 a brick:Server_Room ; rdfs:label "Room 7.03" ; brick:isPartOf b:L7 .
b:Room7.04 a brick:Office ; rdfs:label "Room 7.04" ; brick:isPartOf b:L7 .
"""
DRAWN = {f"{NS}Room7.01": 12.0, f"{NS}Room7.02": 48.5, f"{NS}Room7.04": 90.0}


@pytest.fixture
def find(monkeypatch):
    from rdflib import Graph

    tb.forget_graph()
    monkeypatch.setattr(tables, "_areas", lambda building_id: dict(DRAWN))
    graph = Graph()
    graph.parse(data=TTL, format="turtle")

    def run(question, text="server room"):
        box = tb.Toolbox(
            sparql=runner(graph), reader=Reader(), namespace=NS, building_id="bx",
            tz="Europe/London", now=lambda: datetime(2026, 8, 12, 9, 0), question=question,
        )  # fmt: skip
        return asyncio.run(box.call("find_places", {"text": text}))

    yield run
    tb.forget_graph()


def test_the_largest_of_a_kind_is_told_by_the_floor_plans(find):
    got = find("What is the name of the largest server room?")
    assert [(r["name"], r["area"]) for r in got["by_size_largest_first"]] == [
        ("Room 7.02", "48.5 m²"),
        ("Room 7.01", "12 m²"),
    ]
    assert got["areas_are"] == "measured on the floor plans"
    assert got["without_a_recorded_area"] == 1


def test_the_smallest_is_put_first_when_it_is_asked_for(find):
    got = find("Which is the smallest server room?")
    assert got["by_size_smallest_first"][0]["name"] == "Room 7.01"


def test_no_order_of_size_where_none_is_asked(find):
    got = find("Where are the server rooms?")
    assert not [k for k in got if k.startswith("by_size")]
    drawn = {p["name"]: p.get("area_m2_measured_on_the_floor_plan") for p in got["places"]}
    assert drawn == {"Room 7.01": 12.0, "Room 7.02": 48.5, "Room 7.03": None}


def test_a_kind_nobody_recorded_gives_the_rooms_by_size(find):
    got = find("What is our largest tenant suite?", text="tenant suite")
    assert got["rooms_by_size_largest_first"][0]["room"] == "Room 7.04"
