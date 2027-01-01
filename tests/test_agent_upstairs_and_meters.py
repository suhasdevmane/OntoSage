# -*- coding: utf-8 -*-
""" "And upstairs?" is several floors; a period of power is what the meter counted; whom to ring."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import first_attempt, question_notes
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import upstairs

pytestmark = pytest.mark.unit


class Tools:
    """Five floors, of which the third sends nothing."""

    def __init__(self, floors=(0, 1, 2, 3, 4)) -> None:
        self.asked: List[Dict[str, Any]] = []
        self._floors = [SimpleNamespace(floor=n) for n in floors]

    async def _map(self) -> Any:
        return SimpleNamespace(floors=lambda: self._floors)

    async def _several(self, name: str, given: Dict[str, Any]) -> None:
        return None

    async def read_now(self, place: str, quantity: str) -> Dict[str, Any]:
        self.asked.append({"place": place, "quantity": quantity})
        if place == "floor 3":
            return {"status": "no_rows_in_window", "note": "nothing was sent"}
        return {
            "status": "ok",
            "place": place,
            "quantity": quantity,
            "newest": 4.5,
            "_series": ["x"],
        }


def test_upstairs_is_every_floor_above_the_ground() -> None:
    """Floors 1 and 2 of five were read, and floors 3 and 4 were said to have no meter."""
    tools = Tools()
    got = asyncio.run(
        upstairs.read(tools, "read_now", {"place": "upstairs", "quantity": "electric power"})
    )
    assert [a["place"] for a in tools.asked] == ["floor 1", "floor 2", "floor 3", "floor 4"]
    assert got["status"] == "ok" and len(got["each_floor"]) == 4 and got["_series"] == ["x"]
    assert got["each_floor"][2] == {
        "place": "floor 3",
        "status": "no_rows_in_window",
        "note": "nothing was sent",
    }


def test_a_building_that_counts_from_one_has_its_upstairs_from_two() -> None:
    assert asyncio.run(upstairs.floors(Tools((1, 2, 3)))) == [2, 3]


@pytest.mark.parametrize(
    "place, is_it",
    [
        ("upstairs", True),
        ("the upper floors", True),
        ("floors above ground", True),
        ("upstairs rooms", True),
        ("upstairs offices", False),
        ("floor 2", False),
        ("the upstairs kitchen on floor 2", False),
        ("the building", False),
    ],
)
def test_what_is_upstairs(place: str, is_it: bool) -> None:
    assert bool(upstairs.ABOVE_RE.match(place)) is is_it


def test_a_lookup_that_gives_a_list_is_told_which_floors_are_meant() -> None:
    given = {"kind": "booking", "place": "upstairs", "start": "x", "end": "y"}
    got = asyncio.run(upstairs.read(Tools(), "query_events", given))
    assert got["status"] == "bad_arguments" and "floor 1, floor 2, floor 3, floor 4" in got["error"]
    assert (
        asyncio.run(upstairs.read(Tools(), "query_events", {**given, "place": "floor 2"})) is None
    )


def _step(place: str, **result: Any) -> Dict[str, Any]:
    return {
        "tool": "read_now",
        "status": "ok",
        "arguments": {"place": place, "quantity": "electric power"},
        "result": {"status": "ok", "place": place, **result},
    }


@pytest.mark.parametrize(
    "answer, unread",
    [
        ("No sensor or meter readings are available for floors 3 or 4.", "floor 3"),
        ("There is no reading for floor 2 at the moment.", ""),
        ("Floors 1 to 2 have no sensor for it.", ""),
        ("Floor 4 uses the most of them.", ""),
    ],
)
def test_a_floor_nobody_looked_at_is_not_said_to_have_no_reading(answer: str, unread: str) -> None:
    steps = [_step("floor 1", newest=4.6), _step("floor 2", newest=4.2)]
    assert sa.absence_not_looked_for(steps, answer) == unread


def test_litres_counted_are_not_litres_a_minute() -> None:
    """A meter of the chiller's loop, 321 L in five minutes, was told as 321 L a minute."""
    steps = [_step("Floor 5", unit="L", value=321.0)]
    said = "The sensor on Floor 5 reads 321 L min\u207b\u00b9 at 15:18."
    assert sa.in_the_unit_read(said, steps) == "The sensor on Floor 5 reads 321 L at 15:18."
    assert sa.in_the_unit_read("It is 321 litres per minute.", steps) == "It is 321 litres."
    flow = [_step("the building", unit="L/min", value=30.9)]
    assert sa.in_the_unit_read("It is 30.9 L/min.", flow) == "It is 30.9 L/min."
    assert (
        sa.in_the_unit_read("It is 30.9 L min\u207b\u00b9.", steps)
        == "It is 30.9 L min\u207b\u00b9."
    )


def _point(*classes: str) -> Any:
    return SimpleNamespace(classes=classes, text="", iri="#" + classes[0], store="s")


def test_the_loop_of_a_chiller_is_left_out_beside_a_water_meter() -> None:
    book = SimpleNamespace(quantities=[], quantities_of=lambda p: frozenset())
    chosen = [
        SimpleNamespace(point=_point("Chilled_Water_Meter", "Water_Meter")),
        SimpleNamespace(point=_point("Water_Meter")),
    ]
    assert cat.Catalogue._only_this(book, chosen) == chosen[1:]
    assert cat.Catalogue._only_this(book, chosen[:1]) == chosen[:1]  # asked for by its name
    warm = [chosen[0], SimpleNamespace(point=_point("Water_Temperature_Sensor"))]
    assert cat.Catalogue._only_this(book, warm) == warm


@pytest.mark.parametrize("average, meter", [(18.0, True), (90.0, False)])
def test_a_period_of_power_is_what_the_meter_counted(monkeypatch, average, meter) -> None:
    """3,025 kWh was told for a week in which the meters had counted 16,145."""
    from datetime import datetime

    box = tb.Toolbox(
        sparql=None, reader=None, namespace="http://e/b#", building_id="bx", tz="Europe/London",
        now=lambda: datetime(2026, 12, 30, 15, 0),
    )  # fmt: skip

    async def place(_name):
        return None, SimpleNamespace(main=SimpleNamespace(kind="building")), None

    async def measure(_place, quantity, *_a):
        assert quantity == "energy"
        floors = [{"floor": "Floor 0", "total": 2540.54}]
        detail = {"total": 16145.24, "total_unit": "kWh", "floors": floors, "_series": ["energy"]}
        return tb._Read(tb.OK, "the building", quantity, "kWh", 1.0, detail)

    monkeypatch.setattr(box, "_place", place)
    monkeypatch.setattr(box, "_measure", measure)
    week = (datetime(2026, 12, 21), datetime(2026, 12, 28))
    read = {"status": "ok", "unit": "kW", "average": average, "total": 3025.08, "total_unit": "kWh"}
    got = asyncio.run(box._by_the_meter_then(dict(read), "the building", week))
    if not meter:
        assert got == read
        return
    # One total, one average of it, and a floor's kWh by that name: the sensors stand apart.
    assert (got["total"], got["average"], got["unit"]) == (16145.24, 96.1, "kW")
    assert got["floors"] == [{"floor": "Floor 0", "total_kwh": 2540.54, "average_kw": 15.12}]
    part = got["power_sensors_of_a_part_of_it"]
    assert part["average"] == average and "total" not in part


@pytest.mark.parametrize(
    "asked, danger",
    [
        ("Who do I ask about the coffee machine?", False),
        ("Who should I contact about the HVAC schedule?", False),
        ("Who do I call about a gas smell?", True),
        ("Who do I ask about the safety issues on the upper floors?", True),
    ],
)
def test_the_emergency_services_are_named_where_there_may_be_a_danger(asked, danger) -> None:
    said = first_attempt._whom_to_ring(asked)
    assert ("emergency services" in said) is danger and "log a fault for it" in said
    assert "{" not in said


@pytest.mark.parametrize(
    "question, told",
    [
        ("How AC cools the room", True),
        ("how does the air conditioning work here?", True),
        ("How is the building cooled?", True),
        ("How much did the chiller use last week?", False),
        ("How cool is room 2.01?", False),
    ],
)
def test_how_cooling_works_is_told_right(question: str, told: bool) -> None:
    """The cooling tower was said to cool the chilled water further."""
    assert ("cooling tower" in question_notes.cautions(question)) is told


@pytest.mark.parametrize(
    "question, looked",
    [
        ("Do I have any water leaks?", True),
        ("Are there any leaks and where are they?", True),
        ("How do I report a leak?", False),
        ("Who do we tell if there is a leak?", False),
    ],
)
def test_a_leak_to_report_is_not_a_leak_to_look_for(question: str, looked: bool) -> None:
    known = first_attempt.lookups_known(question, [])
    assert (("what_is_wrong_now", {"about": "leak, flood"}) in known) is looked


def test_a_field_is_said_in_words_and_an_address_stays_as_it_is() -> None:
    said = "The `responsibleRole` is the estates team; see https://a.example/openDays and floorPlan.pdf."
    assert sa.in_plain_words(said, []) == (
        "The responsible role is the estates team; see https://a.example/openDays and floorPlan.pdf."
    )


def test_its_filters_point_back() -> None:
    """The pattern had been replaced by another of the same name further down the file."""
    assert first_attempt._POINTS_BACK_RE.search("its filters")
    assert not first_attempt._POINTS_BACK_RE.search("one filter")


@pytest.mark.parametrize(
    "answer, picks",
    [
        ("The safest exit route is the **Evacuation route, Level 1 refuge (RTE-013)**.", True),
        ("The quickest way out would be the north stairs.", True),
        ("The safest exit is the nearest one that is clear of smoke.", False),
        ("No record says which exit is the safest.", False),
        ("The best route to the library is by the lift.", False),
    ],
)
def test_no_way_out_is_called_the_safest(answer: str, picks: bool) -> None:
    """One refuge route was given as the safest to somebody who had not said where they were."""
    steps = [_step("Floor 1", routes=["Level 1 refuge"])]
    assert bool(sa.names_the_safest_way_out(answer, steps)) is picks
    ranked = [_step("Floor 1", note="The north stairs are the safest way out")]
    assert not sa.names_the_safest_way_out(answer, ranked)


@pytest.mark.parametrize(
    "question, general",
    [
        ("What are the primary indoor sources of VOCs?", True),
        ("What are the main causes of condensation?", True),
        ("What are the main sources of energy use?", False),
        ("What are the common causes of lift faults?", False),
        ("What are the main sources of noise on floor 2?", False),
    ],
)
def test_a_general_list_is_not_told_as_the_buildings_records(question: str, general: bool) -> None:
    """A cleaning store and a note on scents were told as the building's record of all sources."""
    found = {
        "ran": True,
        "accepted": True,
        "text": "The building's records identify the main sources as follows.",
        "kind": {"kind": "answered"},
    }
    left = first_attempt._left_to_general_knowledge(question, found, "capability")
    assert bool(left.get(first_attempt.IN_GENERAL)) is general


def test_what_is_done_about_the_standby_load_is_looked_up() -> None:
    from datetime import datetime

    from orchestrator.services.agent import by_hour

    now = datetime(2026, 12, 30, 15, 0)
    tools = [t for t, _ in by_hour.lookups("How do you manage standby load?", "the building", now)]
    assert tools == ["what_is_usual", "search_everything"]
    assert "which it has not" in by_hour.context("How do you manage standby load?", now)
    tools = [t for t, _ in by_hour.lookups("What is our standby load?", "the building", now)]
    assert tools == ["what_is_usual"]


@pytest.mark.parametrize(
    "question, answer, left",
    [
        (
            "Is the building safe to occupy?",
            "The building is not safe to occupy because two doors have open defects:\n"
            "- West corridor door: does not close",
            "- West corridor door: does not close",
        ),
        (
            "Is the upstairs area safe to occupy right now?",
            "Yes, the upstairs area is safe to occupy. Two alarms are open on floor 3.",
            "Two alarms are open on floor 3.",
        ),
    ],
)
def test_a_verdict_on_safety_that_was_kept_is_taken_out(
    question: str, answer: str, left: str
) -> None:
    """A draft is sent back once, and that had gone on another fault of it."""
    assert sa.calls_it_safe_or_not(question, answer)
    told = sa.without_its_own_verdict(question, answer)
    assert not sa.calls_it_safe_or_not(question, told)
    assert "I cannot tell you whether it is safe" in told and left in told


def test_an_answer_without_a_verdict_stays_as_it_is() -> None:
    plain = "Two doors have open defects.\n\nWhoever is responsible for safety decides that."
    assert sa.without_its_own_verdict("Is the building safe to occupy?", plain) == plain
    warm = "Yes, the water is safe to drink: it was tested on 3 December."
    assert sa.without_its_own_verdict("Is the water safe to drink?", warm) == warm


def test_and_upstairs_after_is_it_safe_is_not_a_hazard_to_file(monkeypatch) -> None:
    from shared.config import settings

    monkeypatch.setattr(settings, "AGENT_FIRST_ENABLED", True)
    monkeypatch.setattr(settings, "AGENT_FIRST_LANES", "sensor_data")
    written_out = {"coref_rewrite": {"rewritten": "Is the upstairs area safe to occupy right now?"}}
    lane = "safety_report"
    assert first_attempt.wanted(lane, lane, "and upstairs?", written_out)[0]
    # Somebody who tells of a hazard is still taken down.
    told = {"coref_rewrite": {"rewritten": "There is a loose cable upstairs by the stairs."}}
    assert not first_attempt.wanted(lane, lane, "it is upstairs", told)[0]


@pytest.mark.parametrize(
    "question, asked",
    [
        ("Is the upstairs area safe to occupy right now?", True),
        ("Is upstairs safe?", True),
        ("Are the upstairs offices safe?", True),
        ("Is the upstairs water safe to drink?", False),
    ],
)
def test_is_it_safe_upstairs(question: str, asked: bool) -> None:
    assert bool(first_attempt._IS_IT_SAFE_HERE_RE.search(question)) is asked


@pytest.mark.parametrize(
    "question, answer, verdict",
    [
        ("Is it safe to occupy?", "The building is not currently safe to occupy.", True),
        ("Is it safe to occupy?", "It is still not safe to enter.", True),
        (
            "Why is that?",
            "Several problems make the upstairs area (Floor 3) unsafe to occupy.",
            True,
        ),
        ("Why is that?", "A room is safe to enter only after the purge has run.", False),
        ("Is it safe to occupy?", "No record says whether the building is safe to occupy.", False),
        ("What is the tap for?", "The water is safe to use for washing.", False),
    ],
)
def test_a_verdict_on_safety_is_known_in_any_order_of_its_words(
    question: str, answer: str, verdict: bool
) -> None:
    assert bool(sa.calls_it_safe_or_not(question, answer)) is verdict


@pytest.mark.parametrize(
    "answer, wrong",
    [
        (
            "The flow is 27.1 L/min. No documented limit or recommended range is recorded for this "
            "quantity, so the flow is within normal operating conditions.",
            True,
        ),
        ("No limit is recorded for it, which suggests the pressure is fine.", True),
        ("The flow is 27.1 L/min. No limit is recorded for this quantity.", False),
        ("It is within the recommended range, so the room is fine.", False),
        ("No limit was passed, so nothing was sent.", False),
    ],
)
def test_no_limit_is_no_reason_to_call_a_reading_normal(answer: str, wrong: bool) -> None:
    assert bool(sa.fine_for_want_of_a_limit(answer)) is wrong


@pytest.mark.parametrize(
    "question, about",
    [
        ("IS WATER SUPPLY OKAY ?", "WATER SUPPLY"),
        ("Is the water supply okay upstairs?", "water supply upstairs"),
        ("Are the lifts all right?", "lifts"),
        ("Is the temperature okay?", ""),
        ("Is the air quality fine on floor 2?", ""),
        ("Is it okay to bring a dog?", ""),
        ("Is the kitchen okay for a party?", ""),
        ("Is everything okay?", ""),
    ],
)
def test_whether_a_thing_is_all_right_is_looked_up_in_what_is_wrong(
    question: str, about: str
) -> None:
    looked = dict(first_attempt._of_leaks_ideals_and_control(question))
    assert looked.get("what_is_wrong_now", {}).get("about", "") == about


def test_is_it_safe_upstairs_reads_what_is_wrong_upstairs() -> None:
    def about(question: str) -> List[Any]:
        found = first_attempt._of_leaks_ideals_and_control(question)
        return [a.get("about") for t, a in found if t == "what_is_wrong_now"]

    assert about("Is the upstairs area safe to occupy right now?") == ["fire", "upstairs"]
    assert about("Is floor 3 safe?") == ["fire", "floor 3"]
    assert about("Is this building safe to occupy?") == ["fire", None]


def test_one_floor_taken_for_upstairs_is_widened_once() -> None:
    """ "Is the water supply okay upstairs?" was read on floor 1 of five."""
    box = SimpleNamespace(in_full="Is the water flow okay upstairs?", question="and upstairs?")
    one = {"place": "Floor 1", "quantity": "water flow"}
    assert upstairs.widened(box, "read_now", one)["place"] == "upstairs"
    assert upstairs.widened(box, "read_now", {**one, "place": "floor 2"})["place"] == "floor 2"
    # Another quantity is another reading; a room, and a floor that was named, stay as they are.
    assert upstairs.widened(box, "read_now", {**one, "quantity": "power"})["place"] == "upstairs"
    assert upstairs.widened(box, "read_now", {"place": "Room 1.04"}) == {"place": "Room 1.04"}
    named = SimpleNamespace(in_full="Is it warmer upstairs than on floor 1?", question="")
    assert upstairs.widened(named, "read_now", one) == one


def test_the_reason_of_something_upstairs_is_read_for_the_building() -> None:
    class Box:
        async def _map(self) -> Any:
            return SimpleNamespace(floors=lambda: [SimpleNamespace(floor=n) for n in (0, 1, 2)])

        async def what_else_changed(self, place: str, quantity: str) -> Dict[str, Any]:
            return {"status": "ok", "place": place, "asked_of": quantity}

    given = {"place": "upstairs", "quantity": "electricity"}
    got = asyncio.run(upstairs.read(Box(), "what_else_changed", given))
    assert got["place"] == "the building" and "of which these floors" in got["read_as"]


@pytest.mark.parametrize(
    "here, place, said, each",
    [
        ((0, 1, 2, 3), "upstairs", "floors 1 to 3", ["floor 1", "floor 2", "floor 3"]),
        ((0, 1, 2), "the upper floors", "floors 1 and 2", ["floor 1", "floor 2"]),
        ((0, 1), "upstairs", "floor 1", ["floor 1"]),
        ((1, 2, 4, 5), "upstairs", "floors 2, 4 and 5", ["floor 2", "floor 4", "floor 5"]),
        ((0, 1, 2), "downstairs", "the ground floor, floor 0", ["floor 0"]),
    ],
)
def test_an_alert_is_told_which_floors_upstairs_is(here, place, said, each) -> None:
    assert asyncio.run(upstairs.as_floors(Tools(floors=here), place)) == (said, each)


@pytest.mark.parametrize("place", ["", "Room 2.01", "the building", "floor 2"])
def test_a_place_with_a_name_of_its_own_is_not_several_floors(place) -> None:
    assert asyncio.run(upstairs.as_floors(Tools(), place)) is None
