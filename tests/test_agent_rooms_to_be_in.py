# -*- coding: utf-8 -*-
"""The least crowded rooms are rooms somebody can be in. The building is made up.

"Can I see which areas are the least crowded at this time?" was answered with a plant room, a
service room and a store, each with nobody in it.
"""

import asyncio
from datetime import datetime

import pytest

from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest
from tests.test_agent_toolbox import Reader, runner

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
NOW = datetime(2026, 8, 12, 9, 0)
PEOPLE = {
    "7.01": ("Mechanical_Room", 0),
    "7.02": ("Storage_Room", 0),
    "7.03": ("Conference_Room", 1),
    "7.04": ("Office", 5),
}


def _graph():
    from rdflib import Graph

    out = [
        f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:L7 a brick:Floor ; rdfs:label "Level 7" ."""
    ]
    for name, (kind, _n) in PEOPLE.items():
        out.append(
            f"brick:{kind} rdfs:subClassOf brick:Location . b:Room{name} a brick:{kind} ; "
            f'rdfs:label "Room {name}" ; brick:isPartOf b:L7 . '
            f'b:o{name} a brick:Occupancy_Count_Sensor ; rdfs:label "Room {name} occupancy" ; '
            f"brick:hasLocation b:Room{name} ; brick:hasUnit unit:PERSON ; "
            f"ref:hasExternalReference b:r{name} . "
            f'b:r{name} ref:hasTimeseriesId "u-{name}" ; ref:storedAt b:main_store .'
        )
    g = Graph()
    g.parse(data="\n".join(out), format="turtle")
    return g


@pytest.fixture
def rank():
    tb.forget_graph()
    graph = _graph()

    def run(**asked):
        box = tb.Toolbox(
            sparql=runner(graph),
            reader=Reader(
                newest={f"u-{k}": Newest(float(n), NOW) for k, (_c, n) in PEOPLE.items()}
            ),
            namespace=NS,
            building_id="bx",
            tz="Europe/London",
            now=lambda: NOW,
        )
        return asyncio.run(box.call("rank_places", {"quantity": "occupancy", **asked}))

    yield run
    tb.forget_graph()


def _rooms(result):
    return [r["room"] for r in result.get("rooms", [])]


def test_the_least_crowded_are_rooms_somebody_can_be_in(rank):
    got = rank(order="lowest first")
    assert _rooms(got) == ["Room 7.03", "Room 7.04"], got
    assert got["left_out"].startswith("2 rooms nobody works or sits in")


def test_the_most_crowded_leave_nothing_out(rank):
    got = rank(order="highest first")
    assert _rooms(got)[:2] == ["Room 7.04", "Room 7.03"] and got["rooms_compared"] == 4
    assert "left_out" not in got
