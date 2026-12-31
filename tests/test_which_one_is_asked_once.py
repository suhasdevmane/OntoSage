# -*- coding: utf-8 -*-
""" "Which meeting room do you mean?" is asked once, and then all of them are read."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from orchestrator.services.agent import asked_once, upstairs
from orchestrator.services.referent_resolver import ask_which_space

pytestmark = pytest.mark.unit

ASKED = [
    {"role": "user", "content": "How many people are in the meeting room?"},
    {"role": "assistant", "content": ask_which_space("the meeting room")},
]


def test_the_kind_that_was_asked_about_is_known() -> None:
    assert asked_once.kind_asked_about(ASKED) == "meeting room"
    as_objects = [SimpleNamespace(**m) for m in ASKED]
    assert asked_once.kind_asked_about(as_objects) == "meeting room"
    assert asked_once.kind_asked_about(ASKED[:1]) == ""
    # "Which room do you mean by 'here'?" has no kind: any room of the building is no answer.
    here = [{"role": "assistant", "content": ask_which_space("here")}]
    assert asked_once.kind_asked_about(here) == ""
    later = [*ASKED, {"role": "assistant", "content": "Twelve people are there."}]
    assert asked_once.kind_asked_about(later) == ""


def test_the_loop_is_told_to_read_them_all_and_not_to_ask_again() -> None:
    said = asked_once.context("and upstairs?", ASKED)
    assert "Do not ask again" in said and "'meeting rooms upstairs'" in said
    assert asked_once.context("2.13", ASKED) == ""  # that is the answer to the question
    assert asked_once.context("and upstairs?", []) == ""


class Tools:
    def __init__(self) -> None:
        self.asked: List[str] = []

    async def _map(self) -> Any:
        return SimpleNamespace(floors=lambda: [SimpleNamespace(floor=n) for n in (0, 1, 2)])

    async def _several(self, name: str, given: Dict[str, Any]) -> None:
        return None

    async def read_now(self, place: str, quantity: str) -> Dict[str, Any]:
        self.asked.append(place)
        known = place.startswith("meeting rooms")
        return {"status": "ok" if known else "not_found", "place": place, "value": 0}


@pytest.mark.parametrize("said", ["meeting rooms upstairs", "the meeting room upstairs", "upstairs meeting rooms"])  # fmt: skip
def test_rooms_of_a_kind_upstairs_are_read_floor_by_floor(said: str) -> None:
    tools = Tools()
    got = asyncio.run(upstairs.read(tools, "read_now", {"place": said, "quantity": "people"}))
    assert tools.asked == ["meeting rooms on floor 1", "meeting rooms on floor 2"]
    assert got["status"] == "ok" and got["place"].startswith("meeting rooms on floor 1")


def test_a_kind_the_building_has_not_is_left_to_the_lookup() -> None:
    given = {"place": "saunas upstairs", "quantity": "people"}
    assert asyncio.run(upstairs.read(Tools(), "read_now", given)) is None


@pytest.mark.parametrize("loop_on, asks", [(True, False), (False, True)])
def test_the_same_question_is_not_asked_back_twice(monkeypatch, loop_on: bool, asks: bool) -> None:
    from orchestrator.agents import dialogue_agent as da

    assert "asked_once.kind_asked_about(state.messages[:-1])" in _source(da)
    monkeypatch.setattr(da.first_attempt, "enabled", lambda: loop_on)
    again = da.first_attempt.enabled() and bool(da.asked_once.kind_asked_about(ASKED))
    assert (not again) is asks


def _source(module: Any) -> str:
    from pathlib import Path

    return Path(module.__file__).read_text(encoding="utf-8")
