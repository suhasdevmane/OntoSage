"""Two clock windows written out on one day are compared as two periods.

Plan of 24 December 2026, W1. The keyed benchmark asked, in three phrasings, whether a room's
average was higher in the morning or the afternoon of a named day, with both windows written
out. The pipeline answered 0 of 9: one window was fetched and its mean was called the day's.
Every question below is invented; none is a benchmark question.
"""

import asyncio

import pytest

from orchestrator.services import comparison_lane as lane
from orchestrator.services import comparison_windows as cw
from orchestrator.services import requested_interval as ri
from orchestrator.services.aggregate_lane import parse_intent

pytestmark = pytest.mark.unit

TZ = "Europe/London"  # British Summer Time in August: 09:00 local is 08:00 on the stores' clock
Q_PARTS = (
    "On 11 August 2026, was the average temperature in Room 7.31 higher in the morning "
    "(09:00 to 12:00) or in the afternoon (13:00 to 17:00)?"
)
Q_LEAD = (
    "Morning (09:00-12:00) or afternoon (13:00-17:00): when was the average humidity level in "
    "Room 7.31 higher on 2026-08-11?"
)
Q_BARE = (
    "For Room 7.31 on 11 Aug 2026, compare the average light level from 09:00 to 12:00 with "
    "13:00 to 17:00. Which period was higher?"
)


@pytest.fixture
def clock_windows_on(monkeypatch):
    monkeypatch.setattr(cw, "_clock_windows_enabled", lambda: True)


# --- reading two windows out of one sentence ------------------------------------------------


@pytest.mark.parametrize("question", [Q_PARTS, Q_LEAD, Q_BARE])
def test_two_written_windows_on_one_day_are_read_in_the_order_written(question):
    windows = ri.clock_windows_of_one_day(question, TZ)
    assert [w[:2] for w in windows] == [
        ("2026-08-11 08:00:00", "2026-08-11 10:59:59"),
        ("2026-08-11 12:00:00", "2026-08-11 15:59:59"),
    ]
    assert [w[2:] for w in windows] == [(540, 720), (780, 1020)]


def test_twelve_hour_clock_times_are_read():
    windows = ri.clock_windows_of_one_day(
        "CO2 in Room 7.31 on 11 August 2026: 9am to 12pm against 1pm to 5pm?", TZ
    )
    assert [w[2:] for w in windows] == [(540, 720), (780, 1020)]


def test_a_named_day_without_a_date_is_read_by_its_owner():
    from datetime import datetime

    windows = ri.clock_windows_of_one_day(
        "Yesterday, was Room 7.31 warmer from 09:00 to 12:00 or from 13:00 to 17:00?",
        TZ,
        now=datetime(2026, 8, 12, 10, 0),
    )
    assert windows and windows[0][0] == "2026-08-11 08:00:00"


@pytest.mark.parametrize(
    "question",
    [
        # one window: the single-window reader's question, unchanged
        "What was the average temperature in Room 7.31 on 11 August 2026 from 09:00 to 12:00?",
        # three windows: which two are meant is a guess
        "On 11 August 2026 compare 09:00 to 10:00, 11:00 to 12:00 and 13:00 to 14:00 in Room 7.31.",
        # overlapping windows share readings
        "On 11 August 2026, was Room 7.31 warmer from 09:00 to 13:00 or from 12:00 to 17:00?",
        # a window that runs backwards
        "On 11 August 2026, was Room 7.31 warmer from 12:00 to 09:00 or from 13:00 to 17:00?",
        # no day at all
        "Was Room 7.31 warmer from 09:00 to 12:00 or from 13:00 to 17:00?",
        # a month is not one day
        "In August 2026, was Room 7.31 warmer from 09:00 to 12:00 or from 13:00 to 17:00?",
        # two days are two days
        "Was Room 7.31 warmer on 11 August 2026 from 09:00 to 12:00 or on 12 August 2026 "
        "from 13:00 to 17:00?",
    ],
)
def test_anything_that_would_be_a_guess_is_refused(question):
    assert ri.clock_windows_of_one_day(question, TZ) is None


# --- the pair ----------------------------------------------------------------------------------


@pytest.mark.parametrize("question", [Q_PARTS, Q_LEAD, Q_BARE])
def test_with_the_flag_off_nothing_is_paired(question):
    assert cw.clock_pair(question, TZ) is None
    assert cw.resolve_pair(question, None, None, TZ) is None


def test_the_flag_is_off_unless_set():
    from shared.config import Settings

    assert Settings.model_fields["COMPARISON_CLOCK_WINDOWS_ENABLED"].default is False


def test_the_periods_carry_the_readers_own_names(clock_windows_on):
    pair = cw.resolve_pair(Q_PARTS, None, None, TZ)
    assert pair.named_parts and not pair.shifted
    assert pair.part_names == ("the morning", "the afternoon")
    assert pair.current.label == "the morning, Tue 11 Aug 09:00–12:00 (building time)"
    assert pair.baseline.label == "the afternoon, Tue 11 Aug 13:00–17:00 (building time)"
    assert (pair.current.start, pair.current.end) == ("2026-08-11 08:00:00", "2026-08-11 10:59:59")


def test_windows_with_no_name_are_called_by_their_hours(clock_windows_on):
    pair = cw.clock_pair(Q_BARE, TZ)
    assert pair.part_names == ("09:00–12:00", "13:00–17:00")
    assert pair.current.label == "Tue 11 Aug 09:00–12:00 (building time)"


def test_one_name_for_both_windows_names_neither(clock_windows_on):
    pair = cw.clock_pair(
        "On 11 August 2026 in the morning, was Room 7.31 warmer from 08:00 to 09:00 or "
        "from 10:00 to 11:00?",
        TZ,
    )
    assert pair.part_names == ("08:00–09:00", "10:00–11:00")


@pytest.mark.parametrize("question", [Q_PARTS, Q_LEAD, Q_BARE])
def test_each_period_is_asked_a_question_the_lane_reads_as_a_mean(clock_windows_on, question):
    asked = cw.clock_pair(question, TZ).lane_question
    intent = parse_intent(asked)
    assert intent is not None and intent.stat == "mean", asked
    assert "7.31" in asked  # the place stays: the lane groups by it
    for gone in ("09:00", "13:00", "morning", "afternoon", "higher", "compare", "Which"):
        assert gone not in asked, asked


def test_a_question_with_no_statistic_is_asked_as_an_average(clock_windows_on):
    asked = cw.clock_pair(
        "On 11 August 2026, was Room 7.31 warmer from 09:00 to 12:00 or from 13:00 to 17:00?", TZ
    ).lane_question
    assert asked.startswith("What was the average of ") and parse_intent(asked).stat == "mean"


def test_a_peak_stays_a_peak(clock_windows_on):
    asked = cw.clock_pair(
        "On 11 August 2026, was the peak CO2 in Room 7.31 higher from 09:00 to 12:00 or "
        "from 13:00 to 17:00?",
        TZ,
    ).lane_question
    assert parse_intent(asked).stat == "max"


def test_how_often_it_paired_is_counted(clock_windows_on):
    before = cw.clock_pair_counts()["paired"]
    cw.clock_pair(Q_PARTS, TZ)
    assert cw.clock_pair_counts()["paired"] == before + 1


# --- the answer --------------------------------------------------------------------------------


def _answer(mean, readings, stat="mean", place="Room 7.31", unit="°C", quantity="temperature"):
    return {
        "aggregate": {
            "stat": stat,
            "group": "room",
            "unit": "",
            "figure_unit": unit,
            "quantity": quantity,
        },
        "figures": {
            f"{place} figure": mean,
            f"{place} mean": mean,
            f"{place} peak": mean + 2,
            f"{place} readings": readings,
            f"{place} sensors": 1.0,
            "sensors requested": 1.0,
        },
    }


def _pair(clock_windows_on_fixture=None, question=Q_PARTS):
    return cw.clock_pair(question, TZ)


def test_the_answer_names_the_higher_period_and_both_figures(clock_windows_on):
    text = lane.render_named_parts(_pair(), _answer(22.41, 36), _answer(24.07, 48), Q_PARTS)
    lead = text.splitlines()[0]
    assert lead == (
        "**The average temperature in Room 7.31 was higher in the afternoon: 24.1 °C, "
        "against 22.4 °C in the morning.**"
    )
    assert "- the morning, Tue 11 Aug 09:00–12:00 (building time): 22.4 °C (36 readings)" in text
    assert "- the afternoon, Tue 11 Aug 13:00–17:00 (building time): 24.1 °C (48 readings)" in text
    assert "the periods are 3 and 4 hours long" in text


def test_figures_that_would_print_alike_get_the_digit_that_tells_them_apart(clock_windows_on):
    text = lane.render_named_parts(_pair(), _answer(612.4, 36), _answer(612.3, 48), Q_PARTS)
    assert "was higher in the morning: 612.4 °C, against 612.3 °C in the afternoon" in text
    alike = lane.render_named_parts(_pair(), _answer(22.40004, 36), _answer(22.4, 48), Q_PARTS)
    assert "was the same in both periods: 22.4 °C" in alike


def test_it_never_calls_either_period_now_or_before(clock_windows_on):
    text = lane.render_named_parts(_pair(), _answer(22.41, 36), _answer(24.07, 48), Q_PARTS)
    low = text.lower()
    assert " now " not in low and "before" not in low and "%)" not in low
    assert "trend" not in low and "shifted" not in low


def test_a_question_that_asks_which_was_lower_is_answered_as_asked(clock_windows_on):
    question = Q_PARTS.replace("higher", "lower")
    text = lane.render_named_parts(_pair(), _answer(22.41, 36), _answer(24.07, 48), question)
    assert "was lower in the morning: 22.4 °C, against 24.1 °C in the afternoon" in text


def test_equal_figures_are_said_to_be_equal(clock_windows_on):
    text = lane.render_named_parts(_pair(), _answer(23.0, 36), _answer(23.0, 48), Q_PARTS)
    assert text.splitlines()[0] == (
        "**The average temperature in Room 7.31 was the same in both periods: 23 °C.**"
    )


def test_unnamed_windows_are_named_by_their_hours_in_the_answer(clock_windows_on):
    pair = _pair(question=Q_BARE)
    text = lane.render_named_parts(
        pair,
        _answer(310.0, 36, unit="lux", quantity="light level"),
        _answer(455.5, 48, unit="lux", quantity="light level"),
        Q_BARE,
    )
    assert "was higher in 13:00–17:00: 456 lux, against 310 lux in 09:00–12:00" in text


def test_totals_over_unequal_periods_say_they_are_not_like_for_like(clock_windows_on):
    text = lane.render_named_parts(
        _pair(),
        _answer(12.0, 12, stat="total", unit="kWh", quantity="electricity"),
        _answer(19.5, 16, stat="total", unit="kWh", quantity="electricity"),
        Q_PARTS,
    )
    assert "so the totals are not like for like" in text


def test_two_places_or_two_statistics_stand_down(clock_windows_on):
    pair = _pair()
    two = _answer(22.0, 36)
    two["figures"]["Room 7.32 figure"] = 21.0
    other = _answer(24.0, 48)
    other["figures"]["Room 7.32 figure"] = 23.0
    assert lane.render_named_parts(pair, two, other, Q_PARTS) is None
    assert lane.render_named_parts(pair, _answer(22, 36), _answer(24, 48, stat="max")) is None


def test_the_older_two_period_answer_is_unchanged_for_other_pairs():
    """A pair that is not `named_parts` still takes the path it always took."""
    from orchestrator.services.aggregate_lane import Window

    pair = cw.WindowPair(
        current=Window("2026-08-11 00:00:00", "2026-08-11 23:59:59", "Tue 11 Aug"),
        baseline=Window("2026-08-04 00:00:00", "2026-08-04 23:59:59", "Tue 04 Aug"),
    )
    text = lane.render(pair, _answer(24.0, 48), _answer(22.0, 48), "Compare Tuesday with last")
    assert "now against" in text and "°C" not in text  # `unit` is still what that answer reads


# --- the lane is run once for each period -------------------------------------------------------


def test_each_window_is_fetched_with_its_own_bounds_and_the_one_period_question(clock_windows_on):
    calls = []

    async def fake_lane(**kwargs):
        calls.append(kwargs)
        morning = kwargs["start_date"].endswith("08:00:00")
        out = _answer(22.41 if morning else 24.07, 36 if morning else 48)
        out["aggregate"]["window"] = {"start": kwargs["start_date"], "end": kwargs["end_date"]}
        out["formatted_response"] = "one period"
        return out

    out = asyncio.run(
        lane.try_compare(question=Q_PARTS, try_answer=fake_lane, tz_name=TZ, uuids=["u1"])
    )
    assert [(c["start_date"], c["end_date"]) for c in calls] == [
        ("2026-08-11 08:00:00", "2026-08-11 10:59:59"),
        ("2026-08-11 12:00:00", "2026-08-11 15:59:59"),
    ]
    assert all(c["allow_named_place"] and c["question"].startswith("What was") for c in calls)
    assert out["formatted_response"].startswith("**The average temperature in Room 7.31 was higher")
    assert out["comparison"]["current"]["start"] == "2026-08-11 08:00:00"


def test_a_period_with_no_aggregate_leaves_the_lane_as_it_was(clock_windows_on):
    async def fake_lane(**kwargs):
        return None if kwargs["start_date"].endswith("12:00:00") else _answer(22.4, 36)

    assert asyncio.run(lane.try_compare(question=Q_PARTS, try_answer=fake_lane, tz_name=TZ)) is None
