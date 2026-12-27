"""What the CO2 would be with other numbers of people, worked out beside the figure read."""

import pytest

from orchestrator.services.agent import what_if

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "text, times",
    [
        ("If twice as many people came in next week, would the CO2 still be acceptable?", 2.0),
        ("Would CO2 be fine with double the students?", 2.0),
        ("What if there were 50% more people?", 1.5),
        ("Suppose 20 per cent fewer staff came in", 0.8),
        ("What if half the occupants stayed at home?", 0.5),
        ("Is the CO2 twice as high as yesterday?", None),  # nobody is supposed
        ("How many people are in now?", None),
        ("Could 150% fewer people help?", None),
    ],
)
def test_the_number_of_people_a_question_supposes(text, times):
    assert what_if.times_the_people(text) == times


def test_the_part_that_people_add_goes_with_their_number():
    """ "Probably still acceptable" was said from today's 801 ppm: with twice the people it is
    some 1,180, above the limit of 1,000."""
    asked = "If twice as many people came in, would the CO2 be acceptable?"
    read = {"quantity": "CO2", "unit": "ppm", "average_of_rooms": 801.0}
    got = what_if.beside(asked, read)["with_the_people_supposed"]
    assert got["estimated_co2_ppm"] == 1182
    assert what_if.beside(asked, {**read, "quantity": "TVOC"}) == {}
    assert what_if.beside(asked, {**read, "average_of_rooms": 410.0}) == {}  # nothing to scale
    assert what_if.beside("Is the CO2 acceptable?", read) == {}
