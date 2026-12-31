# -*- coding: utf-8 -*-
"""What twelve conversations of a day in December asked and did not get (30 December 2026):
downstairs, sensors gone quiet, a quiet place on a later day, "the closure", the floor that went
up the most, an inspection that is due, and a check that failed and took the answer with it."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from orchestrator.services.agent import closures
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import functions_here, loop
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import upstairs

pytestmark = pytest.mark.unit


# ------------------------------------------------------------------------------ downstairs
class _Floors:
    """A toolbox of three floors that says which place was read."""

    def __init__(self, numbers: List[int]) -> None:
        self._numbers = numbers

    async def _map(self) -> Any:
        places = [SimpleNamespace(floor=n) for n in self._numbers]
        return SimpleNamespace(floors=lambda: places)

    async def _several(self, name: str, given: Dict[str, Any]) -> None:
        return None

    async def read_now(self, **given: Any) -> Dict[str, Any]:
        return {"status": "ok", "place": given["place"], "value": 20.5}


@pytest.mark.parametrize("numbers, ground", [([0, 1, 2], 0), ([1, 2, 3], 1), ([-1, 0, 1], 0)])
def test_downstairs_is_the_ground_floor(numbers: List[int], ground: int) -> None:
    given = {"place": "downstairs", "quantity": "temperature"}
    got = asyncio.run(upstairs.read(_Floors(numbers), "read_now", given))
    assert got and got["place"] == f"floor {ground}"
    assert "read as the ground floor" in got["read_as"]


def test_another_place_is_not_downstairs() -> None:
    given = {"place": "the room downstairs from me", "quantity": "temperature"}
    assert asyncio.run(upstairs.read(_Floors([0, 1]), "read_now", given)) is None


# ------------------------------------------------------------------------- sensors gone quiet
@pytest.mark.parametrize(
    "question",
    ["Which sensors have gone quiet?", "Have any meters gone dark?", "Any sensors gone missing?"],
)
def test_a_sensor_that_has_gone_quiet_is_no_measure_of_noise(question: str) -> None:
    if question.startswith(("Which", "Any")):
        assert fa.lookups_known(question, []) == [("what_is_wrong_now", {"about": "sensors"})]
    assert not closures.change_the_answer(question)


def test_a_quiet_room_is_still_asked_of_an_open_building() -> None:
    assert closures.change_the_answer("Is there a quiet room I can use?")


# ------------------------------------------------------------------ "the closure"
CLOSED = [
    {"_whole": True, "_floor": None, "closed": "the whole building", "why": "Winter break",
     "from": "2026-12-23 00:00", "to": "2027-01-04 07:00"},
    {"_whole": False, "_floor": 2, "closed": "Floor 2", "why": "Painting",
     "from": "2027-01-11 00:00", "to": "2027-01-15 18:00"},
]  # fmt: skip


def _meant(question: str, now: datetime, monkeypatch: Any) -> str:
    async def between(tools: Any, start: str, end: str) -> List[Dict[str, Any]]:
        return [c for c in CLOSED if c["to"] > start and c["from"] < end]

    monkeypatch.setattr(closures, "between", between)
    tools = SimpleNamespace(_now=lambda: now, _to_local=lambda t: f"{t:%Y-%m-%d %H:%M:%S}")
    return asyncio.run(closures.said(tools, question=question))


@pytest.mark.parametrize("now", [datetime(2026, 12, 30, 12, 0), datetime(2027, 1, 20, 9, 0)])
def test_the_closure_is_that_of_the_building(now: datetime, monkeypatch: Any) -> None:
    question = "How much electricity did each floor use the week before the closure?"
    assert closures.change_the_answer(question)
    said = _meant(question, now, monkeypatch)
    assert "2026-12-16 to 2026-12-22" in said and "do not ask which" in said
    assert "CLOSED NOW" not in said  # whether it can be used now is not asked


def test_a_closure_that_is_named_is_that_one() -> None:
    assert not closures._THE_CLOSURE_RE.search("Why was the closure of floor 2 moved?")
    assert not closures._THE_CLOSURE_RE.search("Are any closures planned?")


# ------------------------------------------------------------ which floor went up the most
def _sides(start: str, end: str, question: str) -> Any:
    before = [{"tool": "rank_places", "arguments": {"quantity": "electricity", "of": "floors",
                                                     "start": start, "end": end}}]  # fmt: skip
    got = fa._which_floor_drove_it(question, before)
    return got and [(s["start"], s["end"]) for s in got[0][1]["sides"]]


def test_the_floors_are_set_beside_the_period_before() -> None:
    asked = "Which one went up the most against the week before that?"
    week = [("2026-12-09", "2026-12-15"), ("2026-12-16", "2026-12-22")]
    assert _sides("2026-12-16T00:00", "2026-12-22T23:59", asked) == week
    assert _sides("2026-12-16", "2026-12-23 00:00", asked) == week
    month = "Which floor rose the most compared with the month before?"
    assert _sides("2026-11-01", "2026-11-30", month)[0] == ("2026-10-01", "2026-10-31")
    assert _sides("2026-12-16", "2026-12-22", "Which one used the most?") == []


# ------------------------------------------------------------- what needs an inspection
@pytest.mark.parametrize(
    "question, about",
    [
        ("What needs a statutory inspection in January?", "statutory inspection"),
        ("What needs a service this month?", "servic"),
        ("What needs inspecting next week?", ""),
    ],
)
def test_what_needs_an_inspection_is_what_is_due(question: str, about: str) -> None:
    tool, given = fa.lookups_known(question, [])[0]
    assert tool == "what_is_due"
    assert given.get("about", "") == about


class _Sides:
    """As much of the toolbox as a comparison of floors needs."""

    def __init__(self, *numbers: int) -> None:
        self.numbers, self.asked = numbers, []

    async def _map(self) -> "_Sides":
        return self

    def floors(self) -> list:
        return [SimpleNamespace(floor=n) for n in self.numbers]

    async def compare(self, **given: object) -> dict:
        self.asked.append(given)
        worth = {"floor 0": 22.05, "floor 1": 21.9, "floor 2": 22.13}
        sides = [{"latest": worth.get(s["place"], 20.0)} for s in given["sides"]]
        return {"status": "ok", "statistic": "latest", "sides": sides}


def _compared(tools: _Sides, *places: str) -> object:
    given = {"quantity": "temperature", "sides": [{"place": p} for p in places]}
    return asyncio.run(upstairs.read(tools, "compare", given))


def test_upstairs_against_downstairs_is_every_floor_above_against_the_ground_floor() -> None:
    tools = _Sides(0, 1, 2)
    got = _compared(tools, "upstairs", "downstairs")
    assert [s["place"] for s in tools.asked[0]["sides"]] == ["floor 1", "floor 2", "floor 0"]
    assert tools.asked[0]["quantity"] == "temperature" and "ground floor" in got["read_as"]
    assert got["higher_than_downstairs"] == {"floor 2": 0.08}
    assert got["lower_than_downstairs"] == {"floor 1": -0.15}


def test_other_comparisons_are_left_as_they_are() -> None:
    tools = _Sides(0, 1, 2)
    assert _compared(tools, "floor 1", "Room 2.01") is None and not tools.asked


def test_a_tall_building_is_not_cut_to_the_first_six_floors() -> None:
    tools = _Sides(*range(12))
    got = _compared(tools, "upstairs", "downstairs")
    assert got["status"] == "bad_arguments" and "11 floors" in got["error"] and not tools.asked


# ---------------------------------------------------------------- a room for a later day
def test_a_reading_of_now_is_an_order_and_no_limit_for_a_later_day() -> None:
    assert tb._without_a_limit({"quantity": "noise", "below": 30}) == {
        "quantity": "noise",
        "best": "lowest",
    }
    assert tb._without_a_limit({"quantity": "temperature", "above": 20})["best"] == "highest"


# --------------------------------------------------------------------- a check that fails
def test_a_result_with_numbers_for_keys_is_read() -> None:
    steps = [{"tool": "read_over_time", "result": {"by_hour": {0: 1.5, 1: 2.0}}}]
    assert functions_here.told_as_done("It was 1.5 at midnight.", steps) == ""


def test_a_check_that_fails_does_not_cost_the_answer() -> None:
    def broken(text: str, steps: Any) -> str:
        raise AttributeError("no such thing")

    before = loop._CHECKS_FAILED["AttributeError"]
    assert loop._checked(broken, "an answer", []) == ""
    assert loop._CHECKS_FAILED["AttributeError"] == before + 1
    assert loop._checked(lambda text, steps: "a figure is wrong", "x", []) == "a figure is wrong"
