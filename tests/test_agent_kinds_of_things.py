# -*- coding: utf-8 -*-
"""What kinds of equipment and rooms there are is found by meaning. The building is made up.

"Does each floor have its own HVAC unit?" was answered no: the search held a text about zones and
none of the six air handlers.
"""

from types import SimpleNamespace

import pytest

from orchestrator.services.agent import by_meaning as bm
from orchestrator.services.agent import other_lookups as ol

pytestmark = pytest.mark.unit


def _thing(name, types, floor=None, kind="equipment"):
    return SimpleNamespace(said=name, label=name, types=types.split(), floor=floor, kind=kind)


PLACES = [
    *(
        _thing(f"Air handler, level {n}", "AHU Air_Handling_Unit HVAC_Equipment Equipment", n)
        for n in range(12)
    ),
    _thing("Boiler A", "Boiler HVAC_Equipment Equipment"),
    _thing("Boiler B", "Boiler HVAC_Equipment Equipment"),
    _thing("Room 1.1", "Conference_Room Room Space", 1, "room"),
    _thing("Room 1.2", "Room Space", 1, "room"),
    _thing("Level 1", "Floor", 1, "floor"),
]


def _by_name():
    return {e.name: e for e in ol.of_kinds(PLACES)}


def test_each_kind_is_one_entry_named_by_what_says_most_of_it():
    assert set(_by_name()) == {"air handling unit", "boiler", "conference room"}


def test_a_kind_says_how_many_there_are_and_on_which_floors():
    shown = _by_name()["air handling unit"].shown
    assert shown["how_many"] == 12 and shown["floors"].startswith("0, 1, 2")
    assert len(shown["names"]) == ol._NAMES and shown["names_not_shown"] == 12 - ol._NAMES
    assert shown["kind_of_equipment"] == "air handling unit, ahu"
    assert "names_not_shown" not in _by_name()["boiler"].shown


def test_it_is_searched_by_every_name_of_its_class():
    texts = " ".join(_by_name()["air handling unit"].texts).lower()
    assert "ahu" in texts and "hvac equipment" in texts and "level 11" in texts


def test_kinds_stand_beside_the_records_and_never_in_place_of_one():
    record = [(bm.Entry("Job", f"job {n}", ["t"], {"a": "b"}), 0.9 - n / 100) for n in range(6)]
    kinds = [(e, 0.95) for e in ol.of_kinds(PLACES)]
    got = [e.source for e, _s in bm.chosen(sorted(kinds + record, key=lambda f: -f[1]))]
    assert got.count(ol.MODELLED) == ol.BESIDE[ol.MODELLED]
    assert got.count("Job") == len([e for e, _s in bm.chosen(record)])
