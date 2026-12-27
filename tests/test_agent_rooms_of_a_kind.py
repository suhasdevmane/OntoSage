# -*- coding: utf-8 -*-
"""A log asked for the meeting rooms is not told of the whole building (BUG-2164)."""

import pytest

from orchestrator.services.agent import toolbox as tb
from orchestrator.services.datasource_registry import derive_point_uuid
from tests.test_agent_everyday_lookups import _jobs
from tests.test_agent_toolbox import WINDOW, Log, box, call, graph  # noqa: F401

pytestmark = pytest.mark.unit

ASK = {"kind": "work order", "count_by": "room", **WINDOW}


@pytest.mark.parametrize("said", ["meeting rooms", "the meeting rooms on floor 7"])
def test_the_rooms_of_a_kind_are_asked_for_by_what_they_are(box, said):  # noqa: F811
    here = derive_point_uuid("bx", "evt_subject", "Room7.32")
    log = Log([r for r in _jobs() if r["subject_uuid"] == here])
    got = call(box(events=log), "query_events", place=said, **ASK)
    assert len(log.asked["subjects"]) == 2 and got["place"] == f"{said} (2)"
    assert got["counts"] == {"Room 7.32": 3} and got["none_in_the_period"] == ["Room 7.33"]


def test_a_room_and_a_kind_the_building_has_none_of_are_as_before(box):  # noqa: F811
    log = Log(_jobs())
    one = call(box(events=log), "query_events", place="Room 7.32", **ASK)
    assert one["place"] == "Room 7.32" and len(log.asked["subjects"]) == 1
    assert "none_in_the_period" not in one
    none = call(box(events=log), "query_events", place="squash rooms", **ASK)
    assert none["status"] == tb.NOT_FOUND


def test_bookings_counted_for_every_room_say_so(box):  # noqa: F811
    ask = {**ASK, "kind": "booking", "place": "the building"}
    assert "every kind" in call(box(events=Log(_jobs())), "query_events", **ask)["counts_are_of"]


def test_a_floor_without_a_kind_is_all_that_is_on_it(box):  # noqa: F811
    """ "What is on floor 1?" was refused twice for want of a word (BUG-2165)."""
    got = call(box(), "find_places", text="", floor="7")
    assert got["matched"] == 3 and got["rooms_by_kind"] == {"Conference Room": 2, "Office": 1}
    assert call(box(), "find_places", text="", floor="")["status"] == tb.BAD_ARGUMENTS


@pytest.mark.parametrize("statistic", ["hours", "sum"])
def test_the_rooms_longest_above_a_limit_are_ranked_by_it(box, statistic):  # noqa: F811
    from tests.test_agent_toolbox import Reader, stat

    seen = Reader(stats={"00000001": stat(22.0, high=27.0, above=9),
                         "00000003": stat(25.0, high=28.0, above=30)})  # fmt: skip
    ask = {"quantity": "temperature", "statistic": statistic, "above": 26, **WINDOW}
    got = call(box(seen), "rank_places", order="descending", **ask)
    assert [r["room"] for r in got["limit"]["those_rooms"]] == ["Room 7.32", "Room 7.31"]
    assert "above 26" in got["in_order_of"]
    # A sum of temperatures is no figure: the average is given, and called so.
    del ask["above"]
    if statistic == "sum":
        assert call(box(seen), "rank_places", order="descending", **ask)["statistic"] == "average"
    else:
        assert call(box(seen), "rank_places", **ask)["status"] == tb.BAD_ARGUMENTS
