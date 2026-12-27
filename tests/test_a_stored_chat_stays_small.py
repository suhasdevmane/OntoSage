# -*- coding: utf-8 -*-
"""A finished turn's readings do not stay in the stored chat (CAVEAT-1769, BUG-2058)."""

from __future__ import annotations

import asyncio
import json

import pytest

from orchestrator import redis_manager as rm
from shared.models import ConversationState

pytestmark = pytest.mark.unit

ROWS = {"data": [{"t": f"2026-01-01 00:{i % 60:02d}", "v": 21.5} for i in range(20000)]}


class _Store:
    def __init__(self):
        self.held = {}

    async def set(self, key, value):
        self.held[key] = value

    async def get(self, key):
        return self.held.get(key)

    async def ltrim(self, *_a):
        return True


def _saved(monkeypatch, limit_kb=256, **parts):
    monkeypatch.setattr(rm.settings, "CONVERSATION_PART_MAX_KB", limit_kb)
    manager = rm.RedisManager()
    manager.client, manager.conversation_ttl = _Store(), 0
    state = ConversationState(conversation_id="c1", user_message="x", messages=[], **parts)

    async def go():
        assert await manager.save_state(state)
        return await manager.load_state("c1")

    back = asyncio.run(go())
    return state, back, len(manager.client.held["conversation:c1"])


def test_large_readings_are_left_out_whole_and_the_turn_keeps_its_own(monkeypatch):
    state, back, size = _saved(
        monkeypatch,
        query_results=ROWS,
        intermediate_results={"export_result": {"rows": ROWS["data"]}, "intent": "analytics"},
    )
    assert back.query_results == {} and size < 20_000
    assert "export_result" not in back.intermediate_results
    assert back.intermediate_results["intent"] == "analytics"
    # The answer is still being sent from this object.
    assert state.query_results is ROWS or state.query_results == ROWS
    assert "export_result" in state.intermediate_results


def test_what_a_later_turn_reads_is_kept_whatever_its_size(monkeypatch):
    _, back, _ = _saved(
        monkeypatch,
        intermediate_results={"analytics_result": ROWS, "evidence_record": {"x": "y" * 400_000}},
    )
    assert len(back.intermediate_results["analytics_result"]["data"]) == 20000
    assert back.intermediate_results["evidence_record"]


def test_a_small_turn_is_stored_as_it_is_and_zero_keeps_everything(monkeypatch):
    few = {"data": ROWS["data"][:3]}
    assert _saved(monkeypatch, query_results=few)[1].query_results == few
    assert len(_saved(monkeypatch, 0, query_results=ROWS)[1].query_results["data"]) == 20000


def test_the_readings_of_one_turn_are_not_reused_by_all_later_ones():
    """After "now compare that", every later analysis skipped its own fetch."""
    from orchestrator.workflow import _orchestrator as wf

    state = ConversationState(
        conversation_id="c1",
        user_message="x",
        messages=[],
        intermediate_results={"use_existing_query_results": True, "_saved_query_results": ROWS},
    )
    wf._clear_stale_lane_results(state)
    assert "use_existing_query_results" not in state.intermediate_results
    assert "_saved_query_results" not in state.intermediate_results
    json.dumps(state.intermediate_results, default=str)
