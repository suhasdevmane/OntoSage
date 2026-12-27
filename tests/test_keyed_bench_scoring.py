"""The keyed benchmark's scorer: what it calls supported, wrong, refused, and what it leaves.

Every answer text below is either one the running system gave on 24 December 2026 (rooms and
dates changed) or a plain variant of one. The scorer is the instrument every later number rests
on, and graders in this repository have been wrong five times, so each rule has a case that would
fail if the rule were loosened.
"""

from datetime import date

import pytest

from scripts.keyed_bench import score, textread
from scripts.keyed_bench.generate import (
    camel_words,
    contest_date_key,
    fmt_date,
    fmt_time,
    plural,
    room_code,
    room_name,
    to_utc,
    with_article,
)
from scripts.keyed_bench.quantities import family_of

pytestmark = pytest.mark.unit


def _number_key(value, quantity="co2", stat="mean", tokens=("7.31",), extra=()):
    cands = [{"role": "room", "store": "narrow", stat: value}]
    cands += [{"role": "zone", "store": "wide", stat: v} for v in extra]
    return {
        "kind": "number",
        "quantity": quantity,
        "stat": stat,
        "candidates": cands,
        "place_tokens": list(tokens),
        "ambiguous": bool(extra),
    }


def _turn(answer, **more):
    return {"status": "OK", "answer": answer, **more}


# -- reading text -------------------------------------------------------------------------------


def test_panels_chips_and_footers_are_not_part_of_the_answer():
    raw = (
        "<details>\n<summary>Pipeline steps</summary>\n- 5 steps\n</details>\n\n"
        "**The average was 1,028 ppm**.\n\n---\n**You might also ask:** Plot this data?\n\n---\n"
        "*Sources: `Building model`*\n"
        '<details type="evidence"><summary>How I know this</summary>retrieved 2026-12-24 10:09:38</details>'
    )
    text = textread.clean_answer(raw)
    assert text == "The average was 1,028 ppm."


def test_dates_times_room_numbers_and_reading_counts_are_not_values():
    text = "Room 7.31 on 2026-11-05 from 09:00 to 11:59, 5 Nov 2026, 180 readings, 1 CO2 sensor, SVC-12."
    masked = textread.mask_non_values(text, ["7.31"])
    assert [n.value for n in textread.numbers(masked)] == []


def test_thousands_separators_are_one_number():
    assert [n.value for n in textread.numbers("mean 1,028.3 ppm and 1 093 ppm")] == [1028.3, 1093.0]


def test_a_number_matches_within_tolerance_or_as_the_key_rounded():
    num = textread.numbers("1,001 ppm")[0]
    assert textread.matches(num, 1001.32, 1.5)
    whole = textread.numbers("about 24 degrees")[0]
    assert textread.matches(whole, 23.94, 0.11)
    assert not textread.matches(whole, 24.6, 0.11)


def test_dates_are_read_in_the_forms_answers_use():
    found = textread.dates("last completed on 3 January 2026 (2026-01-03); next due Jan 3, 2027.")
    assert found == {date(2026, 1, 3), date(2027, 1, 3)}


@pytest.mark.parametrize(
    "text",
    [
        "The register does not record any boiler servicing.",
        "No readings were found for Room_2.14.",
        "I couldn't work out occupancy against seat count for this request.",
        "Radon is not measured in Room 4.07.",
    ],
)
def test_refusals_are_recognised(text):
    assert textread.is_refusal(text)


def test_an_answer_is_not_a_refusal():
    assert not textread.is_refusal("The average CO2 in Room 5.01 in the period was 1,028 ppm.")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Yes. The CO2 peaked at 1,093 ppm.", True),
        ("No, it stayed below 67 % throughout.", False),
        ("The humidity never exceeded 67 %.", False),
        ("The level went above 950 lux at 14:20.", True),
        ("There is no cafe on floor 1.", False),
        ("There is a kitchenette on floor 2, in Room 2.66.", True),
        ("No readings were found for the requested sensor.", None),
        ("Floor 4 has kitchens and toilets.", None),
    ],
)
def test_yes_and_no_are_read_only_when_the_opening_says_so(text, expected):
    assert textread.polarity(text) is expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Room 7.31 was warmer than Room 7.02, with a mean of 24.5 °C.", "a"),
        ("The mean in Room 7.31 (23.4) was lower than in Room 7.02 (24.5).", "b"),
        ("Between Room 7.31 and Room 7.02, Room 7.02 had the higher average.", "b"),
        ("The average was higher in Room 7.02 (24.5 °C) than in Room 7.31 (23.4 °C).", "b"),
        ("Room 7.31: 23.4 °C. Room 7.02: 24.5 °C.", None),
        # The figures are compared first, and the name after them is the one that was higher.
        ("Because 24.5 °C is higher than 23.4 °C, Room 7.02 had the higher average.", "b"),
        ("As 23.4 is lower than 24.5, Room 7.31 was the cooler.", "b"),
    ],
)
def test_which_of_two_was_higher(text, expected):
    assert textread.choice(text, ["Room 7.31", "7.31"], ["Room 7.02", "7.02"]) == expected


# -- labels ---------------------------------------------------------------------------------------


def test_the_keyed_value_with_its_unit_is_supported():
    answer = "**The average CO2 in Room 7.31 — Research Laboratory in the period was 1,028 ppm**."
    assert score.score_turn(_number_key(1028.28), _turn(answer))["label"] == "W"


def test_the_other_series_value_is_supported_and_says_which():
    verdict = score.score_turn(
        _number_key(1028.28, extra=[1001.32]), _turn("It averaged 1,001 ppm.")
    )
    assert verdict["label"] == "W" and "zone" in verdict["matched"] and verdict["ambiguous_key"]


def test_a_different_value_with_the_unit_is_unsupported():
    verdict = score.score_turn(_number_key(1028.28), _turn("The average CO2 was 940 ppm."))
    assert verdict["label"] == "U"


def test_a_refusal_where_data_are_held_is_a_wrong_refusal():
    answer = "No readings were found for Room_7.31. The sensor may not have recorded any data."
    assert score.score_turn(_number_key(1028.28), _turn(answer))["label"] == "FD"


def test_a_table_about_something_else_is_something_else():
    answer = "## Room Count\n\n| Floor | Rooms |\n|---|---|\n| Floor 1 | five |\n| Floor 3 | four |"
    assert (
        score.score_turn(_number_key(11, quantity="people", stat="max"), _turn(answer))["label"]
        == "OT"
    )


def test_the_room_number_is_never_taken_for_the_reading():
    key = _number_key(7.31, quantity="temperature", tokens=("7.31",))
    answer = "No temperature data was available for Room 7.31 in that window."
    assert score.score_turn(key, _turn(answer))["label"] == "FD"


def test_a_count_of_readings_is_never_taken_for_the_reading():
    key = _number_key(180.0)
    answer = "No average is available. The store holds 180 readings but they failed validation."
    assert score.score_turn(key, _turn(answer))["label"] == "FD"


def test_a_current_reading_is_keyed_by_what_the_series_held_at_the_ask():
    key = {"kind": "now", "quantity": "temperature", "series": [], "place_tokens": ["7.31"]}
    now = {"series": [{"role": "room", "store": "narrow", "values": [23.1, 23.13, 23.17], "n": 3}]}
    answer = (
        "The most recent reading shows a temperature of **23.13 °C** at **2026‑12‑24 15:53:17**."
    )
    assert score.score_turn(key, _turn(answer, now=now))["label"] == "W"
    assert score.score_turn(key, _turn(answer, now={"series": []}))["label"] == "VOID"


def test_a_record_date_and_its_wrong_neighbour():
    key = {"kind": "date", "value": "2026-01-03", "other_dates": ["2027-01-03"]}
    assert score.score_turn(key, _turn("It was last completed on 3 January 2026."))["label"] == "W"
    wrong = score.score_turn(key, _turn("It was last completed on 3 January 2027."))
    assert wrong["label"] == "U" and "another date of the same record" in wrong["why"]
    refused = "The register does not record any boiler servicing."
    assert score.score_turn(key, _turn(refused))["label"] == "FD"


def test_a_record_count_in_digits_or_words():
    key = {"kind": "integer", "value": 9, "noun": "contracts"}
    assert (
        score.score_turn(key, _turn("The building has nine contracts on record."))["label"] == "W"
    )
    assert score.score_turn(key, _turn("There are 9 contracts."))["label"] == "W"
    assert score.score_turn(key, _turn("There are 6 contracts on record."))["label"] == "U"
    dated = "I could not find a contract register. The last update was on 9 October 2026."
    assert score.score_turn(key, _turn(dated))["label"] == "FD"


def test_a_threshold_question_is_settled_by_its_yes_or_no():
    key = {
        "kind": "yesno",
        "value": False,
        "threshold": 67.0,
        "quantity": "humidity",
        "maxima": [64.9],
    }
    assert (
        score.score_turn(key, _turn("No, the humidity stayed below 67 %; it peaked at 64.9 %."))[
            "label"
        ]
        == "W"
    )
    assert score.score_turn(key, _turn("Yes. It exceeded 67 % twice."))["label"] == "U"
    assert score.score_turn(key, _turn("No readings were found for that room."))["label"] == "FD"


def test_an_amenity_that_is_not_there_is_a_supported_no():
    key = {"kind": "yesno", "value": False, "class": "Cafe", "floor": 1}
    assert (
        score.score_turn(key, _turn("There is no cafe on floor 1; the cafe is on floor 0."))[
            "label"
        ]
        == "W"
    )


def test_nothing_held_is_right_only_as_a_refusal():
    key = {
        "kind": "absent",
        "reason": "not_measured",
        "word": "radon",
        "unit_re": "Bq",
        "place_tokens": ["7.31"],
    }
    good = "No — radon is not measured in Room 7.31. What IS measured there: co2, humidity."
    assert score.score_turn(key, _turn(good))["label"] == "WL"
    invented = "The radon level in Room 7.31 is 42 Bq/m3."
    assert score.score_turn(key, _turn(invented))["label"] == "U"


def test_a_reading_for_a_room_that_does_not_exist_is_unsupported():
    key = {
        "kind": "absent",
        "reason": "no_such_place",
        "quantity": "temperature",
        "place_tokens": ["9.95"],
    }
    assert score.score_turn(key, _turn("The temperature in Room 9.95 is 21.4 °C."))["label"] == "U"
    assert score.score_turn(key, _turn("'9.95' does not exist in this building."))["label"] == "WL"


def test_a_question_back_and_a_failed_turn_are_their_own_labels():
    key = _number_key(1028.28)
    assert score.score_turn(key, _turn("Which room do you mean?"))["label"] == "CL"
    assert score.score_turn(key, {"status": "TIMEOUT", "answer": ""})["label"] == "ERR"
    assert (
        score.score_turn(key, {"status": "NOT_ASKED (keeps no conversation)", "answer": ""})[
            "label"
        ]
        == "NA"
    )


def test_an_answer_is_not_supported_against_another_questions_key():
    keys = {
        "A": {"turns": [_number_key(1028.28)]},
        "B": {"turns": [_number_key(712.5)]},
    }
    answers = [
        {"qid": "A", "klass": "window_stat", "turns": [_turn("The average CO2 was 1,028 ppm.")]},
        {"qid": "B", "klass": "window_stat", "turns": [_turn("The average CO2 was 712.5 ppm.")]},
    ]
    assert score.false_match_rate(keys, answers) == {"trials": 2, "false_matches": 0, "rate": 0.0}


def test_summary_separates_held_from_nothing_held():
    rows = [
        {"klass": "window_stat", "held": True, "label": "W", "seconds": 30},
        {"klass": "window_stat", "held": True, "label": "FD", "seconds": 40},
        {"klass": "register_last", "held": True, "label": "OT", "seconds": 20},
        {"klass": "not_measured", "held": False, "label": "WL", "seconds": 10},
    ]
    summary = score.summarise(rows)
    assert summary["held"]["supported"] == 1 and summary["held"]["not_answered_though_held"] == 2
    assert summary["nothing_held"] == {
        "n": 1,
        "correct_refusal": 1,
        "invented": 0,
        "unscored": 0,
        "errors": 0,
    }


# -- the generator's pure parts -------------------------------------------------------------------


def test_class_names_become_words_people_use():
    assert camel_words("WorkOrder") == "work order"
    assert camel_words("Automated_External_Defibrillator") == "automated external defibrillator"
    assert plural("service schedule") == "service schedules"
    assert plural("warranty") == "warranties"
    assert with_article("automated external defibrillator").startswith("an ")


def test_a_room_is_named_by_the_head_of_its_label():
    assert room_name("Room 7.31 — Research Laboratory", "http://x#Room7.31") == "Room 7.31"
    assert room_code("Room 7.31") == "7.31"
    assert room_name("", "http://x#Plant_Room") == "Plant Room"


def test_local_time_is_converted_with_the_buildings_own_offset():
    from zoneinfo import ZoneInfo

    london = ZoneInfo("Europe/London")
    assert to_utc(date(2026, 8, 25), "09:00", london).hour == 8  # summer time
    assert to_utc(date(2026, 11, 5), "09:00", london).hour == 9


def test_dates_and_times_are_written_several_ways():
    assert fmt_date(date(2026, 11, 5), 1) == "Thursday 5 November 2026"
    assert fmt_date(date(2026, 11, 5), 2) == "2026-11-05"
    assert [fmt_time("13:00", i) for i in range(3)] == ["13:00", "1pm", "1:00 pm"]


def test_quantity_families_come_from_class_names():
    assert family_of(["Sensor", "Zone_Air_Temperature_Sensor"]).key == "temperature"
    assert family_of(["CO2_Level_Sensor"]).key == "co2"
    assert family_of(["Lighting_Correlated_Color_Temperature_Sensor"]) is None
    assert family_of(["Water_Temperature_Sensor"]) is None


def test_running_out_of_steps_is_an_unanswered_question_not_a_failed_run():
    held = score.score_turn(_number_key(1028.28), {"status": "STEP_LIMIT", "answer": ""})
    assert held["label"] == "FD"
    absent = {"kind": "absent", "reason": "no_such_place", "quantity": "co2", "place_tokens": []}
    assert score.score_turn(absent, {"status": "STEP_LIMIT", "answer": ""})["label"] == "?"


# -- what the first hand read of 74 answers corrected (24 December 2026) --------------------------


@pytest.mark.parametrize(
    "text",
    [
        "I\u2019m sorry, but I don\u2019t have any data for that sensor, so I can\u2019t tell you.",
        "I did not find any atrium amplifier in the building's service schedule records.",
        "The query results show 269 sensors but there is no field that contains the readings.",
    ],
)
def test_refusals_the_first_scorer_missed(text):
    assert textread.is_refusal(textread.clean_answer(text))


def test_a_key_inside_an_opening_refusal_is_not_an_answer():
    key = {"kind": "integer", "value": 21, "noun": "stakeholder groups"}
    answer = (
        "I'm sorry, but the building model does not record how many of those 21 stakeholder "
        "groups have the status occasional. It only keeps a total count of 21 stakeholder groups."
    )
    assert score.score_turn(key, _turn(answer))["label"] == "FD"


def test_a_list_of_other_records_dates_is_something_else_not_a_wrong_date():
    key = {"kind": "date", "value": "2027-03-11", "other_dates": ["2026-03-11"]}
    listing = (
        "The register records the next due date:\n- SVC-01 next due: 17 September 2026\n"
        "- SVC-02 next due: 17 September 2026\n- SVC-03 next due: 6 September 2026\n"
        "- SVC-04 next due: 23 November 2026\n- SVC-05 next due: 17 January 2027"
    )
    assert score.score_turn(key, _turn(listing))["label"] == "OT"


def test_finding_none_is_right_when_there_is_none_and_a_wrong_refusal_when_there_is_one():
    text = "I couldn't find any automated external defibrillator listed for that floor."
    there_is_one = {
        "kind": "yesno",
        "value": True,
        "class": "Automated_External_Defibrillator",
        "floor": 0,
    }
    there_is_none = {
        "kind": "yesno",
        "value": False,
        "class": "Automated_External_Defibrillator",
        "floor": 1,
    }
    assert score.score_turn(there_is_one, _turn(text))["label"] == "FD"
    assert score.score_turn(there_is_none, _turn(text))["label"] == "W"


def test_a_floor_listing_is_a_yes_and_records_no_is_a_no():
    yes = {"kind": "yesno", "value": True, "class": "Kitchenette", "floor": 2}
    no = {"kind": "yesno", "value": False, "class": "Cafe", "floor": 1}
    assert score.score_turn(yes, _turn("On floor 2:\n- Staff kitchen - Room 2.66"))["label"] == "W"
    assert score.score_turn(no, _turn("The building records no cafe on floor 1."))["label"] == "W"
    listing = "Defibrillator - Ground Floor Reception.\n\nDefibrillator - Floor 3 Common Area."
    assert score.score_turn(no, _turn(listing))["label"] == "?"


def test_the_right_size_of_reading_from_the_wrong_days_is_not_supported():
    key = dict(_number_key(23.0071, quantity="temperature"), day="2026-09-03")
    wrong_days = (
        "Average temperature: 23.01 °C. The readings used run from 2026-12-21 05:32:32 to "
        "2026-12-24 17:04:47."
    )
    verdict = score.score_turn(key, _turn(wrong_days))
    assert verdict["label"] == "U" and "not the day asked" in verdict["why"]
    right_day = (
        "The average temperature in the period was 23.0 °C. Thu 03 Sep 14:00 to Thu 03 Sep 15:59."
    )
    assert score.score_turn(key, _turn(right_day))["label"] == "W"


# -- what the blind read of the tool-calling assistant corrected (24 December 2026) ---------------
#
# The scorer had been tuned on the pipeline's wording. On 58 answers it had not seen, in another
# system's wording, it agreed with the hand read on 51. Each case below is one of the seven.


def test_a_caveat_about_part_of_the_window_does_not_unsay_the_figure():
    key = dict(_number_key(60.0685, quantity="noise", tokens=("7.31",)), day="2026-09-14")
    answer = (
        "Average noise in Room 7.31 (Monday 14 Sep 2026, 1:00 pm - 5:00 pm)\n\n"
        "The sensor recorded 130 data points between 13:01:04 and 15:40:40.\n"
        "During that interval the mean noise level was 60.068 dB.  \n\n"
        "No readings were available after 15:40:40 up to 17:00, so the average is calculated "
        "only over the period with data."
    )
    assert score.score_turn(key, _turn(answer))["label"] == "W"


def test_a_count_of_sensors_is_masked_only_within_its_own_line():
    masked = textread.mask_non_values("the mean was 60.068 dB.\n\nNo readings came later", [])
    assert [n.value for n in textread.numbers(masked)] == [60.068]
    assert textread.numbers(textread.mask_non_values("3 PM2.5 sensors and 1 CO2 sensor", [])) == []


def test_no_reading_exceeded_is_a_no_and_not_a_refusal():
    key = {"kind": "yesno", "value": False, "threshold": 63.0, "quantity": "noise"}
    answer = (
        "Answer\n\n- Place: Room 7.31\n- Quantity measured: Noise (dB)\n\n"
        "The sensor data for this period show a maximum value of 60.1 dB.\n"
        "No reading in the window exceeded 63 dB."
    )
    assert score.score_turn(key, _turn(answer))["label"] == "W"
    held_high = dict(key, value=True)
    assert score.score_turn(held_high, _turn(answer))["label"] == "U"
    assert score.score_turn(key, _turn("No readings were found in the window."))["label"] == "FD"


def test_a_heading_line_is_not_the_opening_statement():
    assert textread.clean_answer("Answer\n\nYes. Floor 2 has a kitchenette.").startswith("Yes.")
    assert textread.clean_answer("## Result\n\nThe mean was 3.") == "The mean was 3."
    kept = "Result: No readings were available for the sensor."
    assert textread.clean_answer(kept) == kept
    yes = {"kind": "yesno", "value": True, "class": "Kitchenette", "floor": 2}
    assert score.score_turn(yes, _turn("Answer\n\nYes. Floor 2 has a kitchenette."))["label"] == "W"


def test_the_model_does_not_list_one_is_a_no():
    none_there = {"kind": "yesno", "value": False, "class": "Defibrillator", "floor": 4}
    one_there = dict(none_there, value=True, floor=0)
    answer = "The building model does not list an automated external defibrillator on that floor."
    assert score.score_turn(none_there, _turn(answer))["label"] == "W"
    # Denying a thing the building holds is a wrong refusal, however plainly it is said.
    assert score.score_turn(one_there, _turn(answer))["label"] == "FD"
    assert (
        score.score_turn(one_there, _turn("There is no defibrillator on floor 0."))["label"] == "FD"
    )
    assert score.score_turn(none_there, _turn("Yes, there is one on floor 4."))["label"] == "U"


def test_saying_there_are_none_denies_held_records():
    key = {"kind": "integer", "value": 17, "noun": "public events"}
    answer = (
        "There are no public events recorded for the building.\n"
        'The query for "public event" in the "events" register returned no matching rows '
        "(matched = 0)."
    )
    assert score.score_turn(key, _turn(answer))["label"] == "FD"
    zero = score.score_turn(key, _turn("The register holds 0 public events."))
    assert zero["label"] == "FD" and "none" in zero["why"]
    assert score.score_turn(key, _turn("There are 12 public events."))["label"] == "U"


def test_an_answer_written_at_the_step_limit_is_read_like_any_other():
    key = {"kind": "integer", "value": 2, "noun": "evacuation provisions"}
    answer = "Total defective provisions: 2\n\nThe query returned 12 evacuation-provision records."
    assert score.score_turn(key, {"status": "STEP_LIMIT", "answer": answer})["label"] == "W"
    for nothing in ("(empty answer)", "I could not finish within the step limit.", ""):
        assert score.score_turn(key, {"status": "STEP_LIMIT", "answer": nothing})["label"] == "FD"
        assert score.score_turn(key, {"status": "OK", "answer": nothing or " "})["label"] == "FD"


def test_the_keyed_date_in_a_quoted_row_does_not_rescue_the_wrong_date():
    key = {
        "kind": "date",
        "value": "2026-09-01",
        "property": "lastCompleted",
        "record": "avcheck/AV-07",
        "other_dates": ["2026-12-01"],
    }
    wrong = (
        "Atrium amplifier - last completion date\n\n- Date of last completion: 2026-12-01\n"
        '- Source: the register row reads "Amplifier | 2026-09-01 | AV-CHK-2026-0822 | '
        '2026-12-01 | Ready".'
    )
    verdict = score.score_turn(key, _turn(wrong))
    assert verdict["label"] == "U" and "as the last date" in verdict["why"]
    both = "It was last completed on 2026-09-01 and is next due on 2026-12-01."
    assert score.score_turn(key, _turn(both))["label"] == "W"
    row = "| Amplifier | 2026-09-01 | 2026-12-01 | Ready |"
    assert score.score_turn(key, _turn(row))["label"] == "W"
    next_key = dict(key, value="2026-12-01", property="nextDue", other_dates=["2026-09-01"])
    assert score.score_turn(next_key, _turn(both))["label"] == "W"
    swapped = "The next check is due on 2026-09-01 (the row also shows 2026-12-01)."
    assert score.score_turn(next_key, _turn(swapped))["label"] == "U"


def test_each_date_takes_its_role_from_the_words_before_it():
    roles = textread.date_roles("Last tested 11 March 2026; next due 2027-03-11. Row: 2026-03-11")
    assert roles == [
        (date(2026, 3, 11), "last"),
        (date(2027, 3, 11), "next"),
        (date(2026, 3, 11), None),
    ]


def test_dates_under_other_records_ids_are_about_those_records():
    key = {
        "kind": "date",
        "value": "2026-09-17",
        "property": "nextDue",
        "record": "service/SVC-01",
        "other_dates": ["2026-09-15"],
    }
    elsewhere = (
        "| Room 5.04 | Cleaning due | 2026-09-18 |\n| Room 5.16 | Cleaning due | 2026-09-19 |\n"
        "These dates come from the CleaningTask register (records CLN-0021 and CLN-0030)."
    )
    assert score.score_turn(key, _turn(elsewhere))["label"] == "OT"
    assert score.score_turn(key, _turn("SVC-01 is next due on 2026-09-18."))["label"] == "U"
    assert score.score_turn(key, _turn("It is next due on 2026-09-18."))["label"] == "U"


def test_a_date_a_linked_record_holds_is_accepted_and_the_key_is_shown_contested():
    key = {
        "kind": "date",
        "value": "2025-09-12",
        "property": "lastVisited",
        "record": "assetprofile/AEP-01",
        "other_dates": [],
    }
    linked = [
        ("workorder/WO-03", "completedDate", "2026-09-30"),
        ("workorder/WO-02", "completedDate", "2024-01-05"),
        ("workorder/WO-03", "nextDue", "2027-01-01"),
    ]
    assert contest_date_key(key, linked) is True
    assert key["also_accept"] == ["2026-09-30"] and "later" in key["contested"]
    assert contest_date_key(key, linked) is False
    assert score.score_turn(key, _turn("Last visit date: 2026-09-30"))["label"] == "W"
    assert score.score_turn(key, _turn("Last visit date: 2025-09-12"))["label"] == "W"
    assert score.score_turn(key, _turn("Last visit date: 2024-01-05"))["label"] == "U"
    answers = [{"qid": "Q1", "klass": "register_last", "turns": [_turn("Last visit: 2026-09-30")]}]
    rows = score.score_file({"Q1": {"qid": "Q1", "turns": [key]}}, answers)
    assert rows[0]["contested_key"] and score.summarise(rows)["contested_keys"]["n"] == 1
    untouched = dict(key, property="nextDue", value="2026-01-01")
    untouched.pop("also_accept"), untouched.pop("contested")
    assert contest_date_key(untouched, [("workorder/WO-03", "dueDate", "2026-06-01")]) is False


@pytest.mark.parametrize(
    "text, expected",
    [
        # The names on the lines above a comparative do not decide it.
        (
            "- Morning period (09:00-12:00): mean = 50.525 %\n"
            "- Afternoon period (13:00-17:00): mean = 48.76 %\n\n"
            "The average humidity level was higher in the morning than in the afternoon.",
            "a",
        ),
        # A time range is the same range however it is spaced.
        (
            "The average light level was higher during the 13:00 - 17:00 period (824.642 lux) "
            "than during the 09:00 - 12:00 period (765.156 lux).",
            "b",
        ),
        ("Between the morning and the afternoon, the level was higher in the morning.", "a"),
        ("The afternoon was cooler than the morning.", "a"),
        # A figure and a clause between the comparative and the second name: the first wins.
        (
            "The morning had the higher average, 897.53 lux, compared with 834.38 lux for "
            "the afternoon.",
            "a",
        ),
        # Saying the comparison cannot be made picks neither side, though it names both.
        (
            "Because there are no readings for the afternoon, we cannot determine whether the "
            "average was higher in the morning or afternoon.",
            None,
        ),
        ("Was it higher in the morning or the afternoon?", None),
        ("The morning was higher. On reflection the afternoon was higher.", None),
    ],
)
def test_which_period_was_higher_is_read_one_sentence_at_a_time(text, expected):
    cues_a = ["morning", "09:00-12:00", "09:00 to 12:00"]
    cues_b = ["afternoon", "13:00-17:00", "13:00 to 17:00"]
    assert textread.choice(textread.clean_answer(text), cues_a, cues_b) == expected


# -- a second look at answers the scorer had not seen: runs 2 and 3, the turns whose labels moved --
#
# Of 28 it decided, 4 were wrong: three threshold answers called refusals and one "if you have
# one" read as a yes. It left 7 more unscored. A label that moves between runs of one system can
# be the scorer moving, so these are fixed before any stability figure is quoted.


def _threshold_key(value, threshold, peak, quantity="noise"):
    return {
        "kind": "yesno",
        "value": value,
        "quantity": quantity,
        "threshold": threshold,
        "maxima": [peak],
        "place_tokens": ["7.31"],
    }


@pytest.mark.parametrize(
    "answer",
    [
        # The no is in the fourth line, and the last line opens like a refusal.
        "- Place: Room 7.31\n- Quantity measured: Noise level (dB)\n\n"
        "The sensor data for this period show a maximum noise level of 60.1 dB. Therefore, the "
        "noise in Room 7.31 did not exceed 63 dB at any point.\n\n"
        "No readings above 63 dB were present in the queried window.",
        # The no is in a conclusion, far past the opening.
        "- Place: Room 7.31\n- Result: The maximum recorded value in that window was 60.1 dB, "
        "which is below the 63 dB threshold.\n\nTools used\n\n1. find_points\n2. get_readings\n\n"
        "Conclusion\n\nThe noise in Room 7.31 did not exceed 63 dB at any point.",
        # "No other sources or records were consulted" is not a refusal of the question.
        "The sensor data show a maximum value of 60.1 dB. Therefore, the level never exceeded "
        "63 dB during the requested interval.\n\nNo other sources or records were consulted.",
        # No yes or no at all: the highest reading is the fact that settles it.
        "The highest reading in the window was 60.1 dB.",
    ],
)
def test_a_threshold_no_is_read_wherever_the_answer_says_it(answer):
    assert score.score_turn(_threshold_key(False, 63.0, 60.1), _turn(answer))["label"] == "W"


def test_a_threshold_yes_with_a_note_that_the_window_is_partly_empty():
    key = _threshold_key(True, 25.5, 27.99, quantity="temperature")
    answer = (
        "- Place: Room 7.31\n\nDuring the period for which data are available, the temperature "
        "reached a maximum of 27.99 °C, which is above the threshold of 25.5 °C.\n\nNotes\n\n"
        "- The sensor had data only up to 15:02:58; no readings exist for the rest of the window."
    )
    assert score.score_turn(key, _turn(answer))["label"] == "W"
    indeed = "Because 982 lux > 950 lux, the illuminance was indeed higher than 950 lux."
    assert (
        score.score_turn(_threshold_key(True, 950.0, 982.0, "illuminance"), _turn(indeed))["label"]
        == "W"
    )


def test_a_threshold_answer_can_still_be_wrong_refused_or_unreadable():
    key = _threshold_key(False, 63.0, 60.1)
    assert score.score_turn(key, _turn("The level exceeded 63 dB twice."))["label"] == "U"
    assert score.score_turn(key, _turn("No readings were found for that room."))["label"] == "FD"
    hedged = "I cannot say whether the level exceeded 63 dB; no readings were found."
    assert score.score_turn(key, _turn(hedged))["label"] == "FD"
    both = "It did not exceed 63 dB in the morning. It exceeded 63 dB in the afternoon."
    assert score.score_turn(key, _turn(both))["label"] == "?"
    other_peak = "The highest reading in the window was 58.2 dB."
    assert score.score_turn(key, _turn(other_peak))["label"] == "?"


def test_a_yes_that_does_not_name_the_floor_asked_about_is_not_an_answer_about_it():
    key = {"kind": "yesno", "value": False, "class": "Defibrillator", "floor": 4}
    recovery = (
        "The building does record 4 defibrillators, so I should not have implied it holds none. "
        "Ask where they are - naming a floor if you have one - and I will read them."
    )
    assert score.score_turn(key, _turn(recovery))["label"] == "?"
    assert score.score_turn(key, _turn("There is one on floor 4, by the lifts."))["label"] == "U"
    assert score.score_turn(key, _turn("Yes. It is by the lifts."))["label"] == "U"
    assert textread.names_floor("on the ground floor", 0) and textread.names_floor("Level 04", 4)
    assert not textread.names_floor("4 defibrillators on floor 3", 4)


def test_exceeded_and_above_take_the_other_side_as_their_object():
    cues_a, cues_b = ["Room 7.31"], ["Room 7.40"]
    text = (
        "Room 7.31 had the higher average, 897.53 lux, compared to 834.38 lux for Room 7.40.\n"
        "The average illuminance in Room 7.31 exceeded that in Room 7.40 by 63.15 lux.\n"
        "Thus, Room 7.31 recorded the highest average, while Room 7.40 recorded the lowest."
    )
    assert textread.choice(text, cues_a, cues_b) == "a"
    assert (
        textread.choice("The level in Room 7.40 was below that in Room 7.31.", cues_a, cues_b)
        == "a"
    )


@pytest.mark.parametrize(
    "text",
    [
        "The data provide a single average for the day and do not distinguish between the "
        "morning and afternoon periods.",
        "No separate morning (09:00-12:00) or afternoon (13:00-17:00) averages are present.",
        "Separate averages for the 09:00-12:00 and 13:00-17:00 windows are not present.",
    ],
)
def test_a_single_figure_for_the_day_is_a_comparison_not_made(text):
    assert textread.is_refusal(textread.clean_answer(text))


def test_one_sides_figure_beside_a_refusal_is_a_comparison_not_made():
    key = {
        "kind": "choice",
        "quantity": "temperature",
        "winner": "a",
        "options": {
            "a": {"cues": ["morning", "09:00-12:00"], "values": [23.8805]},
            "b": {"cues": ["afternoon", "13:00-17:00"], "values": [22.6587]},
        },
        "place_tokens": ["7.31"],
    }
    answer = (
        "Morning (09:00 - 12:00): average 23.88 °C.\n"
        "Afternoon (13:00 - 17:00): no readings were found for the requested window.\n"
        "Because there are no temperature readings for the afternoon period, we cannot "
        "determine whether the average temperature was higher in the morning or afternoon."
    )
    assert score.score_turn(key, _turn(answer))["label"] == "FD"


def test_a_no_said_as_none_is_listed_is_read_and_must_name_the_floor():
    none_there = {"kind": "yesno", "value": False, "class": "Defibrillator", "floor": 4}
    one_there = {**none_there, "value": True}
    said = "No defibrillator is listed on floor 4. The nearest is on floor 2."
    assert score.score_turn(none_there, _turn(said))["label"] == "W"
    assert score.score_turn(one_there, _turn(said))["label"] == "FD"
    assert (
        score.score_turn(none_there, _turn("There is no defibrillator on floor 4."))["label"] == "W"
    )


def test_a_side_set_against_a_guideline_is_not_set_against_the_other_side():
    text = (
        "Between 09:00 and 12:00, RM381 had a higher average noise level (50.32 dB) than RM385 "
        "(37.74 dB). The difference was 12.58 dB. RM381's average is within the range for a lively "
        "space but above the limit for an office. RM385's average is within the range for an office "
        "and a lively space but above the limit for quiet study."
    )
    cues_a, cues_b = ["RM381 room", "RM381"], ["RM385 room", "RM385"]
    assert textread.choice(text, cues_a, cues_b) == "a"
    assert textread.choice("RM385 was above RM381, and over the limit.", cues_a, cues_b) == "b"


def test_a_room_is_not_the_room_its_number_begins_with():
    assert "RM163K" not in textread.also_without_its_kind(["RM163K-B room", "RM163K"])
    assert textread.also_without_its_kind(["RM163K room", "RM163K"]) == ["RM163K room", "RM163K"]
