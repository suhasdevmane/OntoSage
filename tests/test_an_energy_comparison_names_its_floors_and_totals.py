"""An interval-energy comparison names each floor and compares totals, not per-reading means.

2026-10-11 battery (energy, turn 2): the week-on-week answer listed "**0 mean**: 3.8 kWh in both
periods" and "**1 figure**: 2,409 kWh ..." -- bare floor numbers, and the mean of 15-minute
readings beside each floor's total. Figures here are synthetic.
"""

from datetime import datetime

import pytest

from orchestrator.services import comparison_windows as cw
from orchestrator.services.comparison_lane import _additive_view, _named, render

pytestmark = pytest.mark.unit

FIGS = {
    "total": 15148.0,
    "0 mean": 3.8,
    "0 figure": 2434.0,
    "0 peak": 6.3,
    "1 mean": 3.8,
    "1 figure": 2409.0,
    "1 lowest": 1.5,
}


def test_bare_floor_keys_of_a_building_total_are_named():
    named = _named(FIGS, "building")
    assert "Floor 0 figure" in named and "0 figure" not in named


def test_an_additive_unit_keeps_totals_and_drops_reading_means():
    view = _additive_view(_named(FIGS, "building"), "kWh")
    assert view == {"total": 15148.0, "Floor 0 total": 2434.0, "Floor 1 total": 2409.0}


def test_a_level_unit_is_left_alone():
    figs = {"0 mean": 21.5, "0 figure": 21.5}
    assert _additive_view(_named(figs, "floor"), "°C") == {
        "Floor 0 mean": 21.5,
        "Floor 0 figure": 21.5,
    }


def _answers(total_now, n_now, total_before, n_before):
    def side(total, n):
        return {
            "aggregate": {"unit": "kWh", "group": "building"},
            "figures": {"total": total, "0 figure": total, "0 readings": n, "0 sensors": 1},
        }

    return side(total_now, n_now), side(total_before, n_before)


def _pair():
    pair = cw.resolve_pair(
        "electricity last week compared with the week before", now=datetime(2026, 8, 12, 9, 0)
    )
    assert pair is not None
    return pair


def test_a_week_with_half_its_readings_is_compared_per_reading():
    """16,199 against 8,524 kWh was "up 90 %": the week before held half its readings."""
    text = render(_pair(), *_answers(1600.0, 670, 840.0, 335), "how does that compare?")
    assert "do not hold the same number of readings" in text
    assert "down 4.8%" in text and "up 760" not in text and "90" not in text.split("Boundary")[0]


def test_a_yes_or_no_is_not_judged_on_totals_that_cannot_be_compared():
    text = render(_pair(), *_answers(1600.0, 670, 840.0, 335), "did we use more electricity?")
    assert not text.startswith("**Yes")


def test_weeks_with_as_many_readings_are_compared_by_their_totals():
    text = render(_pair(), *_answers(1600.0, 672, 840.0, 670), "how does that compare?")
    assert "up 760 kWh (90.5%)" in text and "per reading" not in text
