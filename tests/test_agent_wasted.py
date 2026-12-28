"""Whether something is used for nothing is read from three things a building does hold."""

import pytest

pytestmark = pytest.mark.unit

from orchestrator.services.agent import first_attempt as fa  # noqa: E402
from orchestrator.services.agent import wasted  # noqa: E402


@pytest.mark.parametrize(
    "question, kind",
    [
        ("How much energy is being wasted right now?", "energy"),
        ("Is heating being used unnecessarily in many areas?", "heat"),
        ("Are any lights running unnecessarily right now?", "light"),
        ("is water being wasted ?", "water"),
        ("Is the air conditioning running in unoccupied rooms?", "cool"),
        # The lights of empty rooms and of the night have lookups of their own.
        ("Are there any lights left on in empty rooms?", ""),
        ("Are the lights left on at night?", ""),
        # What could be done, how a thing works, an order, rubbish, and a period of its own.
        ("How do you reduce energy waste?", ""),
        ("Can you turn off the lights in empty rooms?", ""),
        ("Can we reduce water wastage?", ""),
        ("Does the building reuse any of its waste heat?", ""),
        ("Where do I put my waste paper?", ""),
        ("How much energy was wasted last week?", ""),
        ("If a tap leaks, how much water is wasted?", ""),
        ("How much electricity did we use today?", ""),
        ("Which rooms are empty?", ""),
    ],
)
def test_what_may_be_used_for_nothing_is_told_from_how_to_use_less(question, kind):
    """ "Not measured" was the whole answer, with the rooms, the lights and the nights on record."""
    assert wasted.of_what(question) == kind
    assert bool(wasted.context(question)) is bool(kind)


def test_rooms_with_nobody_in_them_the_night_and_the_usual_are_read_together():
    got = fa.lookups_known("How much energy is being wasted right now?", [])
    assert [name for name, _ in got] == [
        "find_rooms", "find_rooms", "what_is_usual", "compare_with_usual",
    ]  # fmt: skip
    needs = [need["quantity"] for _, args in got[:2] for need in args["readings"]]
    assert needs == ["people", "light level", "people", "temperature"]


def test_a_floor_and_a_room_are_kept():
    on_floor = fa.lookups_known("Is energy being wasted on floor 2?", [])
    assert on_floor[0][1]["floor"] == "floor 2" and on_floor[-1][1]["place"] == "floor 2"
    in_room = fa.lookups_known("Is the lighting on unnecessarily in Room 7.31?", [])
    assert [(n, a["place"], a["quantity"]) for n, a in in_room] == [
        ("read_now", "Room 7.31", "people"),
        ("read_now", "Room 7.31", "light level"),
    ]


def test_the_place_named_two_turns_ago_is_read_from_the_question_in_full():
    got = fa.lookups_known("and on floor 3?", [], full="How much energy is wasted on floor 3 now?")
    assert got and got[-1][1]["place"] == "floor 3"
