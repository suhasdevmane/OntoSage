# -*- coding: utf-8 -*-
"""The lookups a person waits for are shown, and the panel never hides an earlier answer (BUG-2059)."""

from __future__ import annotations

import asyncio

import pytest

from orchestrator.services import live_progress as lp
from orchestrator.services.agent import loop
from orchestrator.services.pipeline_gate import WAITING_MESSAGE

pytestmark = pytest.mark.unit

PANEL = lp.PANEL_OPEN + "- Analyzing your question…\n- Fetching sensor data\n" + lp.PANEL_CLOSE
SAID = (
    'Room 7.31 is at 21.4 °C.\n\n<details type="evidence">\n<summary>How</summary>\nx\n</details>'
)


def test_the_panel_is_taken_off_an_earlier_answer_and_nothing_else():
    assert lp.without_the_panel(PANEL + SAID) == SAID
    assert lp.without_the_panel(f"{WAITING_MESSAGE}\n\n{PANEL}{SAID}") == SAID
    assert lp.without_the_panel(SAID) == SAID
    assert lp.without_the_panel("") == ""


def test_the_loop_reads_what_it_said_before_in_a_streamed_chat():
    """314 of 413 earlier answers in stored chats began with the panel and were read as empty."""
    turns = [
        {"role": "user", "content": "How warm is 7.31?"},
        {"role": "assistant", "content": PANEL + SAID},
    ]
    assert [m["content"] for m in loop._earlier(turns)] == [
        "How warm is 7.31?",
        "Room 7.31 is at 21.4 °C.",
    ]


async def _steps(fail=False):
    yield "one"
    await asyncio.sleep(0)
    await asyncio.create_task(_deeper())  # the loop runs in tasks of its own
    if fail:
        raise RuntimeError("boom")
    yield "two"


async def _deeper():
    lp.say("Reading the latest CO2")


def _all(live, **kw):
    async def go():
        return [x async for x in lp.along(_steps(**kw), live)]

    return asyncio.run(go())


def test_what_is_said_inside_a_step_comes_in_its_place():
    assert _all(True) == [(lp.STEP, "one"), (lp.SAID, "Reading the latest CO2"), (lp.STEP, "two")]


def test_switched_off_it_is_the_pipeline_as_before():
    assert _all(False) == [(lp.STEP, "one"), (lp.STEP, "two")]
    lp.say("nobody waits")  # and says nothing to nobody


def test_a_failure_reaches_the_reader():
    with pytest.raises(RuntimeError, match="boom"):
        _all(True, fail=True)


def test_a_reader_who_leaves_stops_the_turn():
    ended = []

    async def endless():
        try:
            while True:
                yield "step"
                await asyncio.sleep(0.01)
        finally:
            ended.append(True)

    async def go():
        stream = lp.along(endless(), True)
        async for _ in stream:
            break
        await stream.aclose()

    asyncio.run(go())
    assert ended


@pytest.mark.parametrize(
    "tool, arguments, said",
    [
        (
            "read_now",
            {"place": "Room 7.31", "quantity": "co2"},
            "Reading the latest CO2 in Room 7.31",
        ),
        ("rank_places", {"quantity": "air_temperature"}, "Comparing places by air temperature"),
        ("query_records", {"register": "WorkOrder"}, "Reading the records of work order"),
        ("read_now", {}, "Looking it up"),
        ("something_new", {"a": 1}, "Looking it up"),
        ("find_places", {"text": "<img src=x>\n**lab**"}, "Finding img src x lab"),
        ("query_tables", None, "Working through the records"),
    ],
)
def test_a_lookup_is_said_in_plain_words(tool, arguments, said):
    assert lp.doing(tool, arguments) == said


def test_every_lookup_has_its_words():
    from orchestrator.services.agent import toolbox

    offered = {t["function"]["name"] for t in loop.tools_offered()} | {toolbox.SEARCH}
    assert offered <= set(lp._DOING)
    assert offered <= set(lp._READ)


@pytest.mark.parametrize(
    "tool, arguments, said",
    [
        (
            "read_over_time",
            {
                "place": "Room 7.31",
                "quantity": "air_temperature",
                "start": "2026-03-02T00:00",
                "end": "2026-03-08T23:59",
            },
            "air temperature in Room 7.31, step by step, 2 Mar 2026 to 8 Mar 2026",
        ),
        ("query_records", {"register": "WorkOrder"}, "the work order records"),
        (
            "read_period",
            {"quantity": "co2", "start": "2026-03-02T00:00", "end": "2026-03-02T23:59"},
            "CO2, 2 Mar 2026",
        ),
        ("what_changed", {"since": "2026-03-02"}, "what has changed, from 2 Mar 2026"),
        (
            "query_records",
            {"register": "Visit", "date_to": "2026-03-02"},
            "the visit records, up to 2 Mar 2026",
        ),
        ("read_period", {"quantity": "co2", "start": "yesterday"}, "CO2"),
        ("read_now", {}, ""),
        ("something_new", {"a": 1}, ""),
        ("about_this_building", None, "the facts of the building"),
    ],
)
def test_a_finished_lookup_is_named_by_what_it_read(tool, arguments, said):
    assert lp.was_read(tool, arguments) == said
