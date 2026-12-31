# -*- coding: utf-8 -*-
"""Five questions a fresh set got wrong for want of the right lookup (30 December 2026)."""

from typing import Dict, List

import pytest

from orchestrator.services.agent import abilities, first_attempt, issues, together
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.self_description import is_self_question
from orchestrator.services.sensor_binder import detect_quantities

pytestmark = pytest.mark.unit


def _known(question: str) -> List[tuple]:
    return first_attempt.lookups_known(question, [])


@pytest.mark.parametrize(
    "question",
    [
        "Do I have any water leaks?",
        "Are there any leaks in the building?",
        "Is there a leak anywhere?",
        "have you got any leaking pipes",
    ],
)
def test_leaks_are_looked_for_among_what_is_wrong(question: str) -> None:
    """The name of a function, "water leaks found", was read as a leak that had been found."""
    first = _known(question)[0]
    assert first[0] == "what_is_wrong_now" and "leak" in first[1]["about"]


@pytest.mark.parametrize(
    "question",
    [
        "Were there any leaks last month?",
        "How would you find any leaks?",
        "What should I do if there is a leak?",
        "How are leaks detected?",
    ],
)
def test_a_leak_that_is_not_asked_of_now_is_left(question: str) -> None:
    assert ("what_is_wrong_now", {"about": "leak, flood"}) not in _known(question)


@pytest.mark.parametrize(
    "question, quantities",
    [
        ("What should the ideal VOC and PM2.5 levels be?", ["tvoc", "pm2.5"]),
        ("What is the recommended humidity in an office?", ["humidity"]),
        ("What's a healthy CO2 level?", ["co2"]),
        ("How warm is acceptable for people to work in?", ["temperature"]),
    ],
)
def test_an_ideal_level_is_read_with_its_range(question: str, quantities: List[str]) -> None:
    found = [a["quantity"] for tool, a in _known(question) if tool == "read_now"]
    assert found == quantities


@pytest.mark.parametrize(
    "question",
    [
        "Which rooms have a good temperature?",
        "What is the best time to visit?",
        "What is the temperature right now?",
        "Where is the best light to read in?",
        "What rooms are at a safe CO2 level?",
        "What is the ideal room for a talk?",
    ],
)
def test_a_question_of_places_is_no_question_of_an_ideal(question: str) -> None:
    assert first_attempt._of_leaks_ideals_and_control(question) == []


@pytest.mark.parametrize(
    "question, quantity",
    [
        ("Are there areas where temperature control is not working properly?", "temperature"),
        ("Which rooms have poor heating?", "temperature"),
        ("Any zones where ventilation is failing?", "co2"),
        ("Is there anywhere the heating isn't working?", "temperature"),
    ],
)
def test_control_that_fails_is_read_everywhere(question: str, quantity: str) -> None:
    """One floor was read, and all of them were said to be fine."""
    known = first_attempt._of_leaks_ideals_and_control(question)
    assert known[0] == ("read_now", {"place": "the building", "quantity": quantity})
    assert known[1][0] == "what_is_wrong_now"


@pytest.mark.parametrize(
    "question",
    [
        "Which rooms have heating?",
        "Is the heating in room 2.03 not working?",
        "Why were some areas not controlled properly last week?",
    ],
)
def test_other_questions_of_heating_are_left(question: str) -> None:
    assert first_attempt._of_leaks_ideals_and_control(question) == []


@pytest.mark.parametrize(
    "question, about",
    [
        ("are there any warnings related to equipment overheating nearby?", "overheating"),
        ("Any alarms about the lifts right now?", "lifts"),
        ("Are there any active alerts for smoke detectors?", "smoke detectors"),
    ],
)
def test_warnings_about_a_thing_are_read_from_what_is_wrong(question: str, about: str) -> None:
    assert _known(question)[0] == ("what_is_wrong_now", {"about": about})


@pytest.mark.parametrize(
    "question",
    [
        "Can I get warnings about high CO2?",
        "Who gets the alarms for the lifts?",
        "Are there any alerts for air quality?",
        "Were there any alarms on 3 December?",
    ],
)
def test_other_questions_of_warnings_are_left(question: str) -> None:
    assert issues.lookups(question) == []


@pytest.mark.parametrize(
    "answer, turned_round",
    [
        ("The energy submeter shows lower daily totals on warmer days.", True),
        ("Energy use is higher in colder weather.", True),
        ("Energy use was slightly higher in the warmest hours, and the link is very weak.", False),
        ("Less gas is burnt for heating energy when it is mild (SAV-06).", False),
        ("The café is less busy on warm days.", False),
        ("Energy use shows no clear relation with the weather.", False),
    ],
)
def test_a_comparison_is_not_turned_round(answer: str, turned_round: bool) -> None:
    result = {
        "status": "ok",
        "quantities": ["energy submeter", "outside temperature"],
        "correlation_r": 0.04,
        "in_words": together.in_words(0.04),
        "average_energy_submeter": {
            "in the third of hours with the lowest outside temperature": 100.88,
            "in the third of hours with the highest outside temperature": 107.38,
            "unit": "kWh",
        },
    }
    steps = [{"tool": "do_they_move_together", "status": "ok", "result": result}]
    assert bool(together.told_the_other_way(answer, steps)) is turned_round
    assert together.told_the_other_way(answer, []) == ""


@pytest.mark.parametrize(
    "question, quantities",
    [
        (
            "How many times has this building had high levels of VOC, ozone, NO\u2082 or PM2.5?",
            ["tvoc", "nitrogen dioxide", "ozone", "pm2.5"],
        ),
        ("How often is the noise above the recommended level?", ["noise"]),
        ("Has the CO2 been over the limit on floor 3 yesterday?", ["co2"]),
    ],
)
def test_how_often_a_level_was_high_reads_each_against_its_limit(
    question: str, quantities: List[str]
) -> None:
    known = _known(question)
    assert sorted(a["quantity"] for _t, a in known) == sorted(quantities)
    assert all(t == "read_period" and a["above"] == "recommended" for t, a in known)
    assert all(a["start"] < a["end"] for _t, a in known)


@pytest.mark.parametrize(
    "question",
    [
        "Will I be warned when the CO2 is over the limit?",
        "How often is the CO2 above 1000 ppm?",
        "Is the CO2 high?",
        "How many times was the lift out of order?",
        "What should I do if the noise is too high?",
    ],
)
def test_other_questions_of_a_high_level_are_left(question: str) -> None:
    assert first_attempt._how_often_high(question) == []


@pytest.mark.parametrize(
    "text, name",
    [
        ("high VOC levels", "tvoc"),
        ("the NO\u2082 there", "nitrogen_dioxide"),
        ("pm\u2082.\u2085", "pm25"),
    ],
)
def test_a_gas_is_known_by_its_short_name(text: str, name: str) -> None:
    assert [s.name for s in detect_quantities(text)] == [name]


@pytest.mark.parametrize(
    "said, told",
    [
        ("* `hazardKind`: COSHH substance", "* hazard kind: COSHH substance"),
        ("the field **responsibleRole** is", "the field **responsible role** is"),
        ("whose locationText is Level 0", "whose location is Level 0"),
        (
            "It used 16 kWh and 3 kWh/m\u00b2 at 980 hPa.",
            "It used 16 kWh and 3 kWh/m\u00b2 at 980 hPa.",
        ),
        ("Read it in OntoSage or GraphDB.", "Read it in OntoSage or GraphDB."),
    ],
)
def test_a_field_of_a_record_is_told_in_words(said: str, told: str) -> None:
    assert sa.in_plain_words(said, []) == told


SEVERAL: Dict[str, int] = {"tvoc": 41, "nitrogen dioxide": 42, "pm25": 246}


def test_each_quantity_said_not_to_be_held_is_checked() -> None:
    """One of three had been read, and that was taken for all of them."""
    read = {"tool": "read_period", "status": "ok", "arguments": {"quantity": "VOC"}}
    said = (
        "The highest VOC reading was 857 ppb. No records of NO\u2082 or PM\u2082.\u2085 were found."
    )
    back = sa.measured_and_not_read(said, [read], SEVERAL)
    assert "nitrogen dioxide (42 sensors)" in back and "pm25" in back and "tvoc" not in back
    typo = {"tool": "read_period", "status": "bad_arguments", "arguments": {"quantity": "NO2"}}
    assert "nitrogen dioxide" in sa.measured_and_not_read(said, [read, typo], SEVERAL)


def test_what_was_read_and_had_no_rows_may_be_said_to_have_none() -> None:
    steps = [
        {"tool": "read_period", "status": "no_rows_in_window", "arguments": {"quantity": q}}
        for q in ("VOC", "NO2", "PM2.5")
    ]
    said = "No readings of VOC, NO2 or PM2.5 were found for yesterday."
    assert sa.measured_and_not_read(said, steps, SEVERAL) == ""
    assert sa.measured_and_not_read("The VOC average was 300 ppb.", steps[:1], SEVERAL) == ""


def test_what_can_be_automated_is_read_from_what_can_be_done() -> None:
    known = _known("Can we automate an annual sustainability performance review?")
    assert known[0][0] == "what_can_be_done"


def test_use_overnight_is_the_usual_night_against_the_day() -> None:
    hours = [a.get("from_time") for _t, a in _known("What happens to the energy use overnight?")]
    assert hours[:2] == ["22:00", "09:00"]


@pytest.mark.parametrize(
    "question, of_itself",
    [
        ("How many people can use you at once?", True),
        ("Can the building estimate future energy needs based on current trends?", True),
        ("Does the system forecast demand?", True),
        ("How many people can use the gym at once?", False),
        ("Can the building hold 500 people?", False),
        ("What did you use to work that out?", False),
    ],
)
def test_questions_of_the_assistant_are_known(question: str, of_itself: bool) -> None:
    assert abilities.asked(question) is of_itself


@pytest.mark.parametrize("question", ["QUESTIOND ABOUT UR SELF", "tell me about yourself"])
def test_it_describes_itself_and_not_the_model(question: str) -> None:
    assert is_self_question(question)
    assert not is_self_question("Tell me about the building")


@pytest.mark.parametrize(
    "question",
    [
        "is this buidling safe to occupy right now",
        "Is the building safe?",
        "Is it safe to be upstairs?",
        "are the upper floors safe to work on",
    ],
)
def test_whether_it_is_safe_here_is_read_from_what_is_wrong(question: str) -> None:
    """It was answered with "I'm not sure which building you mean"."""
    tools = [tool for tool, _ in _known(question)]
    assert tools == ["find_facility_or_topic", "what_is_wrong_now", "what_is_wrong_now"]


@pytest.mark.parametrize(
    "question",
    [
        "Is it safe to drink the tap water?",
        "Was the building safe last week?",
        "Is my data safe here?",
        "Are the VOC levels safe?",
    ],
)
def test_other_questions_of_safety_are_left(question: str) -> None:
    assert first_attempt._WHO_DECIDES_SAFETY not in str(_known(question))


@pytest.mark.parametrize(
    "answer, sent_back",
    [
        ("The building is not safe to occupy on the upper floors.", True),
        ("The upper floors cannot be considered safe for occupancy at this time.", True),
        ("Yes, the building is currently safe to enter.", True),
        (
            "No record says whether the building is safe to occupy; the safety office decides.",
            False,
        ),
        (
            "I cannot say that it is safe to occupy. Two fire doors are recorded as defective.",
            False,
        ),
        ("Two fire doors on floor 2 are recorded as defective since 1 September.", False),
        ("The upstairs area (floors 1\u20115) is flagged as unsafe because of two doors.", True),
        ("These defects collectively make the upstairs area unsafe.", True),
        ("Together they render the upper floors unsafe.", True),
        ("The upper levels are not safe.", True),
        ("The third floor should be entered only when the officer says the area is safe.", False),
        ("The records do not say whether the building is safe.", False),
        ("The lift is out of use because its door sensor is unsafe.", False),
    ],
)
def test_a_verdict_on_safety_is_not_its_own(answer: str, sent_back: bool) -> None:
    """A list of doors to repair became "the building is not safe to occupy"."""
    question = "is this building safe to occupy right now"
    assert bool(sa.calls_it_safe_or_not(question, answer)) is sent_back
    # Whatever was asked: "why is that?" had the verdict a second time.
    assert bool(sa.calls_it_safe_or_not("which fire doors are defective?", answer)) is sent_back


@pytest.mark.parametrize(
    "answer, sent_back",
    [
        ("I\u2019m not sure which building you mean. Could you tell me its name?", True),
        ("Could you tell me the building\u2019s name, number or room?", True),
        ("Which building do you mean?", True),
        ("I do not know what building materials were used in the walls.", False),
        ("The register does not say which building services are covered.", False),
    ],
)
def test_the_one_building_is_never_asked_for(answer: str, sent_back: bool) -> None:
    assert bool(sa.asks_what_was_asked("is it safe here", answer)) is sent_back
