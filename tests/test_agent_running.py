# -*- coding: utf-8 -*-
"""Whether a machine runs, and what is wrong with a kind of thing (28 December 2026)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import alike, by_meaning, issues, running, suitable, wrong_now

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "question, what",
    [
        ("Is the boiler active?", "boiler"),
        ("are the chillers running right now", "chillers"),
        ("Is the heat pump on?", "heat pump"),
        ("Are the fans on floor 3 running?", "fans floor 3"),
        ("Are the fans running on floor 3?", "fans floor 3"),
        ("Is the ventilation working on the top floor?", "ventilation top floor"),
        ("Is the HVAC system working properly?", "HVAC"),
    ],
)
def test_a_machine_asked_after_is_looked_up(question: str, what: str) -> None:
    assert running.asked(question) == what
    assert running.lookups(question)[0] == ("is_it_running", {"what": what})


@pytest.mark.parametrize(
    "question",
    [
        "Is the boiler running efficiently?",
        "Is the ventilation on at night?",
        "Is the heating on a schedule based on occupancy?",
        "Is the ventilation working in 2.01?",
        "Why is the boiler on?",
        "Is there a boiler?",
        "Is the lecture theatre in use?",
        "",
    ],
)
def test_another_question_about_a_machine_is_left_alone(question: str) -> None:
    assert running.asked(question) == ""


def test_whether_it_works_also_asks_for_its_faults() -> None:
    assert [t for t, _ in running.lookups("Is the boiler working?")] == [
        "is_it_running",
        "what_is_wrong_now",
    ]
    assert [t for t, _ in running.lookups("Is the boiler on?")] == ["is_it_running"]


@pytest.mark.parametrize(
    "machine, read, now, words",
    [
        ("AHU-3", [("fan state", 0.0)], "not running", "status"),
        ("AHU-3", [("fan state", 1.0), ("power", 0.0)], "running", "status"),
        ("Gas Boiler 1", [("entering water", 55.0), ("leaving water", 69.1)], "running", "warmer"),
        ("Gas Boiler 1", [("entering water", 20.0), ("leaving water", 20.3)], "not running", "no"),
        ("Chiller 1", [("entering water", 12.0), ("leaving water", 6.0)], "running", "colder"),
        ("Chiller 1", [("entering water", 6.0), ("leaving water", 12.0)], "", "not what"),
        ("Heat pump", [("electric power", 4.2)], "running", "4.2 kW"),
        ("Pump 2", [("water flow", 0.0)], "not running", "flow"),
        ("Pump 2", [("humidity", 40.0)], "", ""),
        ("AHU01", [("Supply Air Pressure Pa", 371.9)], "running", "pressure"),
        ("AHU01", [("Supply Air Pressure Pa", 0.4)], "not running", "pressure"),
        ("AHU01", [("Discharge Air Static Pressure inH2O", 1.5)], "running", "pressure"),
    ],
)
def test_what_a_machine_does_says_whether_it_runs(machine, read, now, words) -> None:
    said, shown = running.verdict(machine, read)
    assert said == now and words in shown


def _tools(at: datetime, newest, places, points):
    async def _map():
        return SimpleNamespace(
            resolve=lambda words: SimpleNamespace(status="nothing", main=None, candidates=[]),
            places={p.iri: p for p in places},
            silent={},
            attached={},
            points={p.iri: p for p in points},
            points_of=lambda match: [(p, None) for p in points if p.of == match.main.iri],
            quantities_of=lambda point: {point.quantity},
        )

    async def read(points, start, end):
        return {p.uuid: newest[p.uuid] for p in points if p.uuid in newest}, {}

    return SimpleNamespace(
        _map=_map,
        _now=lambda: at,
        _reader=SimpleNamespace(newest=read),
        _to_local=lambda t: t.strftime("%Y-%m-%d %H:%M"),
    )


def _place(iri: str, label: str, kind: str = "Boiler", floor: int = 6):
    return SimpleNamespace(
        iri=iri, label=label, said=label, types=[kind], kind="equipment", floor=floor
    )


def _point(uuid: str, of: str, quantity: str):
    return SimpleNamespace(
        iri=uuid, uuid=uuid, of=of, quantity=quantity, label=f"{uuid} {quantity}", classes=[]
    )


def _look(newest, what="boilers", age=timedelta(minutes=10)):
    at = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)
    places = [_place("b1", "Gas Boiler 1"), _place("b2", "Gas Boiler 2")]
    points = [
        _point("in1", "b1", "entering water temperature"),
        _point("out1", "b1", "leaving water temperature"),
    ]
    read = {u: SimpleNamespace(value=v, at=at - age, possible=True) for u, v in newest.items()}
    return asyncio.run(running.look(_tools(at, read, places, points), what))


def test_each_machine_is_told_with_what_shows_it() -> None:
    got = _look({"in1": 55.0, "out1": 69.0})
    assert got["status"] == "ok" and got["in_all"] == {"running": 1, "not known": 1}
    first, second = got["machines"]
    assert first["now"] == "running" and "14 °C warmer" in first["shown_by"]
    assert second["now"] == "not known" and "nothing measured" in second["why"]


def test_an_old_reading_does_not_say_how_it_is_now() -> None:
    got = _look({"in1": 55.0, "out1": 69.0}, age=timedelta(days=3))
    assert got["status"] == "no_rows_in_window"
    assert got["machines"][0]["now"] == "not known"
    assert got["machines"][0]["last_reading"].startswith("2026-12-25")


def test_the_boxes_of_the_rooms_do_not_crowd_out_the_unit_behind_them() -> None:
    unit, box = _place("a", "AHU01", "Air_Handling_Unit", 0), _place("v", "VAVRM1", "VAV", 1)

    async def _map():
        return SimpleNamespace(
            resolve=lambda words: SimpleNamespace(status="nothing", main=None, candidates=[]),
            places={"a": unit, "v": box},
            silent={},
        )

    book = asyncio.run(_map())
    assert running.machines(book, "HVAC") == [unit]
    assert running.machines(book, "VAV") == [box]


def test_a_machine_the_model_does_not_name_is_said_to_be_so() -> None:
    assert _look({}, what="generators")["status"] == "nothing_matched"


@pytest.mark.parametrize(
    "question, what",
    [
        ("Any issues with the elevators?", "elevators"),
        ("Have you ever had any major HVAC issues?", "HVAC"),
        ("Is anything wrong with the ventilation right now?", "ventilation"),
        ("Are there any maintenance problems?", ""),
        ("Do you have any technical issues?", ""),
    ],
)
def test_what_is_wrong_with_a_kind_of_thing_is_one_lookup(question: str, what: str) -> None:
    assert issues.asked(question) == (True, what)
    tool, arguments = issues.lookups(question)[0]
    assert tool == "what_is_wrong_now" and arguments == ({"about": what} if what else {})


@pytest.mark.parametrize(
    "question",
    [
        "How do I report problems with the lift?",
        "Who fixes issues with the heating?",
        "Can you detect any HVAC issues?",
        "Any issues with the air quality?",
        "Are there any security issues?",
        "Any problems with room 2.01?",
        "What happens if there is a problem with the lift?",
        "Why were there problems with the lift?",
        "",
    ],
)
def test_other_questions_about_trouble_are_left_alone(question: str) -> None:
    assert issues.asked(question) == (False, "")


@pytest.mark.parametrize(
    "asked, held, fits",
    [
        ("elevators", "Main Lift door fault", 1),
        ("HVAC", "Chiller 1 low flow", 1),
        ("HVAC", "Air handling unit 3", 1),
        ("washrooms", "Toilet 2.03 leak", 1),
        ("elevators", "Projector lamp", 0),
        ("boiler", "Chiller 1", 0),
        ("projector", "Projector lamp", 1),
    ],
)
def test_a_thing_is_found_by_the_name_a_record_uses(asked: str, held: str, fits: int) -> None:
    assert alike.fitting(by_meaning.stems(asked), by_meaning.stems(held)) == fits


@pytest.mark.parametrize(
    "phrase, rooms",
    [
        ("open study", ["r1", "r2"]),
        ("quiet study space", ["r1", "r2"]),
        ("prayer room", ["r3"]),
        ("quiet space", []),
        ("computer", []),
    ],
)
def test_a_facility_is_found_by_the_word_in_its_name(phrase: str, rooms: list) -> None:
    placed = {
        "Study area — Room 1.08 — Computer Laboratory": ["r1"],
        "Study area — Room 2.03": ["r2"],
        "Prayer room": ["r3"],
    }
    assert sorted(suitable.placed_by_name(phrase, placed)) == rooms


def test_the_faults_of_a_kind_are_found_by_another_name() -> None:
    lines = [
        ("the outage log", {"what": "Main Lift", "why": "door fault"}),
        ("the alarms", {"what": "Chiller 1", "why": "low flow"}),
        ("the asset status", {"what": "Projector", "why": "lamp"}),
        ("the incidents", {"what": "Minor cut from a lifted desk edge"}),
    ]
    assert [x["what"] for x in wrong_now._of_that_kind("elevators", lines)] == ["Main Lift"]
    assert [x["what"] for x in wrong_now._of_that_kind("HVAC", lines)] == ["Chiller 1"]
    assert wrong_now._of_that_kind("boiler", lines) == []


@pytest.mark.parametrize(
    "place, quantity, read",
    [
        ("parking lot", "occupancy", "parking free"),
        ("parking lot", "free bays", "parking free"),
        ("parking lot", "parking free", "parking free"),
        ("parking lot", "co2", ""),
        ("Room 7", "occupancy", ""),
    ],
)
def test_free_bays_are_read_by_their_own_name_too(monkeypatch, place, quantity, read) -> None:
    """ "Parking free in the parking lot" had no sensor, and "free bays in the car park" had."""
    from orchestrator.services import sensor_binder
    from orchestrator.services.agent import toolbox as tb

    held = {
        "people": SimpleNamespace(name="occupancy", label="occupancy", classes=["Count"]),
        "parking": SimpleNamespace(name="parking_free", label="", classes=["Count"]),
        "co2": SimpleNamespace(name="co2", label="CO2", classes=["CO2_Sensor"]),
    }
    held["occupancy"] = held["people"]

    def detect(text, _concepts, _building):
        return list({s.name: s for word, s in held.items() if word in text}.values())

    monkeypatch.setattr(sensor_binder, "detect_quantities", detect)

    async def _map():
        no_place = SimpleNamespace(status="none", main=None)
        return SimpleNamespace(sensors=lambda specs: specs, resolve=lambda _place: no_place)

    box = SimpleNamespace(building_id="b", _map=_map)
    got = asyncio.run(tb.Toolbox._what_the_place_counts(box, place, quantity))
    assert got == read
