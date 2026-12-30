"""An access rule on how fine a reading may be makes a figure coarser, and does not refuse it.

A rule of "one value for every 15 minutes" was held against each lookup as if single readings had
been asked for: an occupant was refused the building's electricity for a month (30 December 2026).
"""

import asyncio
from datetime import timedelta

import pytest

from orchestrator.services.agent import access_said
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Bucket, Newest
from orchestrator.services.privacy.policy_engine import Policy as Rule
from orchestrator.services.privacy.policy_engine import PolicyEngine
from tests.test_agent_toolbox import DAY, NOW, Reader, box, call, fresh_copies, graph, stat

pytestmark = pytest.mark.unit
__all__ = ["box", "fresh_copies", "graph"]

ROOM = {"place": "Room 7.31", "quantity": "temperature"}
DAY_LONG = {"start": "2026-08-11T00:00", "end": "2026-08-11T23:59"}


def ruled(tiers=((0, 900),), **more):
    """The policy of a reader whose role has one rule, asked as the live wiring asks it."""
    engine = PolicyEngine("bx", "http://example.net/bx#")
    engine.set_policies([Rule(iri="r", role="occupant", tiers=list(tiers), **more)])

    async def policy(n_sensors, presence, age_minutes, asked="", n_spaces=None, gives_s=0):
        verdict = engine.evaluate(
            "occupant",
            n_sensors=n_sensors if presence else None,
            n_spaces=n_spaces if presence else None,
            data_age_minutes=age_minutes,
            requested_resolution_s=gives_s or None,
        )
        if verdict.decision == "allow":
            return None
        return access_said.why(verdict, n_sensors, n_spaces, presence)

    return policy


def test_a_day_is_given_under_a_rule_of_a_quarter_of_an_hour(box):
    t = box(Reader(stats={"00000001": stat(22.0)}), policy=ruled())
    got = call(t, "read_period", **ROOM, **DAY_LONG)
    assert got["status"] == tb.OK and got["average"] == 22.0 and "given_as" not in got


def test_now_is_the_last_quarter_of_an_hour_and_says_so(box):
    reader = Reader(stats={"00000001": stat(22.0)}, newest={"00000001": Newest(29.0, NOW)})
    got = call(box(reader, policy=ruled()), "read_now", **ROOM)
    assert got["value"] == 22.0 and "newest" not in got
    assert got["given_as"].startswith("one value for every 15 minutes or longer")
    assert reader.window == (NOW - timedelta(minutes=15), NOW - timedelta(seconds=1))


def test_a_moment_is_the_hour_around_it_when_that_is_the_finest(box):
    reader = Reader(stats={"00000001": stat(22.0)})
    got = call(
        box(reader, policy=ruled([(0, 3600)])),
        "read_period",
        **ROOM,
        start="2026-08-11T12:00",
        end="2026-08-11T12:00",
    )
    assert (got["from"][11:16], got["to"][11:16]) == ("11:30", "12:30") and "given_as" in got


def test_the_tier_of_the_older_period_is_the_one_that_holds(box):
    """Widened to the hour, a period reaches back to where the rule asks for a day."""
    reader = Reader(stats={"00000001": stat(22.0)})
    policy = ruled([(30, 3600), (10080, 86400)])
    got = call(box(reader, policy=policy), "read_now", **ROOM)
    assert got["status"] == tb.OK and "every day" in got["given_as"]
    assert reader.window[1] - reader.window[0] == timedelta(days=1) - timedelta(seconds=1)


def test_hours_become_days_when_the_rule_asks_for_days(box):
    reader = Reader(buckets={"00000001": [Bucket(i, 20, 21.0 + i) for i in range(4)]})
    got = call(
        box(reader, policy=ruled([(0, 86400)])),
        "read_over_time",
        **ROOM,
        start="2026-08-08T00:00",
        end="2026-08-11T23:59",
        every="hour",
    )
    assert got["status"] == tb.OK and reader.seconds == 86400 and "given_as" in got


def test_a_ranking_of_rooms_now_is_of_the_last_quarter_of_an_hour(box):
    reader = Reader(stats={"00000001": stat(24.0), "00000003": stat(21.0)})
    got = call(
        box(reader, policy=ruled()), "rank_places", quantity="temperature", order="highest first"
    )
    assert [r["room"] for r in got["rooms"]] == ["Room 7.31", "Room 7.32"] and "given_as" in got


def test_too_few_sensors_behind_a_figure_of_people_is_still_refused(box):
    reader = Reader(stats={"00000002": stat(3.0)}, newest={"00000002": Newest(3.0, NOW)})
    for rule in ({"min_sensors": 14}, {"min_spaces": 7}):
        t = box(reader, policy=ruled(((0, 1),), **rule))
        for tool, more in (("read_now", {}), ("read_period", DAY_LONG)):
            got = call(t, tool, place="Room 7.31", quantity="people", **more)
            assert got["status"] == tb.NOT_PERMITTED and "one_value_each_s" not in got
            assert "whether people are there" in got["note"]
    assert reader.asked == []


def test_the_reason_is_in_words_and_not_in_seconds():
    verdict = asyncio.run(_verdict())
    said = access_said.why(verdict, 1, 1, False)
    assert said.one_value_each_s == 900 and "every 15 minutes" in said
    assert "900" not in said and "clamped" not in said
    assert access_said.span_said(3600) == "every hour" and access_said.span_said(7200).endswith(
        "2 hours"
    )


async def _verdict():
    engine = PolicyEngine("bx", "http://example.net/bx#")
    engine.set_policies([Rule(iri="r", role="occupant", tiers=[(0, 900)])])
    return engine.evaluate("occupant", data_age_minutes=(NOW - DAY).total_seconds() / 60)
