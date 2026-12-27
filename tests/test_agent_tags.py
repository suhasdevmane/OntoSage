# -*- coding: utf-8 -*-
"""A tag on a drawing or in another system names the unit it stands on (BUG-2163)."""

import asyncio

import pytest

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import toolbox as tb

pytestmark = pytest.mark.unit


def _record(i, label, **fields):
    return reg.Record(f"b#{i}", "AssetProfile", label, fields)


def _book(*records):
    book = reg.Registers()
    book.rows["AssetProfile"] = list(records)
    return book


FANS = _record(1, "Supply Fan - Floor 7", tagOnDrawings="SF-07", tagInBMS="SF_L7_01")
PUMP = _record(2, "Heating Pump", assetTag="P 1", stagedAt="SF-07")


def test_a_name_is_found_as_the_tag_it_is_whatever_its_marks():
    book = _book(FANS, PUMP)
    assert book.tagged("SF-07") == {"Supply Fan - Floor 7": "tag on drawings"}
    assert book.tagged("sf l7 01") == {"Supply Fan - Floor 7": "tag in BMS"}
    assert book.tagged("P1") == {"Heating Pump": "asset tag"}
    # A field that only begins like the word, a number alone and a word alone are no tags.
    assert book.tagged("07") == {} and book.tagged("fan") == {} and book.tagged("SF-08") == {}


class _Tools(tb.Toolbox):
    def __init__(self, *records):
        self._held = _book(*records)
        self._places = cat.Catalogue()
        for iri, kind, label in (
            ("b#SF7", "equipment", "Supply Fan \u2014 Floor 7"),
            ("b#R1", "room", "Room 7.31"),
        ):
            place = cat.Place(iri, kind, label)
            place.names = {cat.tokens(label)}
            self._places.places[iri] = place
        self._record_classes = lambda: []

    async def _book(self):
        return self._held, []

    async def _map(self):
        return self._places


def test_a_tag_leads_to_the_unit_and_says_which_name_it_is():
    _, match, stop = asyncio.run(_Tools(FANS)._place("SF-07"))
    assert stop is None and match.main.iri == "b#SF7"
    assert match.note == "'SF-07' is the tag on drawings of Supply Fan - Floor 7"


def test_a_question_with_a_tag_is_told_both_names():
    said = asyncio.run(_Tools(FANS).places_in("What's going on with SF-07?"))
    assert "'SF-07' is the tag on drawings of Supply Fan - Floor 7 (SF7 in the" in said
    assert "look up both 'SF-07' and" in said


def test_a_tag_of_two_units_or_of_one_the_model_does_not_hold_is_no_place():
    twice = _record(3, "Room 7.31", tagInMaintenance="SF-07")
    assert asyncio.run(_Tools(FANS, twice)._by_tag("SF-07", _Tools(FANS)._places)) is None
    unknown = _record(4, "Chiller 9", tagOnDrawings="CH-09")
    assert asyncio.run(_Tools(unknown)._by_tag("CH-09", _Tools(FANS)._places)) is None
