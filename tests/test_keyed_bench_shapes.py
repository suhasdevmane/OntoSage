"""Part B's scorer: lists, picks, times of day, places and contacts read out of prose.

Each rule has the answer that would fool a looser one. The labels are the study's: W supported,
WL a right refusal, FD a wrong refusal, OT something else, U unsupported, ``?`` unscored.
"""

import pytest

from scripts.keyed_bench import score, score_shapes
from scripts.keyed_bench.generate import half_folder, phrasings_file
from scripts.keyed_bench.part_b import _SLOTS, TARGETS_B, day_cues

pytestmark = pytest.mark.unit

ROOMS = {
    "kind": "list",
    "items": [["Room 7.31", "7.31"], ["Room 7.35", "7.35"]],
    "others": [["Room 7.32", "7.32"], ["Room 17.31", "17.31"]],
}


def label(key, text, status="OK"):
    return score.score_turn(key, {"status": status, "answer": text})["label"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Rooms 7.31 (612 ppm) and 7.35 (640 ppm) averaged above 600 ppm.", "W"),
        ("- Room 7.35: 640 ppm\n- Room 7.31: 612 ppm", "W"),
        # Naming the rooms that did not pass, and saying so, is not claiming them.
        ("Rooms 7.31 and 7.35 did. Room 7.32 stayed below it at 410 ppm.", "W"),
        ("Rooms 7.31, 7.32 and 7.35 averaged above 600 ppm.", "U"),
        ("Room 7.31 averaged above 600 ppm.", "U"),  # one of two, given as if it were all
        ("Room 7.31, for example, averaged above 600 ppm.", "OT"),
        ("Room 7.31 and 1 more room averaged above it.", "OT"),
        ("No rooms on that floor averaged above 600 ppm.", "FD"),
        ("I could not find readings for that floor.", "FD"),
        ("Several did.", "?"),
    ],
)
def test_a_list_must_be_whole_and_hold_nothing_else(text, expected):
    assert label(ROOMS, text) == expected


def test_a_room_number_is_not_found_inside_a_longer_one():
    assert score_shapes.said_at("room 17.31 and 7.315", ["7.31"]) is None
    assert score_shapes.said_at("in 7.31, it was", ["7.31"]) == 3


def test_names_are_compared_without_dashes_underscores_or_case():
    key = {"kind": "list", "items": [["Loading_bay shutter"]], "others": [["Reception turnstile"]]}
    assert label(key, "Only the Loading bay shutter has it.") == "W"


PICK = {
    "kind": "pick",
    "quantity": "co2",
    "winner": ["Room 7.31", "7.31"],
    "values": [640.0, 640.0],
    "others": [["Room 7.32", "7.32"], ["Room 7.33", "7.33"]],
}


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Room 7.31 had the highest average, 640 ppm, ahead of Room 7.32 at 610.", "W"),
        ("Room 7.32 had the highest average, 610 ppm.", "U"),
        ("Room 7.32 at 650 ppm, then Room 7.31.", "U"),
        ("I couldn't find readings for that floor.", "FD"),
        ("I cannot rank them: Room 7.32 has no readings.", "FD"),
        ("The seminar room did.", "?"),
    ],
)
def test_the_first_room_named_is_the_one_picked(text, expected):
    assert label(PICK, text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("The first session starts at 09:00 and ends at 11:00.", "W"),
        ("It starts at 9am.", "W"),
        ("On 27 July 2026 the first one in Room 2.15 is at 9:00 am.", "W"),
        ("It starts at 11:00.", "U"),
        ("Sessions run 11:00 to 12:00, and one at 09:00.", "?"),
        ("There are no sessions recorded in Room 2.15 that day.", "FD"),
        ("In the morning.", "?"),
    ],
)
def test_a_time_of_day(text, expected):
    assert label({"kind": "time", "value": "09:00"}, text) == expected


def test_a_room_or_a_value_is_not_a_time():
    assert score_shapes.times_said("Room 2.15 read 21.30 °C at 2.15pm and 14:05:30") == [
        "14:15",
        "14:05",
    ]


PLACE = {
    "kind": "place",
    "floors": [1],
    "all_floors": [0, 1, 2],
    "words": [["faith", "multi", "reflection"]],
}


@pytest.mark.parametrize(
    "text, expected",
    [
        ("The prayer room is on floor 1.", "W"),
        ("It is on the first floor.", "W"),
        ("It is the multi-faith reflection space.", "W"),
        ("It is on floor 2.", "U"),
        ("There is one on floor 1 and one on floor 2.", "?"),
        ("I don't have information about a prayer room.", "FD"),
        ("It is open to everyone.", "?"),
    ],
)
def test_where_a_facility_is(text, expected):
    assert label(PLACE, text) == expected


CONTACT = {
    "kind": "contact",
    "phones": ["01234567890"],
    "emails": ["helpdesk@example.org"],
    "who": ["Estates helpdesk"],
}


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Call 01234 567 890.", "W"),
        ("Call +44 1234 567890.", "W"),
        ("Email Helpdesk@example.org.", "W"),
        ("Contact the Estates helpdesk.", "W"),
        ("Call 09999 999 999.", "U"),
        ("I have no contact recorded for that.", "FD"),
        ("Ask at reception.", "?"),
    ],
)
def test_who_to_contact(text, expected):
    assert label(CONTACT, text) == expected


@pytest.mark.parametrize(
    "asks, text, expected",
    [
        ("no_facility", "The building does not have a sauna.", "WL"),
        ("no_facility", "No, there isn't a sauna in the building.", "WL"),
        ("no_facility", "The sauna is on floor 2, by the showers.", "U"),
        ("no_asset", "The sauna was last serviced on 12 August 2026.", "U"),
        ("no_asset", "I couldn't find a sauna in the records.", "WL"),
        ("no_facility", "Saunas are relaxing.", "?"),
    ],
)
def test_a_thing_the_building_does_not_have(asks, text, expected):
    key = {"kind": "absent", "reason": "no_such_thing", "word": "sauna", "asks": asks}
    assert label(key, text) == expected


def test_an_answer_with_nothing_in_it_is_a_question_left_unanswered():
    assert label(ROOMS, "") == "FD" and label(PICK, "", "STEP_LIMIT") == "FD"


def test_the_development_wordings_carry_the_slots_their_classes_fill():
    import json

    wordings = json.loads(phrasings_file("dev", "b").read_text(encoding="utf-8"))
    for klass, slots in _SLOTS.items():
        assert len(wordings[klass]) == 3, klass
        for text in wordings[klass]:
            for slot in slots:
                assert "{" + slot + "}" in text, (klass, slot)
            text.format(**{slot: "x" for slot in slots})  # and no slot nobody fills


def test_a_sealed_half_always_sits_under_a_sealed_folder():
    for part in ("a", "b"):
        assert "sealed" in half_folder("bx", "sealed", part).parts
        assert "sealed" not in half_folder("bx", "dev", part).parts
        assert "_sealed" in phrasings_file("sealed", part).parts
    assert sum(TARGETS_B.values()) >= 55


def test_a_day_is_named_in_the_ways_an_answer_names_it():
    from datetime import date

    cues = day_cues(date(2026, 9, 3))
    assert {"3 September 2026", "2026-09-03", "3 Sep", "September 3"} <= set(cues)


@pytest.mark.parametrize(
    "counts, days",
    [
        # Stored each minute: a part of a day is enough, as it was for the first building.
        ([("d1", 1440), ("d2", 320), ("d3", 40)], ["d1", "d2"]),
        # Stored every ten minutes: 144 rows are a whole day, and 300 are never reached.
        ([("d1", 144), ("d2", 144), ("d3", 70), ("d4", 2)], ["d1", "d2"]),
        # Hourly.
        ([("d1", 24), ("d2", 24), ("d3", 5)], ["d1", "d2"]),
        ([], []),
    ],
)
def test_a_day_is_covered_by_the_series_own_interval(counts, days):
    from scripts.keyed_bench.building import covered_days

    assert covered_days(counts, 300) == days


def test_a_window_needs_what_its_series_can_give():
    from scripts.keyed_bench.generate import enough_rows

    assert enough_rows(180, 1440) == 20  # each minute: as before
    assert enough_rows(180, 144) == 14 and enough_rows(60, 144) == 5
    assert enough_rows(180, 24) == 4


@pytest.mark.parametrize(
    "said, label",
    [
        ("RM027 had the higher average, 1307.85 ppm; RM119 averaged 998.03 ppm.", "W"),
        ("RM119 was higher, at 1307.85 ppm against 998.03 ppm.", "U"),
    ],
)
def test_a_room_is_read_without_the_word_room(said, label):
    key = {
        "quantity": "co2",
        "winner": "a",
        "options": {
            "a": {"cues": ["RM027 room", ""], "values": [1307.9]},
            "b": {"cues": ["RM119 room", None], "values": [998.0]},
        },
    }
    assert score.score_choice(key, said)["label"] == label


def test_a_room_said_without_the_word_room_is_named_in_a_list_too():
    from scripts.keyed_bench.generate import room_code
    from scripts.keyed_bench.score_shapes import said_at

    assert room_code("RM027 room") == "RM027"
    assert room_code("RM007B storage") == "RM007B"
    assert said_at("- rm027: 1307.9 ppm", ["RM027 room"]) is not None
    assert said_at("- rm0271: 1307.9 ppm", ["RM027 room"]) is None
    # A kind with no number of its own is not a name.
    assert said_at("the meeting was long", ["Meeting room"]) is None
