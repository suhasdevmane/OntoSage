# -*- coding: utf-8 -*-
"""Faults read in the third set of unseen questions, once it had been graded (31 December 2026)."""

import asyncio
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import at_hours
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import first_attempt, second_attempt
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import way_out

pytestmark = pytest.mark.unit


def _known(question):
    return first_attempt.lookups_known(question, [])


def _map(*named):
    book = cat.Catalogue()
    for iri, kind, label in named:
        place = cat.Place(iri, kind, label)
        place.names = {cat.tokens(label), cat.tokens(iri)}
        book.places[iri] = place
    return book


# ---------------------------------------------------------------- one building, two identifiers
def test_a_building_held_twice_is_not_asked_back_about():
    book = _map(("Hill", "building", "Hill House"), ("HillHouse", "building", "Hill House"))
    found = book.resolve("Hill House")
    assert found.status == cat.FOUND and found.main.kind == "building"
    rooms = _map(("A", "room", "Store"), ("B", "room", "Store"))
    assert rooms.resolve("Store").status == cat.SEVERAL


# ------------------------------------------------------------------ a charger is not the car park
def test_the_state_of_a_charger_is_not_the_free_bays_of_the_car_park(monkeypatch):
    from orchestrator.services import sensor_binder

    people = SimpleNamespace(name="occupancy", label="occupancy", classes=["Count"])
    bays = SimpleNamespace(name="parking_free", label="", classes=["Count"])

    def detect(text, *_args):
        return [people] if text == "occupancy" else [bays] if "parking" in text else []

    monkeypatch.setattr(sensor_binder, "detect_quantities", detect)
    book = _map(("EV1", "equipment", "EV Charger 1 — Parking Level"), ("P", "room", "Parking area"))
    book.sensors = lambda _specs: ["a sensor"]
    box = tb.Toolbox(namespace="urn:x#")

    async def the_map():
        return book

    monkeypatch.setattr(box, "_map", the_map)
    counts = lambda place: asyncio.run(box._what_the_place_counts(place, "state"))  # noqa: E731
    assert counts("EV Charger 1 — Parking Level") == ""
    assert counts("Parking area") == "parking free"


# ----------------------------------------------------------------- what a place is like is no name
@pytest.mark.parametrize(
    "said, name", [("foyer welcoming", "foyer"), ("clean kitchen", "kitchen"), ("store", "store")]
)
def test_words_for_what_a_place_is_like_are_not_looked_for(said, name):
    assert " ".join(tb._WHAT_IT_IS_LIKE_RE.sub(" ", said).split()) == name


def test_a_place_found_by_another_name_says_that_it_is_the_one(monkeypatch):
    book = _map(("R1", "room", "Main Reception"))
    box = tb.Toolbox(namespace="urn:x#")

    async def the_map():
        return book

    async def none(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(box, "_map", the_map)
    for name in ("_facts", "_records_about"):
        monkeypatch.setattr(box, name, none)
    got = asyncio.run(box.find_places("foyer welcoming"))
    assert got["places"][0]["name"] == "Main Reception"
    assert "'foyer'" in got["this_is_the_place_asked_about"]
    assert "this_is_the_place_asked_about" not in asyncio.run(box.find_places("Main Reception"))


# --------------------------------------------------------------------- today against what is usual
def test_todays_use_is_set_beside_the_same_hours(monkeypatch):
    ((tool, given),) = _known("Is water consumption higher than expected today?")
    assert (tool, given["quantity"], given["place"]) == (
        "compare_with_usual",
        "water",
        "the building",
    )
    ((tool, given),) = _known("Are we using more electricity than normal right now?")
    assert tool == "compare_with_usual" and "start" not in given


@pytest.mark.parametrize(
    "question",
    [
        "Is the power factor normal right now?",
        "Is water use on floor 2 higher than usual today?",
        "How much water did we use today?",
        "Is the temperature higher than expected today?",
    ],
)
def test_other_questions_are_not_read_as_the_use_of_today(question):
    assert first_attempt._is_today_as_expected(question) == []


# ------------------------------------------------------------------------------ daylight
def test_daylight_is_read_around_midday():
    ((tool, given),) = _known("Which desks would suit live plants and sunlight?")
    assert tool == "what_is_usual" and given["quantity"] == "illuminance"
    assert (given["from_time"], given["to_time"]) == ("11:00", "14:00")
    assert at_hours.by_daylight("Which savings came from daylight dimming?") == []
    assert at_hours.by_daylight("Which rooms are brightest?") == []


# ------------------------------------------------------------------------- another way out
def test_a_blocked_exit_is_answered_with_the_procedure_and_the_exits():
    tools = [t for t, _ in _known("If the main exit is blocked by smoke, what is the other route?")]
    assert tools == ["find_facility_or_topic", "find_places"]
    assert way_out.lookups("The fire door is blocked by boxes") == []
    assert way_out.lookups("What are the opening hours?") == []


def test_a_refuge_is_not_the_way_out():
    asked = "If the main exit is blocked by smoke, what is the other route?"
    assert way_out.objection(asked, "Take route R-2, which leads to the Level 1 refuge.")
    assert not way_out.objection(
        asked, "Leave by another marked fire exit. A refuge is for those..."
    )
    assert not way_out.objection("Where is the refuge?", "The refuge is on Level 1.")


# --------------------------------------------------------------------- conditions by floor
def test_conditions_across_the_floors_are_readings_and_no_plan():
    question = "Can you summarize environmental conditions across all floors?"
    asked = _known(question)
    assert {t for t, _ in asked} == {"rank_places"} and {g["of"] for _, g in asked} == {"floors"}
    assert first_attempt._floors_with_no_quantity("Show me the plan of floor 3") == []


# ------------------------------------------------------------------- a unit is general knowledge
def test_the_unit_of_a_quantity_is_general_knowledge():
    assert first_attempt.asks_how_things_are("What is the unit of resistance?")
    assert not first_attempt.asks_how_things_are("What is the unit of the meter on this floor?")


# ------------------------------------------------------- a lane that failed is looked up at last
def test_a_plan_or_a_report_that_came_to_nothing_is_looked_up(monkeypatch):
    from shared.config import settings

    kind = {"kind": "did_not_answer", "established": False, "why": "nothing"}
    monkeypatch.setattr(settings, "SECOND_ATTEMPT_ENABLED", False, raising=False)
    monkeypatch.setattr(settings, "AGENT_FIRST_ENABLED", True, raising=False)
    assert second_attempt.enabled("floor_plan") and not second_attempt.enabled("control")
    assert second_attempt.wanted(kind, {}, "report")[0]
    assert not second_attempt.wanted(kind, {}, "control")[0]
    assert not second_attempt.wanted({"kind": "answered"}, {}, "report")[0]
    monkeypatch.setattr(settings, "AGENT_FIRST_ENABLED", False, raising=False)
    assert not second_attempt.enabled("floor_plan")
