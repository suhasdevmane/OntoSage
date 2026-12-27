# -*- coding: utf-8 -*-
"""The place a person asked to be remembered is theirs, is a real one, and is used only for them."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from orchestrator.services import user_preference_store as ups
from orchestrator.services import usual_place as up
from orchestrator.services.agent import catalogue

pytestmark = pytest.mark.unit

run = asyncio.run
WHO = {"user_id": "u-7", "user_role": "occupant"}


class FakeRedis:
    """Redis as ``redis_manager`` offers it: values are encoded on the way in."""

    def __init__(self):
        self.held = {}
        self.client = self

    async def _ensure_client(self):
        return self

    async def set_cache(self, key, value, ttl=0):
        self.held[key] = json.dumps(value)
        return True

    async def get_cache(self, key):
        return json.loads(self.held[key]) if key in self.held else None

    async def get(self, key):
        return self.held.get(key)

    async def delete(self, key):
        return 1 if self.held.pop(key, None) is not None else 0

    async def scan_iter(self, match=""):
        for key in [k for k in self.held if k.startswith(match.rstrip("*"))]:
            yield key


def _place(name, kind="room", floor=1, *also):
    names = {catalogue.tokens(n) for n in (name, *also)}
    return catalogue.Place(f"urn:x#{name}", kind, name, names=names, floor=floor)


@pytest.fixture
def building(monkeypatch):
    """A building with two rooms, a floor and two places that share a word; the feature on."""
    import orchestrator.redis_manager as rm
    from shared.config import settings

    store = FakeRedis()
    held = catalogue.Catalogue()
    for place in (
        _place("Room 7.31", "room", 7),
        _place("Room 7.32", "room", 7),
        _place("Reading Room", "room", 0),
        _place("Wet Lab North", "room", 2),
        _place("Wet Lab South", "room", 2),
        _place("Floor 7", "floor", 7),
        _place("AHU 01", "equipment", None),
    ):
        held.places[place.iri] = place

    async def _current(_run, _namespace):
        return held

    monkeypatch.setattr(rm, "redis_manager", store)
    monkeypatch.setattr(catalogue, "current", _current)
    monkeypatch.setattr(settings, "USUAL_PLACE_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "BUILDING_ID", "bldg_x", raising=False)
    return store


def tell(text, user_id="u-7"):
    command = run(up.asked(text))
    return run(up.carry_out(command, user_id)) if command else None


# ------------------------------------------------------------------ reading the words
@pytest.mark.parametrize(
    "text, name",
    [
        ("Remember that my office is 7.31", "7.31"),
        ("Please remember my office is room 7.31.", "room 7.31"),
        ("Can you remember that I work in Room 7.31, please?", "Room 7.31"),
        ("Don't forget my desk is in 7.31", "7.31"),
        ("Set my usual room to 7.31 from now on", "7.31"),
        ("Save Room 7.31 as my office", "Room 7.31"),
        ("Remember I usually sit in the Reading Room", "Reading Room"),
        ("My office is 7.31, please remember that", "7.31"),
    ],
)
def test_a_place_is_read_from_what_was_said(text, name):
    assert up.read_command(text) == up.Command("keep", name)


@pytest.mark.parametrize(
    "text, kind",
    [
        ("Forget my office", "forget"),
        ("please forget where I work", "forget"),
        ("What is my room?", "which"),
        ("What do you remember about me?", "about_me"),
        ("what have you saved about me", "about_me"),
    ],
)
def test_seeing_it_and_removing_it_are_commands_too(text, kind):
    assert up.read_command(text).kind == kind


@pytest.mark.parametrize(
    "text",
    [
        "My office is 7.31",  # said, not asked to be kept
        "I work in Room 7.31",
        "Is my office too warm?",
        "Where is my office?",
        "Which room is the warmest?",
        "Remember I prefer temperatures between 22 and 24 degrees",
        "Please note that my office is 28 degrees",
        "Forget my temperature preference",
        "Do not forget to check Room 7.31",
        "Use the readings from 7.31",
        "",
    ],
)
def test_anything_else_is_not(text):
    assert up.read_command(text) is None


def test_a_complaint_in_the_shape_of_a_command_is_left_alone(building):
    assert run(up.asked("Please note that my office is always noisy")) is None
    assert run(up.asked("Remember I usually sit in the Reading Room")) is not None


# ------------------------------------------------------------------ keeping it
def test_it_is_kept_seen_used_and_removed(building):
    assert "**Room 7.31**" in tell("Remember that my office is 7.31")
    assert run(up.held(WHO))["place"] == "Room 7.31"
    assert "Room 7.31" in tell("What is my room?")
    assert "Usual place: **Room 7.31**" in tell("What do you remember about me?")
    assert "forgotten that Room 7.31" in tell("Forget my office")
    assert run(up.held(WHO)) is None
    assert "nothing to forget" in tell("Forget my office")


@pytest.mark.parametrize(
    "text, says",
    [
        ("Remember that my office is 9.99", "could not find"),
        ("Remember that my lab is Wet Lab", "more than one place"),
        ("Remember that my room is AHU 01", "could not find"),
    ],
)
def test_a_place_the_building_does_not_have_is_not_kept(building, text, says):
    assert says in tell(text)
    assert not building.held


def test_it_belongs_to_one_person_in_one_building(building, monkeypatch):
    from shared.config import settings

    tell("Remember that my office is 7.31")
    assert run(up.held({**WHO, "user_id": "u-8"})) is None
    assert run(up.held({**WHO, "user_role": "guest"})) is None
    monkeypatch.setattr(settings, "BUILDING_ID", "bldg_y", raising=False)
    assert run(up.held(WHO)) is None


def test_nobody_in_particular_has_no_usual_place(building):
    """Every request nobody is named on runs as one account (BUG-1828)."""
    tell("Remember that my office is 7.31", user_id="openwebui_user")
    assert run(up.held({"user_id": "openwebui_user", "user_role": "readonly"})) is None


def test_off_is_off(building, monkeypatch):
    from shared.config import settings

    tell("Remember that my office is 7.31")
    monkeypatch.setattr(settings, "USUAL_PLACE_ENABLED", False, raising=False)
    assert run(up.held(WHO)) is None
    assert run(up.asked("Remember that my office is 7.31")) is None


# ------------------------------------------------------------------ using it
MINE = {"place": "Room 7.31", "kind": "room", "floor": 7}


@pytest.mark.parametrize(
    "asked, read",
    [
        ("Is my office too warm?", "Is Room 7.31 too warm?"),
        ("How warm is it in here?", "How warm is it in Room 7.31?"),
        ("Is this room free at 2pm?", "Is Room 7.31 free at 2pm?"),
        ("Which rooms on my floor are quiet?", "Which rooms on floor 7 are quiet?"),
        ("Compare my office with 7.32", "Compare Room 7.31 with 7.32"),
        ("Is there a printer near me?", "Is there a printer near Room 7.31?"),
    ],
)
def test_the_lanes_are_given_the_name(asked, read):
    assert up.refers(asked)
    assert up.with_the_name(asked, MINE) == read


@pytest.mark.parametrize(
    "text",
    [
        "Is this room (Room 7.32) free?",
        "What is the temperature in Room 7.32?",
        "Can I change my room booking?",
        "How many rooms are there?",
    ],
)
def test_a_question_that_names_its_place_is_left_as_it_is(text):
    assert not up.refers(text)
    assert up.with_the_name(text, MINE) == text


def test_the_nearest_is_read_as_the_nearest_to_it_and_not_reworded():
    text = "Where is the nearest toilet?"
    assert up.refers(text) and up.with_the_name(text, MINE) == text
    assert "Room 7.31" in up.in_words(MINE) and up.in_words(None) == ""


def test_the_loop_is_told_only_when_the_question_leaves_the_place_unsaid(building, monkeypatch):
    from orchestrator.services.agent import first_attempt, second_attempt

    told = []

    async def _loop(question, bus, why, **kwargs):
        told.append((kwargs["context"], kwargs["stated"]))
        return {}

    monkeypatch.setattr(second_attempt, "run", _loop)
    tell("Remember that my office is 7.31")
    mine = run(first_attempt._attempt("Is my office too warm?", dict(WHO), [], ""))
    named = run(first_attempt._attempt("Is Room 7.32 too warm?", dict(WHO), [], ""))
    assert "Room 7.31" in told[0][0] and "Room 7.31" in told[0][1]
    assert "Room 7.31" not in told[1][0] and told[1][1] == ""
    assert mine["personal"] is True and named["personal"] is False


def test_the_answer_is_neither_read_from_nor_written_to_the_shared_cache(building):
    from orchestrator.workflow._orchestrator import WorkflowOrchestrator

    def turn(text):
        message = SimpleNamespace(role="user", content=text, metadata={})
        return SimpleNamespace(messages=[message], user_message=text, intermediate_results={})

    assert WorkflowOrchestrator._means_the_askers_place(turn("Is my office too warm?"))
    assert not WorkflowOrchestrator._means_the_askers_place(turn("Is Room 7.32 too warm?"))


# ------------------------------------------------------------------ told, and not to be kept
@pytest.mark.parametrize(
    "text, name",
    [
        ("My room is 7.31.", "Room 7.31"),
        ("I'm in room 7.32", "Room 7.32"),
        ("Hi, I work in 7.31", "Room 7.31"),
        ("I am on floor 7", "Floor 7"),
    ],
)
def test_a_person_who_says_which_room_is_theirs_is_thanked(building, text, name):
    """BUG-1920: "My room is 5.02." was answered with the room's sensors after 44 seconds."""
    said = run(up.told(text))
    assert f"**{name}**" in said and "In this conversation" in said
    assert building.held == {}


@pytest.mark.parametrize(
    "text",
    [
        "My room is 28 degrees",
        "My room is 7.31, is it free?",
        "My office is 7.31 and it is freezing",
        "I'm in 7.31. It feels stuffy",
        "Remember that my office is 7.31",
        "My room is 9.99",
        "I'm in the Reading Room",
        "What is my room?",
    ],
)
def test_anything_more_than_the_name_is_read_as_what_it_is(building, text):
    assert run(up.told(text)) == ""


def test_nobody_is_thanked_while_the_feature_is_off(building, monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "USUAL_PLACE_ENABLED", False, raising=False)
    assert run(up.told("My room is 7.31.")) == ""
