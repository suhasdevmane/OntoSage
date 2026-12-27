"""How accurate the sensors are, and when each was calibrated (``agent.instruments``).

"How accurate are the temperature sensors?" was answered with what they read, and "when were
they last calibrated?" with a work order for an air handler, while the graph held the dates.
"""

import asyncio
from datetime import datetime

import pytest

from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest
from tests.building_files import runner
from tests.test_agent_toolbox import Reader

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
NOW = datetime(2031, 9, 11, 9, 0)
HEAD = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix o: <http://ontosage.org/capabilities#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:Tower a brick:Building ; rdfs:label "The Tower" .
b:L7 a brick:Floor ; rdfs:label "Level 7" ; brick:isPartOf b:Tower .
b:Room7.31 a brick:Conference_Room ; rdfs:label "Room 7.31" ; brick:isPartOf b:L7 .
b:Room7.32 a brick:Office ; rdfs:label "Room 7.32" ; brick:isPartOf b:L7 .
"""


def _sensor(i: int, room: str, more: str = "") -> str:
    return (
        f'b:t{i} a brick:Sensor, brick:Air_Temperature_Sensor ; rdfs:label "{room} temperature" ; '
        f"brick:hasLocation b:Room{room} ; ref:hasExternalReference b:r{i} {more} . "
        f'b:r{i} ref:hasTimeseriesId "0000000{i}" ; ref:storedAt b:s .\n'
    )


CHECKED = '; o:calibratedOn "{on}" ; o:calibrationDueOn "{due}" ; o:calibrationMethod "a probe"'
DATED = (
    HEAD
    + _sensor(1, "7.31", CHECKED.format(on="2030-02-01", due="2031-02-01"))
    + _sensor(2, "7.32", CHECKED.format(on="2031-03-05", due="2032-03-05"))
)


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


def ask(ttl, question, **arguments):
    from rdflib import Graph

    async def classes():
        return []

    newest = {f"0000000{i}": Newest(21.0, NOW) for i in (1, 2)}
    box = tb.Toolbox(
        sparql=runner(Graph().parse(data=ttl, format="turtle")),
        reader=Reader(newest=newest),
        record_classes=classes,
        namespace=NS,
        building_id="bx",
        tz="Europe/London",
        now=lambda: NOW,
        question=question,
    )
    return asyncio.run(box.what_is_measured(**arguments))


def test_the_dates_and_the_overdue_ones_are_given():
    out = ask(DATED, "how accurate are the temperature sensors", about="temperature")
    line = out["quantities"][0]
    assert line["last_calibrated"] == "each on its own day, between 2030-02-01 and 2031-03-05"
    assert line["next_calibration_overdue"] == "1 of 2 sensors"
    assert "no accuracy figure" in out["note"]


def test_one_rooms_sensor_is_given_by_name():
    out = ask(DATED, "when was it last calibrated", about="temperature", place="Room 7.31")
    line = out["quantities"][0]
    assert (line["sensors"], line["last_calibrated"]) == (1, "2030-02-01")
    assert line["each"][0]["next_due"] == "2031-02-01, overdue"


def test_a_building_without_dates_says_so():
    out = ask(HEAD + _sensor(1, "7.31"), "are the sensors calibrated", about="temperature")
    assert out["quantities"][0]["calibration"].startswith("no calibration date")


def test_what_is_measured_says_nothing_of_it_unless_asked():
    out = ask(DATED, "what data do you have", about="temperature")
    assert "last_calibrated" not in out["quantities"][0] and "accuracy" not in out["note"]


@pytest.mark.parametrize(
    "question, full, arguments",
    [
        ("How accurate are the temperature sensors?", "", {"about": "temperature"}),
        (
            "when were they last calibrated",
            "When were the CO2 sensors last calibrated?",
            {"about": "CO2"},
        ),
        (
            "When was the noise sensor in Room 7.31 calibrated?",
            "",
            {"about": "noise", "place": "Room 7.31"},
        ),
        ("which sensors are overdue for calibration?", "", {}),
    ],
)
def test_the_lookup_is_known_from_the_question(question, full, arguments):
    assert fa.lookups_known(question, [], full) == [("what_is_measured", arguments)]


@pytest.mark.parametrize(
    "question",
    ["Can I trust the lift?", "How accurate is the forecast?", "How warm is it on floor 3?"],
)
def test_other_questions_do_not_ask_it(question):
    assert ("what_is_measured", {}) not in fa.lookups_known(question, [])
    assert not any(name == "what_is_measured" for name, _ in fa.lookups_known(question, []))
