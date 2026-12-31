# -*- coding: utf-8 -*-
"""Is it too warm, and is that normal: the loop is given what a reading is measured against."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from orchestrator.services.agent import judgement, loop
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Bucket, Newest
from tests.test_agent_toolbox import (  # noqa: F401 - the fixtures are used by name
    NOW,
    WINDOW,
    Policy,
    Reader,
    box,
    call,
    fresh_copies,
    graph,
    stat,
)

pytestmark = pytest.mark.unit


def test_an_average_of_noughts_and_ones_is_a_share_of_the_time():
    assert (
        "share of the time" in judgement.on_or_off({"unit": "binary", "average": 0.9})["read_this"]
    )
    assert judgement.on_or_off({"unit": "binary", "value": 1.0}) == {}
    assert judgement.on_or_off({"unit": "ppm", "average": 0.9}) == {}
    assert judgement.is_a_state("door contact", None) and not judgement.is_a_state("people", None)


@pytest.mark.parametrize(
    "readings, outside, begins",
    [
        ([10, 20, 12, 18, 19], "3 of 5", "h3"),
        ([18, 20], "2 of 2", "h0, or longer: that is where these readings begin"),
        ([18, 10], "1 of 2", None),
        ([10, 11], "0 of 2", None),
    ],
)
def test_since_when_a_reading_is_outside_its_range(readings, outside, begins):
    rows = [{"when": f"h{i}", "average": v} for i, v in enumerate(readings)]
    said = judgement.since({"to": 15.0}, rows, "average")
    assert said["slices_outside_it"] == outside
    assert said.get("outside_it_without_a_break_since") == begins


MINE = {"place": "Room 7.31", "quantity": "temperature"}


class ByWeek(Reader):
    """A different average for every window, given by the day the window starts (UTC)."""

    def __init__(self, by_day):
        super().__init__()
        self.by_day, self.windows = by_day, []

    async def stats(self, points, start, end, above=None):
        self.windows.append((start, end))
        mean = self.by_day.get(start.strftime("%m-%d"))
        return self._of(points, {} if mean is None else {"00000001": stat(mean)})


# ------------------------------------------------------------------ the recommended range
def test_the_range_is_the_one_the_other_lanes_use():
    from orchestrator.services.aggregate_lane import cited_threshold

    for quantity, unit in (("temperature", "°C"), ("humidity", "%"), ("co2", "ppm")):
        limit = cited_threshold(quantity)
        held = judgement.recommended(quantity, unit, {})
        assert (held["to"], held["source"]) == (limit.value, limit.source or limit.standard)


@pytest.mark.parametrize(
    "value, where", [(19.0, "below it"), (22.0, "inside it"), (27.5, "above it")]
)
def test_a_reading_says_where_it_lies(box, value, where):  # noqa: F811
    result = call(box(Reader(newest={"00000001": Newest(value, NOW)})), "read_now", **MINE)
    assert result["recommended_range"]["value_is"] == where
    assert result["recommended_range"]["source"]


def test_a_period_is_judged_on_its_average_and_on_its_extremes(box):  # noqa: F811
    reader = Reader(stats={"00000001": stat(24.0, 21.0, 27.0)})
    held = call(box(reader), "read_period", **MINE, **WINDOW)["recommended_range"]
    assert (held["average_is"], held["highest_is"], held["lowest_is"]) == (
        "inside it", "above it", "inside it",
    )  # fmt: skip


def test_every_lookup_of_a_reading_says_the_range(box):  # noqa: F811
    """ "What was it like an hour ago?" was read over time, which gave no limit; the answer
    repeated the one of the turn before and was dropped for a figure no lookup returned."""
    reader = Reader(
        stats={"00000001": stat(24.0), "00000003": stat(27.0)},
        buckets={"00000001": [Bucket(0, 60, 24.0), Bucket(1, 60, 27.0)]},
    )
    hourly = call(box(reader), "read_over_time", **MINE, **WINDOW, every="hour")
    held = hourly["recommended_range"]
    assert (held["highest_is"], held["lowest_is"]) == ("above it", "inside it")
    ranked = call(box(reader), "rank_places", quantity="temperature", **WINDOW)
    assert ranked["recommended_range"]["source"] == held["source"]
    sides = [{"place": p, **WINDOW} for p in ("Room 7.31", "Room 7.32")]
    compared = call(box(reader), "compare", quantity="temperature", sides=sides)
    ranges = [s["recommended_range"] for s in compared["sides"] if s["status"] == "ok"]
    assert ranges and all(r["source"] == held["source"] for r in ranges)


def test_coarse_dust_has_a_limit_with_its_source():
    held = judgement.recommended("pm10", "µg/m³", {"value": 30.0})
    assert held["to"] == 50.0 and held["value_is"] == "inside it" and "WELL" in held["source"]


def test_a_quantity_with_no_limit_has_none():
    assert judgement.recommended("occupancy", "people", {"value": 60.0}) is None
    assert judgement.recommended("temperature", "ppm", {"value": 295.0}) is None


@pytest.mark.parametrize("label", ["Outdoor temperature", "Supply air temperature", "Hot water"])
def test_a_machine_and_the_outside_are_not_judged_as_rooms(label):
    from orchestrator.services.agent import catalogue as cat

    room = cat.Match(cat.FOUND, "x", [cat.Place("urn:x", "room", "x")])
    point = cat.Point("urn:p", label, ("Temperature_Sensor",), "u", "s", "", ())
    detail = {}
    spec = type("S", (), {"name": "temperature"})()
    tb.Toolbox._add_range(detail, room, point, [spec], "°C", {"value": 60.0})
    assert not detail


# ------------------------------------------------------------------ what is usual
def test_a_period_is_compared_with_the_same_hours_of_the_weeks_before(box):  # noqa: F811
    reader = ByWeek({"08-11": 25.0, "08-04": 22.0, "07-28": 22.4, "07-21": 21.6, "07-14": 23.0})
    result = call(box(reader), "compare_with_usual", **MINE, **WINDOW)
    assert result["average"] == 25.0
    assert (result["usual_lowest"], result["usual_highest"]) == (21.6, 23.0)
    assert result["usual_average"] == 22.25 and result["difference_from_usual_average"] == 2.75
    assert result["this_is"] == "higher than in every one of the 4 earlier periods"
    assert result["usual_is_read_from"] == "the same hours on 4 earlier Tuesdays"
    first = result["earlier_periods"][0]
    assert (first["from"], first["to"]) == ("2026-08-04 09:00", "2026-08-04 12:00")


def test_a_figure_among_the_others_is_not_called_unusual(box):  # noqa: F811
    reader = ByWeek({"08-11": 22.0, "08-04": 21.0, "07-28": 23.0})
    result = call(box(reader), "compare_with_usual", **MINE, **WINDOW)
    assert result["this_is"] == "within the range of the earlier periods"
    assert "2 earlier Tuesdays" in result["usual_is_read_from"]


def test_one_earlier_week_does_not_make_a_habit(box):  # noqa: F811
    result = call(
        box(ByWeek({"08-11": 25.0, "08-04": 21.0})), "compare_with_usual", **MINE, **WINDOW
    )
    # An answer that says so has found that nothing is held, and is not one that found nothing.
    assert result["status"] == tb.NO_ROWS and result["this_is"] == "not comparable"
    assert result["average"] == 25.0
    assert "usual_average" not in result


def test_with_nothing_in_the_period_itself_there_is_nothing_to_compare(box):  # noqa: F811
    result = call(
        box(ByWeek({"08-04": 21.0, "07-28": 22.0})), "compare_with_usual", **MINE, **WINDOW
    )
    assert result["status"] == tb.NO_ROWS


def test_left_out_the_period_is_the_last_hour(box):  # noqa: F811
    reader = ByWeek({"08-12": 25.0, "08-05": 22.0, "07-29": 22.0})
    result = call(box(reader), "compare_with_usual", **MINE)
    assert reader.windows[0] == (NOW - timedelta(hours=1), NOW)
    assert result["this_is"].startswith("higher")


def test_an_afternoon_that_is_not_over_is_set_beside_as_much_of_the_others(box):  # noqa: F811
    """At ten, "is it usually busy in the morning?" is about nine to ten on every one of them."""
    reader = ByWeek({"08-12": 25.0, "08-05": 22.0, "07-29": 22.0})
    asked = {"start": "2026-08-12T09:00", "end": "2026-08-12T12:00"}
    result = call(box(reader), "compare_with_usual", **MINE, **asked)
    assert {b - a for a, b in reader.windows} == {NOW - reader.windows[0][0]}
    assert "not over" in result["so_far"]
    assert "so_far" not in call(
        box(ByWeek({"08-11": 25.0})), "compare_with_usual", **MINE, **WINDOW
    )


def test_a_gap_in_the_readings_is_read_past(box):  # noqa: F811
    """After a month without readings "is that more than usual?" got "no earlier week exists"."""
    reader = ByWeek({"08-11": 25.0, "07-07": 21.0, "06-30": 22.0})
    result = call(box(reader), "compare_with_usual", **MINE, **WINDOW)
    assert result["usual_average"] == 21.5
    assert "between 2026-06-30 and 2026-07-07: the weeks left out" in result["usual_is_read_from"]


def test_nine_oclock_stays_nine_oclock_when_the_clocks_change(box):  # noqa: F811
    """The last Sunday of March: 09:00 is 09:00 UTC the week before and 08:00 UTC after."""
    reader = ByWeek({"03-31": 21.0, "03-24": 21.0, "03-17": 21.0})
    call(
        box(reader), "compare_with_usual", **MINE, start="2026-03-31T09:00", end="2026-03-31T12:00"
    )
    assert [w[0].hour for w in reader.windows[:2]] == [8, 9]


def test_a_long_period_is_not_compared_with_part_of_itself():
    start, end = datetime(2026, 8, 1), datetime(2026, 8, 11)
    assert all(b <= start for _, b in judgement.earlier(start, end))


def test_the_policy_is_asked_for_the_earlier_weeks_as_well(box):  # noqa: F811
    policy = Policy()
    call(box(ByWeek({"08-11": 22.0, "08-04": 21.0, "07-28": 21.0}), policy=policy), "compare_with_usual", **MINE,
         **WINDOW)  # fmt: skip
    ages = [a["age"] for a in policy.asked]
    assert len(ages) == 5 and max(ages) > 28 * 24 * 60
    refused = call(box(ByWeek({"08-11": 22.0}), policy=Policy(refuse="k-anonymity")),
                   "compare_with_usual", **MINE, **WINDOW)  # fmt: skip
    assert refused["status"] == tb.NOT_PERMITTED


def test_the_loop_is_told_how_to_judge():
    assert "recommended_range" in loop.SYSTEM_PROMPT and "compare_with_usual" in loop.SYSTEM_PROMPT


def test_a_large_total_is_written_as_a_person_writes_it():
    """A week of water was said to be 6.703e+04 L (BUG-2167)."""
    said = judgement.in_words(67034.2, "L", {"usual_average": 59173.0}, "two earlier weeks")
    assert "67,034 L" in said and "59,173 L" in said and "7,861 L above" in said
    assert "e+" not in said


@pytest.mark.parametrize(
    "value, written", [(21.532, "21.53"), (0.0, "0"), (999.96, "1000"), (1234.5, "1,234")]
)
def test_figures_keep_four_digits_until_a_thousand(value, written):
    assert judgement.plain(value) == written


def test_a_difference_of_nothing_is_no_figure():
    """BUG-2412: "0.01496 ppm below the usual 688.7 ppm"."""
    stands = judgement.against(688.71, [688.64, 688.81])
    assert "difference_from_usual_average" not in stands
    assert stands["this_is"] == "about the same as in each of the 2 earlier periods"
    said = judgement.in_words(688.71, "ppm", stands, "2 earlier weeks")
    assert "about the same as the usual" in said and "0.0" not in said
    apart = judgement.against(720.0, [688.64, 688.81])
    assert round(apart["difference_from_usual_average"], 1) == 31.3
    assert "above the usual" in judgement.in_words(720.0, "ppm", apart, "2 earlier weeks")


def _part(name, to, **where):
    held = {"to": to, "unit": "u", **{f"{k}_is": f"{v} it" for k, v in where.items()}}
    return {
        "quantity": name,
        "highest_room": {"room": "a", "value": 23.0},
        "lowest_room": {"room": "b", "value": 17.0},
        "recommended_range": held,
    }


def test_the_verdict_on_the_air_says_which_reading_is_over_and_how_widely():
    """PM2.5 was over its limit in every room, and was told as "a few rooms"."""
    got = judgement.all_in_all(
        [
            _part("pm25", 15.0, average="above", highest_room="above", lowest_room="above"),
            _part("tvoc", 20.0, average="above", highest_room="above", lowest_room="inside"),
            _part("co2", 22.0, average="inside", highest_room="above", lowest_room="inside"),
            _part("co", 90.0, average="inside", highest_room="inside", lowest_room="inside"),
            {"quantity": "no2", "average_of_rooms": 24.0},
        ]
    )
    assert "pm25 is above the recommended 15 u in every room (17 to 23)" in got["verdict"]
    assert "tvoc is above the recommended 20 u on average" in got["verdict"]
    assert "co2 is above the recommended 22 u only in some rooms" in got["verdict"]
    assert got["as_recommended"] == ["co"] and got["no_limit_is_held_for"] == ["no2"]


def test_the_verdict_on_one_room_and_on_good_air():
    one = {"quantity": "pm25", "value": 22.0}
    held = {"to": 15.0, "unit": "u", "value_is": "above it"}
    got = judgement.all_in_all([{**one, "recommended_range": held}])
    assert got["verdict"].endswith("pm25 is above the recommended 15 u (22.0)")
    fine = judgement.all_in_all([{**one, "recommended_range": {**held, "value_is": "inside it"}}])
    assert fine == {"verdict": "all that can be judged is as recommended"}
    assert judgement.all_in_all([one]) == {}
