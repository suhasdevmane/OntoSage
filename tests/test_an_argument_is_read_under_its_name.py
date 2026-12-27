# -*- coding: utf-8 -*-
"""A lookup written with another lookup's words is read, and what it cannot use is said.

Over three sets of conversations 24 of 382 lookups were refused for their arguments, and each cost
a model call of 5 to 10 seconds: ``query`` for ``text``, ``of="noise"``, a closure asked of the
live log. The graph is the small one of ``test_agent_toolbox``.
"""

import pytest

from orchestrator.services.agent import arguments as args
from orchestrator.services.agent import toolbox as tb
from tests.test_agent_toolbox import (  # noqa: F401  (fixtures)
    WINDOW,
    Log,
    Reader,
    box,
    call,
    fresh_copies,
    graph,
    stat,
)

pytestmark = pytest.mark.unit

_ROWS = ("register", "where", "date_from", "date_to", "count_by", "newest_first")
_LOG = ("kind", "start", "end", "place", "where", "count_by")


@pytest.mark.parametrize(
    "given, takes, read, left",
    [
        ({"query": "a lift"}, ["text"], {"text": "a lift"}, {}),
        ({"text": "a lift"}, ["query"], {"query": "a lift"}, {}),
        ({"text": "a lift"}, ["name"], {"name": "a lift"}, {}),
        ({"question": "a lift"}, ["text", "floor"], {"text": "a lift"}, {}),
        # Both given: the lookup's own name is the one read.
        ({"text": "a", "query": "b"}, ["text"], {"text": "a"}, {"query": "b"}),
        ({"room": "5.01"}, ["place", "quantity"], {"place": "5.01"}, {}),
        ({"floor": 2}, ["place", "quantity"], {"place": "floor 2"}, {}),
        ({"place": "second floor"}, ["text", "floor"], {"floor": "floor 2"}, {}),
        ({"place": "the building"}, ["text", "floor"], {}, {}),
        ({"place": "Room 5.01"}, ["text", "floor"], {}, {"place": "Room 5.01"}),
        ({"from": "a", "to": "b"}, ["start", "end"], {"start": "a", "end": "b"}, {}),
        ({"start": "a", "end": "b"}, _ROWS, {"date_from": "a", "date_to": "b"}, {}),
        ({"filters": {"a": 1}}, _ROWS, {"where": {"a": 1}}, {}),
        # A result's own words written back ask for nothing.
        ({"register": "Job", "matched": 16, "rows_not_shown": False}, _ROWS, {"register": "Job"}, {}),
        ({"limit": 5}, ["quantity", "top"], {"top": 5}, {}),
        ({"colour": "red"}, ["text"], {}, {"colour": "red"}),
    ],
)  # fmt: skip
def test_the_name_a_lookup_gives_it(given, takes, read, left):
    assert args.under_its_name(given, takes) == (read, left)


def test_a_condition_beside_where_is_put_in_it():
    got, left = args.under_its_name({"register": "Job", "status": "open"}, _ROWS)
    assert got == {"register": "Job", "where": {"status": "open"}} and not left
    got, _ = args.under_its_name({"kind": "outage", "status": "open", "where": {"a": 1}}, _LOG)
    assert got["where"] == {"a": 1, "status": "open"}


def test_what_is_not_used_is_said():
    assert args.not_used({}, ["text"]) == {}
    said = args.not_used({"above": 40}, ["text", "floor"])["not_applied"]
    assert "above=40" in said and "floor, text" in said and "not limited by that" in said


def test_a_limit_the_lookup_does_not_take_is_said_with_its_result(box):  # noqa: F811
    got = call(
        box(Reader(stats={"00000001": stat(22.0)})),
        "read_over_time",
        place="Room 7.31",
        quantity="temperature",
        every="hour",
        above=25,
        **WINDOW,
    )
    assert got["status"] != tb.BAD_ARGUMENTS and "above=25" in got["not_applied"]


@pytest.mark.parametrize("of", ["noise", "the building", "temperature", ""])
def test_what_is_ranked_is_rooms_unless_floors_are_asked_for(box, of):  # noqa: F811
    reader = Reader(stats={"00000001": stat(22.0), "00000003": stat(24.0)})
    ask = {"quantity": "temperature", "of": of, **WINDOW}
    got = call(box(reader), "rank_places", order="highest", **ask)
    assert got["status"] == tb.OK and got["rooms"][0]["room"] == "Room 7.32"


def test_the_quantity_given_as_what_is_ranked(box):  # noqa: F811
    reader = Reader(stats={"00000001": stat(22.0), "00000003": stat(24.0)})
    got = call(box(reader), "rank_places", of="temperature", order="ascending", **WINDOW)
    assert got["status"] == tb.OK and got["rooms"][0]["room"] == "Room 7.31"


@pytest.mark.parametrize(
    "said, floors",
    [
        ("What is the noisiest floor?", True),
        ("most crowded floor right now", True),
        ("which floor uses the least power", True),
        ("the coldest room on the warmest floor", False),
        ("nearest floor with a toilet", False),
        ("is the lowest floor flooded", False),
    ],
)
def test_which_floor_is_asked_for_in_other_words(said, floors):
    assert bool(tb._ASKS_WHICH_FLOOR_RE.search(said)) is floors


def test_a_register_asked_of_the_log_is_read_there(box, monkeypatch):  # noqa: F811
    """ "Any fire drills this year?" was refused, and asked again of the register by the model."""
    seen = {}

    async def rows(self, register, **more):
        seen.update(register=register, **more)
        if register == "nonsense":
            return {"status": tb.NOTHING_MATCHED, "rows": []}
        return {"status": tb.OK, "register": "FireDrill", "rows": [{}], "note": "dated by 'on'"}

    monkeypatch.setattr(tb.Toolbox, "query_records", rows)
    ask = {"start": "2026-01-01 00:00", "end": "2026-12-26 23:59", "place": "floor 7"}
    got = call(box(events=Log([])), "query_events", kind="fire drill", **ask)
    assert got["status"] == tb.OK and seen["register"] == "fire drill"
    assert (seen["date_from"], seen["date_to"]) == ("2026-01-01", "2026-12-26")
    assert "register here" in got["note"] and "those of floor 7" in got["note"]
    assert "dated by 'on'" in got["note"]
    none = call(box(events=Log([])), "query_events", kind="nonsense", **ask)
    assert none["status"] == tb.BAD_ARGUMENTS and "kind is one of" in none["error"]
