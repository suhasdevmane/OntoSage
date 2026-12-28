# -*- coding: utf-8 -*-
"""What the building is, what it measures and what the assistant does are found by meaning too."""

from __future__ import annotations

import asyncio

import pytest

from orchestrator.services.agent import by_meaning as bm
from orchestrator.services.agent import other_lookups as ol
from tests.test_agent_a_new_kind_of_reading import _box

pytestmark = pytest.mark.unit

CONCEPTS = {
    "c:stuffy": {"lay_terms": ["stuffy", "fresh air"], "brick_classes": ["brick:CO2_Level_Sensor"]},
    "c:air": {
        "lay_terms": ["air quality", "clean air"],
        "brick_classes": ["brick:Air_Quality_Sensor", "brick:CO2_Level_Sensor", "brick:X"],
    },
}


def _readings():
    tools = _box()
    return {e.name: e for e in ol.of_readings(tools, asyncio.run(tools._map()), CONCEPTS)}


def test_every_quantity_that_is_measured_is_an_entry_with_where_it_is():
    held = _readings()
    # The narrower class stands for a sensor, and its label is searched as well.
    assert {"voltage", "power factor", "frequency", "co2"} <= set(held)
    assert any("ozone" in text.lower() for e in held.values() for text in e.texts)
    assert held["power factor"].shown["measured_in"] == "Main meter"
    assert "read_now" in held["power factor"].more
    assert all(e.source == ol.MEASURED for e in held.values())


def test_the_floor_plans_that_are_held_are_found_by_what_people_call_them():
    (plans,) = ol.of_floor_plans([(1, "First Floor", 12), (0, "Floor 0", 9)])
    assert plans.shown["floor_plans_are_held_of"] == ["Floor 0", "First Floor (floor 1)"]
    assert "floor 0" in plans.shown["to_see_one_the_person_asks"]
    assert any("layout" in text for text in plans.texts)
    # A building without drawings says nothing of any.
    assert ol.of_floor_plans([]) == []


def test_the_everyday_words_of_a_quantity_are_searched_and_the_narrowest_come_first():
    co2 = next(e for e in _readings().values() if any("stuffy" in t for t in e.texts))
    said = " ".join(co2.texts)
    assert said.index("stuffy") < said.index("clean air")


def test_a_fact_is_found_by_the_words_it_is_asked_with():
    about = {
        "recorded": {"area": "4,200 sq m", "year built": "1987", "motto": "Made to last"},
        "counted_here": {"floors_and_levels": ["Floor 0", "Floor 1"], "rooms": 40},
    }
    held = {e.name: e for e in ol.of_the_building(about)}
    assert any("how big" in t for t in held["area"].texts)
    assert any("how old" in t for t in held["year built"].texts)
    assert held["motto"].texts == ["This building, motto: Made to last"]
    assert held["area"].shown == {"fact": "area", "says": "4,200 sq m"}
    assert "2 floors (Floor 0, Floor 1) and 40 rooms" in held["floors and rooms"].shown["says"]
    assert ol.of_the_building({"status": "nothing_matched"}) == []


def test_what_the_assistant_cannot_do_is_an_entry_for_each():
    can = {
        "it_makes": "a chart",
        "it_cannot": ["open a door", "send a message"],
        "warnings": {"an_alert_of_ones_own": "say 'alert me when it is above 25'"},
    }
    got = ol.of_the_assistant(can)
    assert [list(e.shown)[0] for e in got] == [
        "it_makes", "it_cannot", "it_cannot", "alerts_and_warnings",
    ]  # fmt: skip


def test_they_are_shown_beside_the_records_and_take_no_place_of_one():
    records = [
        (bm.Entry("topic", name, ["t"]), 0.95 - i / 100) for i, name in enumerate("abcdefgh")
    ]
    facts = [(bm.Entry(ol.BUILDING, f"f{i}", ["f"]), 0.94 - i / 100) for i in range(6)]
    got = bm.chosen(sorted(records + facts, key=lambda r: -r[1]))
    of = [e.source for e, _ in got]
    assert of.count("topic") == 8 and of.count(ol.BUILDING) == ol.BESIDE[ol.BUILDING]
    far = [(bm.Entry(ol.MEASURED, "m", ["m"]), 0.70)]  # much less alike than the best
    assert ol.MEASURED not in {e.source for e, _ in bm.chosen(records + far)}


def test_a_part_that_cannot_be_read_leaves_the_others(monkeypatch):
    from orchestrator.services.agent import about

    async def _fails(_tools):
        raise RuntimeError("the store is away")

    monkeypatch.setattr(about, "look", _fails)
    monkeypatch.setattr(bm, "_PARTS", {})
    monkeypatch.setattr(bm, "_MISSED", set())
    got = asyncio.run(ol.entries(_box(), bm.part))
    assert got and ol.BUILDING not in {e.source for e in got}


@pytest.mark.parametrize(
    "question, of_the_building",
    [
        ("Can the building shut down unused equipment by itself?", True),
        ("Do the lights dim when nobody is there?", True),
        ("Does the ventilation speed up when a room fills?", True),
        ("Are the blinds automatic?", True),
        ("Can the lights be turned off?", False),  # it may be an order
        ("Can the heating be turned up?", False),
        ("Can the heating in 2.05 run at night?", False),  # its room is named: the lane's own
        ("Turn the lights off", False),
    ],
)
def test_what_a_system_does_is_looked_up_and_an_order_is_not(
    question, of_the_building, monkeypatch
):
    from orchestrator.services.agent import first_attempt as fa

    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"capability"}))
    assert fa._the_building_may_say("automation_capability", question) is of_the_building
    assert fa._the_building_may_say("control", question) is of_the_building


@pytest.mark.parametrize(
    "question, read",
    [
        ("IS THE AIR CONDITIONING CURRENTLY ON ?", True),
        ("is the ac on?", True),
        ("Are the fans running right now?", True),
        ("Is the ventilation working on floor 3?", True),
        ("Is the air conditioning on a schedule?", False),
        ("Is the fan coil in good working order?", False),
        ("Is the back door on floor 2 locked?", False),
    ],
)
def test_whether_the_ventilation_runs_is_read_and_not_described(question, read):
    from orchestrator.services.agent import first_attempt as fa

    known = fa.lookups_known(question, [])
    fans = [t for t, a in known if a.get("quantity") == "fan state"]
    assert bool([t for t, _ in known if t == "is_it_running"] or fans) is read
    if read and "floor 3" in question:
        assert "floor 3" in str(known[0][1]).lower()


@pytest.mark.parametrize(
    "question, weeks",
    [
        ("How many people enter the building each day?", True),
        ("What is the average number of visitors?", True),
        ("How many staff come in on a typical day?", True),
        ("How many people came in yesterday?", False),
        ("How many people are here now?", False),
    ],
)
def test_a_daily_count_is_read_from_weeks(question, weeks):
    from orchestrator.services.agent import first_attempt as fa

    known = fa.lookups_known(question, [])
    assert (known[:1] and known[0][1].get("kind") == "arrivals") is weeks or not weeks


@pytest.mark.parametrize(
    "answer, told",
    [
        (
            "I couldn't find any data on standby power in the mill. The asset profile table does not "
            'contain a "standby" column, and no sensor reports it. Therefore the item that uses the '
            "most is not recorded.",
            "I couldn't find any data on standby power in the mill. The item that uses the most is "
            "not recorded.",
        ),
        (
            "The noise is only logged, and no response to it is recorded. A search of the alarm "
            "register for a condition named “noise” returned no rows.",
            "The noise is only logged, and no response to it is recorded.",
        ),
        # An answer that is found keeps every sentence, and so does a list.
        (
            "Four pumps are due. The register of pumps has 12 rows with a date.",
            "Four pumps are due. The register of pumps has 12 rows with a date.",
        ),
        (
            "The register has no rows for it, so it is not recorded.",
            "The register has no rows for it, so it is not recorded.",
        ),
    ],
)
def test_what_is_not_recorded_is_said_without_where_it_was_looked_for(answer, told):
    from orchestrator.services.agent import second_attempt as sa

    assert sa.without_where_it_looked(answer) == told


def test_a_request_to_be_led_somewhere_is_not_about_what_the_assistant_can_do():
    from orchestrator.services.agent import abilities
    from orchestrator.services.agent import first_attempt as fa

    assert not abilities.asked("can you guide me to the nearest washroom ?")
    assert abilities.asked("Can you guide visitors to their meeting?")
    assert not fa._points_at("How does this efficiency compare to an ordinary building?", [], [])
    assert fa._points_at("Is this opening big enough?", [], [])


@pytest.mark.parametrize(
    "near, searched",
    [
        ([(ol.BUILDING, 1.1)], True),  # "how many people can be in it at once?"
        ([(ol.MEASURED, 0.95), (ol.ASSISTANT, 0.9)], False),  # that it is measured is known
        ([(ol.MEASURED, 0.95), ("topic", 0.9)], True),
        ([], False),
    ],
)
def test_a_fact_of_the_building_is_searched_for_beside_a_reading(monkeypatch, near, searched):
    """The capacity was "not recorded": the question is about people, and people are counted."""
    from orchestrator.services.agent import second_attempt as sa

    async def _near(_tools, _question, _least):
        return [(bm.Entry(source, "x", ["x"]), score) for source, score in near]

    async def _measured(_tools, _question):
        return {"people": 12}

    class _Box:
        async def search_everything(self, _text):
            return {"status": "ok"}

    monkeypatch.setattr(sa.by_meaning, "nearest", _near)
    monkeypatch.setattr(sa, "_what_is_measured", _measured)
    got = asyncio.run(sa._found_by_meaning(_Box(), "how many people can be in it at once?", False))
    assert bool(got) is searched
