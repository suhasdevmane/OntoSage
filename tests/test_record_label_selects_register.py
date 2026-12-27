"""A record named in full in a question selects the register that holds it.

Plan of 24 December 2026, W1. The keyed benchmark asked for a date on a record named by its
label; 9 of 24 were answered, because the register was picked from words such as "last
completed" before anything checked which register held a record of that name.

The first version of the rule let any two-word name win. Measured on the 4,060-question bank
before it was switched on anywhere, it moved 32 selections and 2 of 124 guard questions: a
department labelled "Fire safety" took questions about fire safety assets. The two conditions
tested below brought that to 7 and 0. The rooms, records and names here are invented.
"""

import pytest

from orchestrator.services import record_registry as rr
from shared.config import Settings

pytestmark = pytest.mark.unit


def _cls(name, terms=(), instances=5):
    return rr.RecordClass(name, name, instances, tuple(terms))


CLASSES = [
    _cls("ServiceSchedule", ("service schedule", "last completed", "next due")),
    _cls("AVReadiness", ("av readiness",)),
    _cls("Department", ("department",)),
    _cls("FireSafetyAsset", ("fire safety asset", "fire safety assets")),
    _cls("DoorHardware", ("door hardware",)),
]


def _index(extra_taken=()):
    rows = [
        ("AVReadiness", "Foyer amplifier"),
        ("DoorHardware", "Plant room door"),
        ("FireSafetyAsset", "Fire assembly point C signage"),
        ("Department", "Fire safety"),
        ("ServiceSchedule", "Foyer glazing, internal"),
        ("Department", "Estates"),
        ("ServiceSchedule", "Lift 2"),
        ("AVReadiness", "Seminar suite"),
        ("DoorHardware", "Seminar suite"),
    ]
    vocabulary = [term for record in CLASSES for term in record.terms]
    return rr.index_record_labels(rows, list(extra_taken) + vocabulary)


def test_the_flag_is_off_unless_it_is_switched_on():
    assert Settings.model_fields["RECORD_LABEL_SELECTS_REGISTER"].default is False


def test_names_are_compared_without_case_or_punctuation():
    assert (
        rr.normalise_label("  Foyer glazing, internal — (Level 1) ")
        == "foyer glazing internal level 1"
    )


def test_a_short_or_one_word_name_is_not_indexed():
    index = _index()
    assert "estates" not in index and "lift 2" not in index
    assert index["foyer amplifier"] == {"AVReadiness"}


def test_a_name_that_is_a_registers_own_word_is_not_indexed():
    # "fire safety" sits inside "fire safety asset", the name of another register.
    assert "fire safety" not in _index()


def test_a_name_that_is_a_rooms_or_a_points_name_is_not_indexed():
    index = _index(extra_taken=["Room 1.04 — Plant room door lobby", "Foyer amplifier"])
    assert "plant room door" not in index and "foyer amplifier" not in index
    assert "fire assembly point c signage" in index


def test_the_register_holding_the_named_record_is_selected():
    index = _index()
    question = "When was the foyer amplifier last completed?"
    assert rr.class_for_record_label(question, CLASSES, index).local_name == "AVReadiness"
    question = "What is the next due date for the plant room door?"
    assert rr.class_for_record_label(question, CLASSES, index).local_name == "DoorHardware"
    question = "When is the fire assembly point C signage next due?"
    assert rr.class_for_record_label(question, CLASSES, index).local_name == "FireSafetyAsset"


def test_a_name_that_only_describes_the_next_word_selects_nothing():
    index = rr.index_record_labels([("Department", "Visitor parking")], [])
    assert rr.class_for_record_label("Who runs visitor parking?", CLASSES, index) is not None
    assert (
        rr.class_for_record_label("How many visitor parking bays are there?", CLASSES, index)
        is None
    )
    assert rr.class_for_record_label("Is visitor parking free today?", CLASSES, index) is None
    assert (
        rr.class_for_record_label("Is visitor parking, by the gate, open?", CLASSES, index)
        is not None
    )


def test_a_name_two_registers_share_selects_nothing():
    index = _index()
    assert index["seminar suite"] == {"AVReadiness", "DoorHardware"}
    question = "When was the seminar suite last checked?"
    assert rr.class_for_record_label(question, CLASSES, index) is None
    only_one = {"seminar suite": {"AVReadiness"}}
    assert rr.class_for_record_label(question, CLASSES, only_one).local_name == "AVReadiness"


def test_the_longest_name_in_the_question_decides():
    index = rr.index_record_labels(
        [("Department", "Plant room door"), ("DoorHardware", "North plant room door")], []
    )
    question = "When was the north plant room door last tested?"
    assert rr.class_for_record_label(question, CLASSES, index).local_name == "DoorHardware"


def test_a_register_the_building_does_not_hold_is_never_selected():
    index = rr.index_record_labels([("Warranty", "Chiller compressor warranty")], [])
    question = "When does the chiller compressor warranty need renewing?"
    assert rr.class_for_record_label(question, CLASSES, index) is None


def test_with_no_names_loaded_selection_is_what_it_was(monkeypatch):
    monkeypatch.setattr(rr, "_LABEL_INDEX", {})
    monkeypatch.setattr(rr, "_ID_PREFIXES", {})
    question = "When was the foyer amplifier last completed?"
    assert rr.class_for_record_label(question, CLASSES) is None
    assert rr.held_record_class(question, CLASSES).local_name == "ServiceSchedule"


def test_with_names_loaded_the_name_outranks_the_words_and_an_id_outranks_the_name(monkeypatch):
    monkeypatch.setattr(rr, "_LABEL_INDEX", _index())
    monkeypatch.setattr(rr, "_ID_PREFIXES", {"SVC": {"ServiceSchedule"}})
    monkeypatch.setattr(rr, "_LABEL_RULE_COUNTS", {"selected": 0, "shared": 0})
    question = "When was the foyer amplifier last completed?"
    assert rr.held_record_class(question, CLASSES).local_name == "AVReadiness"
    with_id = "Does SVC-07 cover the foyer amplifier?"
    assert rr.held_record_class(with_id, CLASSES).local_name == "ServiceSchedule"
    rr.held_record_class("When was the seminar suite last checked?", CLASSES)
    assert rr.label_rule_counts() == {"selected": 1, "shared": 1}


def test_clearing_the_cache_clears_the_names(monkeypatch):
    monkeypatch.setattr(rr, "_LABEL_INDEX", _index())
    rr.clear_cache()
    assert rr._LABEL_INDEX == {}
