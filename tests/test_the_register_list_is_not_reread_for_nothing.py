"""BUG-1825: the list of registers was read again every five minutes from an unchanged graph.

The first question after any five quiet minutes waited 2.3 s for it, and two lookups in one turn
that both found it stale read it twice.
"""

import asyncio

import pytest

from orchestrator.services import record_registry as rr

pytestmark = pytest.mark.unit


@pytest.fixture
def graph(monkeypatch):
    """A graph of ``held["statements"]`` statements, and how often its registers were read."""
    held = {"statements": 10, "reads": 0}

    async def read(select=None):
        held["reads"] += 1
        await asyncio.sleep(0)
        return [rr.RecordClass("Permit", "Permit", held["reads"], ("permit",))]

    async def count(client=None):
        return held["statements"]

    async def nothing(found):
        return None

    monkeypatch.setattr(rr, "read_record_classes", read)
    monkeypatch.setattr(rr, "repository_fingerprint", count)
    monkeypatch.setattr(rr, "_load_id_prefixes", nothing)
    monkeypatch.setattr(rr, "_load_record_labels", nothing)
    monkeypatch.setattr(rr, "_TTL_SECONDS", 0)  # every copy is stale at once
    rr.clear_cache()
    yield held
    rr.clear_cache()


def _ask(times):
    async def scenario():
        return [(await rr.record_classes())[0].instances for _ in range(times)]

    return asyncio.run(scenario())


def test_an_unchanged_graph_is_not_read_again(graph):
    _ask(6)
    assert graph["reads"] == 2  # the first read, and the first one whose count is known


def test_a_graph_that_grew_is_read_again(graph):
    _ask(3)
    graph["statements"] += 1
    assert _ask(1) == [3]


def test_a_graph_that_will_not_say_is_read_again(graph):
    graph["statements"] = None
    _ask(3)
    assert graph["reads"] == 3


def test_an_edit_that_leaves_the_count_alone_is_seen_in_the_end(graph, monkeypatch):
    _ask(3)
    monkeypatch.setattr(rr, "_LONGEST_SECONDS", 0)
    assert _ask(1) == [3]


def test_two_that_ask_at_once_read_it_once(graph, monkeypatch):
    _ask(1)
    monkeypatch.setattr(rr, "_TTL_SECONDS", 0.05)

    async def both():
        await asyncio.sleep(0.06)
        await asyncio.gather(rr.record_classes(), rr.record_classes())

    asyncio.run(both())
    assert graph["reads"] == 2
