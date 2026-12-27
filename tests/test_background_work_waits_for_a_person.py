"""BUG-1901: the hourly sweep ran beside a question and made it take several times as long."""

from __future__ import annotations

import asyncio
import inspect
import time

import pytest

from orchestrator.services import quiet_time as qt
from orchestrator.services.anomaly import scanner

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def nobody_waiting(monkeypatch):
    monkeypatch.setattr(qt, "_TURNS", {})
    monkeypatch.setattr(qt, "_LAST_END", 0.0)
    monkeypatch.setattr(qt, "SETTLE_S", 0.0)


def test_a_step_waits_until_the_turn_has_ended():
    async def both():
        turn = qt.begin()
        step = asyncio.ensure_future(qt.wait())
        await asyncio.sleep(0.6)
        assert not step.done()
        qt.end(turn)
        return await step

    assert asyncio.run(both()) >= 0.5
    assert asyncio.run(qt.wait()) < 0.1  # and not at all when nobody is waiting


def test_it_never_waits_for_ever():
    qt.begin()
    assert asyncio.run(qt.wait(at_most_s=0.2)) < 2.0
    assert qt.wait_in_thread(at_most_s=0.2) < 2.0


def test_a_turn_that_never_ended_is_forgotten(monkeypatch):
    qt._TURNS[1] = time.monotonic() - qt.FORGOTTEN_AFTER_S - 1
    assert qt.is_quiet()


def test_an_answer_is_followed_by_a_moment_of_quiet(monkeypatch):
    monkeypatch.setattr(qt, "SETTLE_S", 5.0)
    qt.end(qt.begin())
    assert not qt.is_quiet()
    qt.end(99)  # a ticket nobody holds changes nothing
    assert not qt.is_quiet()


def test_every_turn_is_counted_from_its_start_to_its_end_however_it_ends():
    from orchestrator.workflow import WorkflowOrchestrator

    for turn in (WorkflowOrchestrator.execute, WorkflowOrchestrator.stream_execute):
        source = inspect.getsource(turn)
        assert source.index("quiet_time.begin()") < source.index("try:")
        assert source.index("quiet_time.end(turn)") > source.rindex("finally:")


def test_a_restart_does_not_begin_a_sweep_that_is_not_due(monkeypatch):
    held = {}

    class Cache:
        async def get_cache(self, key):
            return held.get(key)

        async def set_cache(self, key, value, ttl=0):
            held[key] = value

    import orchestrator.redis_manager as rm

    monkeypatch.setattr(rm, "redis_manager", Cache())
    one = scanner.AnomalyScanner("bx", "http://example.org/b#")
    assert asyncio.run(one.due_in(3600)) == 0.0  # none has run
    asyncio.run(one._note_the_end())
    assert 3500 < asyncio.run(one.due_in(3600)) <= 3600
    held["anomaly_sweep:bx"] = time.time() - 7200
    assert asyncio.run(one.due_in(3600)) == 0.0
