"""What the response cache may give again, and for how long (BUG-2205, BUG-2206).

An alert set, a fault reported or a preference saved is something DONE. Repeating the words from
the cache tells the next person it was done for them, with nothing done. Those intents had said
``cacheable: false`` in their definitions for months and nothing read it.

A reading goes out of date. "How warm is it now?" was kept for an hour, and every repeat started
the hour again.
"""

from __future__ import annotations

import time

import pytest
import yaml

from orchestrator.services import response_cache as rc
from orchestrator.services.response_cache import ResponseCacheService, life_of, may_be_repeated

pytestmark = pytest.mark.unit

SENSOR = {"evidence_record": {"sources": [{"kind": "sensor", "source_id": "store:x"}]}}
MODEL = {"evidence_record": {"sources": [{"kind": "building_model", "source_id": "ontology"}]}}


class _Redis:
    """The three calls the cache makes, with the life each value was given."""

    def __init__(self) -> None:
        self.kept, self.life = {}, {}

    async def get(self, key):
        return self.kept.get(key)

    async def setex(self, key, ttl, value):
        self.kept[key], self.life[key] = value, ttl

    async def hincrby(self, *_args):
        return 1


@pytest.fixture()
def cache(monkeypatch):
    monkeypatch.setattr(rc, "CACHE_ENABLED", True)
    return ResponseCacheService(redis_client=_Redis(), ttl=3600, fuzzy=False)


@pytest.mark.parametrize(
    "intent",
    [
        "alert",
        "preference_management",
        "session_recall",
        "maintenance",
        "complaint",
        "feedback",
        "safety_report",
        "suggestion",
        "comfort_history",
        "control",
        "clarification",
    ],
)
def test_what_acts_or_is_about_one_person_is_not_repeated(intent):
    assert may_be_repeated(intent, "bldg1") is False


@pytest.mark.parametrize("intent", ["sensor_data", "metadata", "register", "capability", "trend"])
def test_what_is_about_the_building_is(intent):
    assert may_be_repeated(intent, "bldg1") is True


def test_a_building_s_own_intent_is_asked_the_same(monkeypatch):
    from orchestrator.intents import registry

    own = registry.IntentRegistry(
        intents=[
            registry.IntentDefinition(
                name="desk_booking",
                description="Book a desk.",
                pipeline_group="standalone",
                cacheable=False,
            )
        ]
    )
    monkeypatch.setattr(registry, "get_intent_registry", lambda _building=None: own)
    assert may_be_repeated("desk_booking", "a-building") is False


def test_definitions_that_cannot_be_read_store_nothing(monkeypatch):
    from orchestrator.intents import registry

    def broken(_building=None):
        raise RuntimeError("no file")

    monkeypatch.setattr(registry, "get_intent_registry", broken)
    assert may_be_repeated("maintenance", "bldg1") is False


@pytest.mark.asyncio
async def test_the_second_person_s_alert_is_not_answered_with_the_first_person_s(cache):
    words = "alert me when CO2 goes above 1000 in room 1"
    await cache.put(words, "Done.", "alert", building_id="b", role="facility_manager", user_id="a")
    assert await cache.get(words, building_id="b", role="facility_manager", user_id="z") is None


def test_an_answer_on_readings_is_kept_briefly():
    assert life_of("average temperature on floor 3 last week", SENSOR, 3600) == rc.READINGS_TTL


@pytest.mark.parametrize(
    "question",
    [
        "is anything broken right now?",
        "what is still open?",
        "which rooms are booked today?",
        "what is the latest alarm?",
    ],
)
def test_so_is_a_question_about_now(question):
    assert life_of(question, MODEL, 3600) == rc.READINGS_TTL


@pytest.mark.parametrize("question", ["how many rooms are on floor 3?", "where is the lift?"])
def test_what_the_building_is_made_of_is_kept_for_the_hour(question):
    assert life_of(question, MODEL, 3600) == 3600


def test_a_shorter_setting_is_not_lengthened():
    assert life_of("how warm is it now?", SENSOR, 10) == 10


@pytest.mark.asyncio
async def test_asking_again_does_not_start_the_hour_again(cache, monkeypatch):
    await cache.put("how many rooms are there?", "246", "metadata", metadata=MODEL)
    start = time.time()
    monkeypatch.setattr(rc.time, "time", lambda: start + 3000)
    assert (await cache.get("how many rooms are there?"))["response"] == "246"
    assert max(cache._redis.life.values()) <= 600
    monkeypatch.setattr(rc.time, "time", lambda: start + 3601)
    assert await cache.get("how many rooms are there?") is None


def test_every_intent_that_acts_says_so():
    """The switch is only as good as the definitions: an intent whose node writes must set it."""
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "orchestrator/intents/intent_definitions.yaml"
    said = {row["name"]: row for row in yaml.safe_load(path.read_text(encoding="utf-8"))["intents"]}
    writes = {"_report_intake_node", "_alert_mgmt_node", "_preference_management_node"}
    acting = [name for name, row in said.items() if row.get("node_method") in writes]
    assert {"alert", "preference_management", "maintenance"} <= set(acting)
    assert [name for name in acting if said[name].get("cacheable", True)] == []
