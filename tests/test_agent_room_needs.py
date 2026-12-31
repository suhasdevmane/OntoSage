"""What asking twelve old defects again showed (28 December 2026)."""

import asyncio
import types

import pytest

from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import full, question_notes
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import room_needs

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "question, needs",
    [
        (
            "Which rooms can hold 30 people and have a projector?",
            {"seats": 30, "features": ["projector"]},
        ),
        ("Which rooms hold more than 50 people?", {"seats": 50}),
        ("Is there a room for a group of 12 people?", {"seats": 12}),
        ("I need a 20-seat room with a whiteboard", {"seats": 20, "features": ["whiteboard"]}),
        ("do we have any labs that can fit 25 students", {"seats": 25}),
        ("Find a room that seats 8 with a screen and a camera", {"seats": 8,
                                                                 "features": ["screen", "camera"]}),
    ],
)  # fmt: skip
def test_rooms_asked_for_by_size_are_checked_by_one_lookup(question, needs):
    assert room_needs.lookup(question) == needs
    assert fa.lookups_known(question, []) == [("find_rooms", needs)]


@pytest.mark.parametrize(
    "question",
    [
        "Is there a room for 12 people free at 2 pm tomorrow?",  # its hours belong to the lookup
        "Which quiet room holds 6 people?",  # and so does the limit on the noise
        "Room 5.01 holds how many people?",
        "Which rooms hold 30% more people than last year?",
        "Which room for 10 people has no windows?",
        "What happens if there are too many people in the room?",
        "why can 6 people be in one room",
        "Which rooms are above 25 degrees?",
        "How long can 30 people stay in the room?",
    ],
)
def test_other_needs_are_left_to_the_model(question):
    assert room_needs.lookup(question) == {}


@pytest.mark.parametrize(
    "question, of_many",
    [
        ("Which rooms have audio-visual equipment that is not ready for teaching?", True),
        ("Are there any rooms with malfunctioning equipment?", True),
        ("Is Room 1.06 ready for teaching?", False),
        ("Is the lecture theatre ready for my class?", False),
    ],
)
def test_which_rooms_are_not_ready_is_looked_up(question, of_many, monkeypatch):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"analytics"}))
    assert room_needs.asks_which_rooms(question) is of_many
    assert fa.wanted("readiness_check", "readiness_check", question, {})[0] is of_many


@pytest.mark.parametrize(
    "question, at_night",
    [
        ("What uses the most energy when the building is empty?", True),
        ("Which equipment draws the most power overnight?", True),
        ("What is using so much electricity when nobody is in?", True),
        ("What happens to the building's energy use overnight?", True),
        ("How is electricity used at night?", True),
        ("How much electricity do we use when the building is closed?", False),
        ("What uses the most energy?", False),
    ],
)
def test_what_uses_most_in_an_empty_building_is_read_at_night(question, at_night):
    assert question_notes.asks_what_runs_at_night(question) is at_night
    if at_night:
        assert not fa._used_while_closed(question)
        known = fa.lookups_known(question, [])
        assert known[0][0] == "what_is_usual" and known[0][1]["from_time"] == "22:00"
        assert any(a.get("of") == "floors" for _t, a in known)


@pytest.mark.parametrize(
    "question, over",
    [
        ("which areas are currently overcrowded?", True),
        ("Are any rooms over capacity?", True),
        ("Which rooms have more people than they can hold?", True),
        ("Is any room too full?", True),
        ("Which room is the busiest?", False),
        ("Which floor has the most free desks?", False),
    ],
)
def test_overcrowded_is_more_than_the_room_holds(question, over):
    assert bool(full.OVER_FULL_RE.search(question)) is over


def test_a_room_that_is_exactly_full_is_not_offered_as_overcrowded(monkeypatch):
    from orchestrator.services.agent import toolbox as tb

    sizes = {"a": {"seats": 6}, "b": {"seats": 8}, "c": {"seats": 20}}

    async def _sizes(_self, _places):
        return sizes

    monkeypatch.setattr(tb.Toolbox, "_sizes", _sizes)
    rows = [
        (types.SimpleNamespace(iri=i, said=f"Room {i}"), people, None)
        for i, people in (("a", 8.0), ("b", 8.0), ("c", 5.0))
    ]

    def ranked(question):
        box = tb.Toolbox.__new__(tb.Toolbox)
        box.question = question
        result = {"rooms": [{"room": r.said} for r, _v, _o in rows]}
        asyncio.run(box._add_how_full_each(result, rows))
        return result

    got = ranked("Which rooms are overcrowded?")
    assert [r["room"] for r in got["rooms_with_more_people_than_they_hold"]] == ["Room a"]
    assert "fullest_for_their_size_first" not in got and "exactly full" in got["read_this"]
    assert len(ranked("Which rooms are the busiest?")["fullest_for_their_size_first"]) == 3


def _row(name, state, begun="2026-09-01", over=""):
    fields = {"recordStatus": state, "effectiveFrom": begun}
    fields.update({"effectiveTo": over} if over else {})
    return reg.Record(iri=f"http://x.org/{name}", register="Alarm", label=name,
                      fields=fields)  # fmt: skip


def test_a_row_that_began_and_has_no_end_holds_now():
    """Eight alarms nobody had resolved were "0 in force now", and none was active."""
    rows = [
        _row("over", "resolved", over="2026-09-02"),
        _row("open", "detected"),
        _row("later", "detected", begun="2027-02-01"),
        _row("closed without a date", "resolved"),
        _row("suspended", "suspended"),
        _row("no proof", "no_evidence"),
    ]
    held = reg.Registers().in_force(rows, "2026-12-28 08:30")["which_hold_now"]
    assert [r["name"] for r in held["in_force_now"]["rows"]] == ["open"]
    assert held["in_force_now"]["rows"][0]["to"] == "no end recorded"
    assert held["still_to_come"]["matched"] == 1 and held["already_over"] == 1
