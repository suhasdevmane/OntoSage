# -*- coding: utf-8 -*-
"""Three lists make a building's model, and the model gives the lists back."""

from __future__ import annotations

import pytest

from orchestrator.services import model_tables as mt
from orchestrator.services import sheets

pytestmark = pytest.mark.unit

NS = "http://example.com/mill#"


def _lists(**given):
    out = {}
    for part, rows in given.items():
        out[part] = mt.read(f"{part}.csv", sheets.as_csv(list(rows[0]), rows))[part]
    return out


def _made(lists, **more):
    given = {"words": mt.Vocabulary.load(), "namespace": NS, "building": "Mill House"}
    return mt.make(lists, **{**given, "stores": ["readings"], **more})


ROOMS = [
    {"room": "1.01", "floor": "1", "type": "meeting room", "area_m2": "32.5", "seats": "12"},
    {"room": "Main hall", "floor": "Ground floor", "type": "lobby", "area_m2": "1,140"},
]
SENSORS = [
    {"sensor": "Room 1.01 CO2", "measures": "CO2", "where": "1.01", "reading_id": "101-co2"},
    {"sensor": "AHU air", "measures": "temperature", "where": "AHU 1", "reading_id": "ahu-t"},
]
MACHINES = [
    {"equipment": "AHU 1", "type": "air handling unit", "where": "Main hall", "serves": "1.01"}
]


def _graph(ttl):
    from rdflib import Graph

    return Graph().parse(data=ttl, format="turtle")


def test_the_words_of_the_lists_are_classes_and_no_word_is_two():
    words = mt.Vocabulary.load()
    for part in (mt.ROOMS, mt.EQUIPMENT, mt.SENSORS):
        assert len(words.words[part]) > 15
        assert all(words.class_of(part, w) for w in words.words[part])


def test_the_lists_make_a_model_that_gives_them_back():
    from rdflib.compare import isomorphic

    made = _made(_lists(rooms=ROOMS, equipment=MACHINES, sensors=SENSORS))
    assert made.wrong == []
    assert made.counts == {"floors": 2, "rooms": 2, "equipment": 1, "sensors": 2}
    back = mt.lists_in(made.ttl, mt.Vocabulary.load())
    again = _made(mt.as_sheets(back))
    assert again.wrong == []
    assert isomorphic(_graph(made.ttl), _graph(again.ttl))


def test_what_a_machine_serves_can_be_written_with_commas():
    """'First floor, Second floor' was looked for as one name."""
    rooms = [{"room": n, "floor": f} for n, f in (("Hall, east", "First"), ("2.01", "Second"))]
    unit = {"equipment": "AHU 9", "type": "air handling unit"}
    for said, count in (("First, Second", 2), ("Hall, east; 2.01 and Second", 3), ("2.01", 1)):
        made = _made(_lists(rooms=rooms, equipment=[{**unit, "serves": said}]))
        assert made.wrong == [], said
        assert made.ttl.count("brick:feeds") == count, said


def test_every_sensor_says_where_its_readings_are():
    from rdflib import URIRef

    graph = _graph(_made(_lists(rooms=ROOMS, equipment=MACHINES, sensors=SENSORS)).ttl)
    ids = {str(o) for o in graph.objects(None, URIRef(f"{mt.REF}hasTimeseriesId"))}
    assert ids == {"101-co2", "ahu-t"}
    kept = {str(o) for o in graph.objects(None, URIRef(f"{mt.REF}storedAt"))}
    assert kept == {f"{NS}readings"}


@pytest.mark.parametrize(
    "change, said",
    [
        ({"measures": "temprature"}, "did you mean 'temperature'"),
        ({"where": "9.99"}, "'9.99' is in no list and not in the model"),
        ({"reading_id": ""}, "reading_id is empty"),
        ({"store": "elsewhere"}, "the store 'elsewhere' is not set up"),
        ({"unit": "furlongs"}, "'furlongs' is no unit"),
    ],
)
def test_a_line_with_a_mistake_is_named_with_what_is_wrong(change, said):
    made = _made(_lists(rooms=ROOMS, sensors=[{**SENSORS[0], "unit": "", "store": "", **change}]))
    assert len(made.wrong) == 1
    assert made.wrong[0].startswith("sensors, line 2:") and said in made.wrong[0]


def test_two_sensors_cannot_share_the_same_readings():
    twice = [SENSORS[0], {**SENSORS[0], "sensor": "Another"}]
    assert "101-co2" in _made(_lists(rooms=ROOMS, sensors=twice)).wrong[0]
    there = _made(_lists(rooms=ROOMS, sensors=SENSORS[:1]), ids={"101-co2": "Old sensor"})
    assert "Old sensor" in there.wrong[0]


def test_a_sensor_can_be_put_in_a_room_another_file_describes():
    known = [mt.Known("Room 4.07", f"{NS}Room4.07"), mt.Known("Mill House", f"{NS}M", "building")]
    made = _made(_lists(sensors=[{**SENSORS[0], "where": "4.07"}]), known=known)
    assert made.wrong == [] and "Room4.07" in made.ttl
    assert " a brick:Building" not in made.ttl, "the building is described already"


def test_with_many_databases_the_message_stays_short():
    made = _made(_lists(rooms=ROOMS, sensors=SENSORS[:1]), stores=[f"s{n}" for n in range(20)])
    assert "and 15 more" in made.wrong[0]


def test_a_file_that_is_none_of_the_lists_is_refused():
    with pytest.raises(sheets.NotATable):
        mt.read("x.csv", b"colour,size\nred,3\n")


def test_the_form_opens_and_passes_as_it_is():
    pytest.importorskip("openpyxl")
    words = mt.Vocabulary.load()
    made = _made(mt.read("form.xlsx", mt.form({}, words)))
    assert made.wrong == [] and made.counts["sensors"] == 2
