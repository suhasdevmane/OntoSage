# -*- coding: utf-8 -*-
"""The solved examples given to the tool loop: that each could be run, and how they are picked."""

import asyncio
import re

import pytest

from orchestrator.services.agent import examples as ex
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent.toolbox import TOOL_SPECS

pytestmark = pytest.mark.unit

SPECS = {t["function"]["name"]: t["function"]["parameters"] for t in TOOL_SPECS}
ALL = ex.load()
CALLS = [(e["ask"], call) for e in ALL for call in (e["use"], e.get("then")) if call]


@pytest.fixture(autouse=True)
def forget():
    ex._KEPT.clear()
    yield
    ex._KEPT.clear()


@pytest.mark.parametrize("asked, call", CALLS, ids=[a[:40] for a, _ in CALLS])
def test_every_example_is_a_lookup_that_exists(asked, call):
    [(tool, given)] = call.items()
    given = given or {}
    assert tool in SPECS, tool
    known = SPECS[tool]["properties"]
    assert set(given) <= set(known), set(given) - set(known)
    assert set(SPECS[tool].get("required") or []) <= set(given)
    for name, value in given.items():
        allowed = known[name].get("enum")
        assert not allowed or value in allowed, (name, value)


def test_no_example_is_about_one_building():
    """A room, a floor, a building's own word in an example would be repeated in another's answer."""
    text = ex._FILE.read_text(encoding="utf-8")
    assert not re.search(r"\b\d+\.\d{2}\b|bldg|abacws|cardiff", text, re.IGNORECASE)


def test_each_is_asked_once():
    asked = [ex.plain(e["ask"]).lower() for e in ALL]
    assert len(asked) == len(set(asked)) and len(asked) > 50


def test_the_lookups_are_all_shown_somewhere():
    # What the assistant can do is looked up before the model is asked, never by example.
    shown_without = {"find_places", "what_can_be_done"}
    assert {tool for _, call in CALLS for tool in call} >= set(SPECS) - shown_without


async def by_letters(texts):
    """A stand-in for the model: how often each letter comes."""
    return [[float(t.lower().count(chr(97 + i))) for i in range(26)] for t in texts]


def test_the_nearest_examples_are_given_with_their_lookups():
    asked = ALL[0]["ask"]
    said = asyncio.run(ex.in_words(asked, by_letters))
    assert f'"{asked}"' in said and next(iter(ALL[0]["use"])) in said
    assert said.count('\n- "') <= ex._SHOWN


def test_none_is_given_when_nothing_is_like_it():
    assert ex.nearest([1.0, 0.0], [[0.0, 1.0]]) == []
    assert ex.nearest([1.0, 0.0], [[1.0, 0.0], [0.9, 0.5], [0.7, 0.7]]) == [(0, 1.0), (1, 0.874)]
    assert ex.nearest([1.0], []) == []


def test_a_failing_model_costs_the_examples_and_not_the_turn():
    async def broken(_texts):
        raise RuntimeError("no model")

    assert asyncio.run(ex.in_words("Which room is the warmest now?", broken)) == ""
    assert asyncio.run(ex.in_words("Which room is the warmest now?", None)) == ""


def test_they_are_worked_out_once():
    calls = []

    async def counted(texts):
        calls.append(len(texts))
        return await by_letters(texts)

    for _ in range(2):
        asyncio.run(ex.in_words("Which room is the warmest now?", counted))
    assert calls == [len(ALL), 1, 1]


def test_off_by_default_and_not_where_the_lookup_is_settled(monkeypatch):
    from shared.config import settings

    class Box:
        embed_many = staticmethod(by_letters)

    def given(earlier=(), known=()):
        return asyncio.run(sa._solved_before(Box(), ALL[0]["ask"], earlier, known))

    monkeypatch.setattr(settings, "AGENT_EXAMPLES_ENABLED", False, raising=False)
    assert given() == ""
    monkeypatch.setattr(settings, "AGENT_EXAMPLES_ENABLED", True, raising=False)
    assert given()
    assert given(earlier=[{"tool": "read_now"}]) == "" and given(known=[("read_now", {})]) == ""
