# -*- coding: utf-8 -*-
"""A plan's words are read as the rooms they name, and matched to the model's own names.

Found on 30 December 2026 while setting up a building through the console alone. A floor of six
rooms, each drawn with its number and what it is for ("1.02", "Meeting room"), was reported as
"11 rooms, 0 found in the model": the words under the numbers were counted as rooms, and "1.02"
was not recognised as the model's "Room 1.02".
"""

import pytest

from orchestrator.services import floor_plan_pipeline as fp
from shared.floor_plan_config import default_config
from shared.models import Space

pytestmark = pytest.mark.unit


def _block(text, x, y=0.5):
    return {
        "text": text,
        "centroid": {"x": x, "y": y},
        "bbox": {"x": x, "y": y, "w": 0.02, "h": 0.01},
    }


def _numbered(zone_id, x):
    return Space(
        id=f"b.{zone_id}",
        zone_id=zone_id,
        label=f"Zone {zone_id}",
        type="zone",
        centroid=fp.NormalisedPoint(x=x, y=0.5),
        source="text_extraction",
        confidence=0.95,
    )


def _named(label):
    return Space(
        id=f"b.fp.{label}",
        zone_id=f"fp.b.1.{label}",
        label=label,
        type="meeting_room",
        source="llm",
        confidence=0.75,
    )


def test_the_words_under_a_room_number_are_not_another_room():
    rooms = [_numbered("1.01", 0.1), _numbered("1.02", 0.5)]
    blocks = [_block("1.01 Open office", 0.1), _block("1.02", 0.5), _block("Boardroom", 0.5, 0.51)]
    left = fp._names_read_by_the_model(rooms, [_named("open office"), _named("Boardroom")], blocks)
    assert left == []
    assert rooms[1].label == "1.02 Boardroom"


def test_a_room_with_a_name_and_no_number_is_still_a_room():
    rooms = [_numbered("1.01", 0.1)]
    left = fp._names_read_by_the_model(rooms, [_named("Atrium")], [_block("Atrium", 0.8)])
    assert [s.label for s in left] == ["Atrium"]
    assert left[0].centroid.x == 0.8


def test_the_same_words_beside_a_number_and_on_their_own_are_one_room_more():
    rooms = [_numbered("1.01", 0.1)]
    blocks = [_block("Kitchen", 0.1, 0.51), _block("Kitchen", 0.8)]
    left = fp._names_read_by_the_model(rooms, [_named("Kitchen")], blocks)
    assert [(s.label, s.centroid.x) for s in left] == [("Kitchen", 0.8)]


def test_a_name_already_held_is_not_added_again():
    atrium = _named("Atrium")
    assert fp._names_read_by_the_model([atrium], [_named("atrium")], [_block("Atrium", 0.8)]) == []


def _rows(*pairs):
    return [{"zone": {"value": i}, "label": {"value": label}} for i, label in pairs]


def test_a_short_room_number_finds_the_room_the_model_names_in_full():
    places = fp._place_index(
        _rows(("http://x#room_1_01", "Room 1.01"), ("http://x#r7", "RM007_room"))
    )
    assert places.room("1.01") == "http://x#room_1_01"
    assert places.room("RM007") == "http://x#r7"
    assert places.room("1.09") is None


def test_a_name_two_rooms_have_finds_neither():
    places = fp._place_index(_rows(("http://x#a", "Kitchen"), ("http://x#b", "Kitchen")))
    assert places.room("Kitchen") is None


@pytest.mark.parametrize(
    "layer, role",
    [
        ("ROOM_BOUNDARY", "room_boundary"),
        ("Rooms", "room_boundary"),
        ("Room names", "room_label"),
        ("ROOM_NUMBERS", "room_label"),
        ("A-ROOM", "room_boundary"),
        ("WALLS", None),
    ],
)
def test_layers_with_plain_names_are_understood(layer, role):
    import re

    found = next(
        (r for p, r in default_config("b").merged_layer_map().items() if re.search(p, layer)), None
    )
    assert found == role
