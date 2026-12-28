""" "How much of the building is recorded?" took 96 s and named 89 of some 4,000 sensors.

The model asked ``what_is_measured`` about "all". No quantity is called that, so the matcher of
everyday words was asked which concept it means, answered with about eighty, and each was confirmed
by a model call of its own, one after the other (28 December 2026).
"""

import asyncio
from datetime import datetime

import pytest

from orchestrator.services import semantic_concept_match as matcher
from orchestrator.services.agent import measured

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "said",
    ["all", "everything", "", "all sensors", "all quantities", "the building", "any data"]
    + ["all of the sensors", "sensors", "the building's sensors", "*"],
)
def test_everything_is_no_one_quantity(said):
    assert measured._EVERYTHING_RE.match(said)


@pytest.mark.parametrize(
    "said", ["air quality", "all CO2 sensors", "rainfall", "water", "room 5.01", "data centre"]
)
def test_a_named_quantity_or_place_is_kept(said):
    assert not measured._EVERYTHING_RE.match(said)


def _concepts(n):
    return {
        f"c{i}": {"brick_classes": [f"Class_{i}_Sensor"], "description": f"concept {i}"}
        for i in range(n)
    }


def _with(monkeypatch, reply):
    asked = []

    class Client:
        async def generate(self, prompt, **_kw):
            asked.append(prompt)
            return reply if "CONCEPTS THIS BUILDING" in prompt else "YES"

    async def readable():
        return None

    monkeypatch.setattr(matcher, "_client", lambda: Client())
    monkeypatch.setattr(matcher, "_task_type", lambda: None)
    monkeypatch.setattr(matcher, "readable_classes", readable)
    monkeypatch.setattr(matcher, "enabled", lambda: True)
    monkeypatch.setattr(
        matcher,
        "build_candidates",
        lambda m, **_kw: [
            {"id": k, "brick_classes": v["brick_classes"], "lay_terms": []} for k, v in m.items()
        ],
    )
    monkeypatch.setattr(matcher, "render_menu", lambda c: "menu")
    return asked


def test_a_word_that_fits_everything_fits_nothing_and_costs_one_call(monkeypatch):
    asked = _with(monkeypatch, ",".join(f"c{i}" for i in range(20)) + "|it means all of them")
    got = asyncio.run(matcher.match("all", _concepts(20)))
    assert not got.matched and got.concept_ids in ([], None, ())
    assert len(asked) == 1


def test_a_question_that_names_two_conditions_keeps_both(monkeypatch):
    asked = _with(monkeypatch, "c1,c2|warm and stuffy")
    got = asyncio.run(matcher.match("warm and stuffy", _concepts(20)))
    assert got.matched and list(got.concept_ids) == ["c1", "c2"]
    assert len(asked) == 3


class _Point:
    def __init__(self, n):
        self.store, self.uuid = "db", f"u{n}"


class _Tools:
    def __init__(self, wait=0.0):
        self.asked, self.wait = 0, wait
        self._reader = self

    async def beside(self, _point, _a, _b):
        self.asked += 1
        await asyncio.sleep(self.wait)
        return None, datetime(2025, 1, 1)

    @staticmethod
    def _to_local(at):
        return at.isoformat(" ")


def test_the_first_day_of_a_whole_building_is_looked_up_only_when_asked_for():
    measured.forget()
    tools, each = _Tools(), [[_Point(n)] for n in range(30)]
    got, late = asyncio.run(measured._firsts(tools, each, asked=False))
    assert got == [""] * 30 and not late and tools.asked == 0
    got, late = asyncio.run(measured._firsts(tools, each, asked=True))
    assert got == ["2025-01-01"] * 30 and not late and tools.asked == 30
    # What is known by now is given, asked for or not.
    got, _late = asyncio.run(measured._firsts(tools, each, asked=False))
    assert got == ["2025-01-01"] * 30 and tools.asked == 30
    measured.forget()


def test_the_search_for_first_days_ends_in_time(monkeypatch):
    measured.forget()
    monkeypatch.setattr(measured, "_LOOK_FOR_S", 0.05)
    got, late = asyncio.run(measured._firsts(_Tools(wait=5), [[_Point(1)], [_Point(2)]], True))
    assert got == ["", ""] and late
    measured.forget()
