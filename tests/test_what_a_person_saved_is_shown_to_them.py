# -*- coding: utf-8 -*-
"""A saved preference can be read back, listed and removed, and nothing is "saved" that was not."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from orchestrator.services import user_preference_store as ups
from tests.test_usual_place import FakeRedis

pytestmark = pytest.mark.unit

run = asyncio.run


@pytest.fixture
def store(monkeypatch):
    import orchestrator.redis_manager as rm

    fake = FakeRedis()
    monkeypatch.setattr(rm, "redis_manager", fake)
    return fake


def say(text, user_id="u-7", role="occupant"):
    """One turn of the preference lane."""
    from orchestrator.workflow._orchestrator import WorkflowOrchestrator

    state = SimpleNamespace(
        messages=[SimpleNamespace(role="user", content=text)],
        intermediate_results={"user_id": user_id, "user_role": role},
    )
    run(WorkflowOrchestrator._preference_management_node(SimpleNamespace(), state))
    return state.intermediate_results["dialogue_response"]


def test_what_was_saved_is_listed_and_what_was_removed_is_not(store):
    assert "22.0–24.0 °C" in say("Remember I prefer temperatures between 22 and 24 degrees")
    assert "≤45.0 dB" in say("I like noise below 45 dB")
    listed = say("What are my preferences?")
    assert "22.0–24.0 °C" in listed and "≤45.0 dB" in listed
    assert "forgotten your temperature" in say("Forget my temperature preference")
    assert "didn't have a temperature" in say("Forget my temperature preference")
    assert "22.0" not in say("What are my preferences?")
    assert "cleared your saved preference." in say("Clear my preferences")


def test_an_entry_written_before_this_was_fixed_is_still_listed(store):
    """The entries already in the store were encoded twice."""
    doc = {"category": "temperature_comfort", "label": "Temperature", "pref_min": 21.0}
    store.held["user:pref:u-7:temperature_comfort"] = json.dumps(json.dumps(doc))
    assert run(ups.UserPreferenceStore().list_preferences("u-7")) == [doc]
    assert run(ups.UserPreferenceStore().get_preference("u-7", "temperature_comfort")) == doc


@pytest.mark.parametrize(
    "question",
    ["What are my personal comfort preferences?", "Do you have my preferences saved?"],
)
def test_asking_what_is_saved_does_not_overwrite_it(store, question):
    say("Remember I prefer temperatures between 22 and 24 degrees")
    before = dict(store.held)
    assert "22.0–24.0 °C" in say(question)
    assert store.held == before


def test_nothing_is_said_to_be_saved_when_no_range_was_given(store):
    said = say("Remember my comfort preference")
    assert "saved nothing" in said and "Saved!" not in said
    assert not store.held


def test_a_store_that_refuses_the_write_is_not_reported_as_saved(store, monkeypatch):
    async def refuse(*_a, **_k):
        return False

    monkeypatch.setattr(store, "set_cache", refuse)
    assert "couldn't save" in say("Remember I prefer 22 to 24 degrees")


@pytest.mark.parametrize("who, role", [("openwebui_user", "readonly"), ("", ""), ("u-1", "guest")])
def test_a_reader_nobody_identified_keeps_nothing(store, who, role):
    """They share one account, so one stranger's range was applied to every other (BUG-1828)."""
    assert "logged in" in say("Remember I prefer 22 to 24 degrees", who, role)
    assert not store.held


@pytest.mark.parametrize(
    "text, reads",
    [
        ("set my comfort preference to 23°C", ("temperature_comfort", 22.0, 24.0)),
        ("I prefer it around 21.5 degrees", ("temperature_comfort", 20.5, 22.5)),
        ("between 21 °C and 23 °C suits me", ("temperature_comfort", 21.0, 23.0)),
        ("I like it warmer", ("temperature_comfort", 23.0, 26.0)),
        ("I like it quieter", ("noise_comfort", None, 45.0)),
        ("keep co2 under 1000 ppm for me", ("co2_comfort", None, 1000.0)),
        ("I want humidity at least 40%", ("humidity_comfort", 40.0, None)),
        ("I need light of 500 lux", ("illuminance_comfort", 500.0, None)),
        ("I only slightly mind", ("temperature_comfort", None, None)),
    ],
)
def test_a_range_is_read_from_the_words(text, reads):
    assert ups.read_range(text) == reads
