# -*- coding: utf-8 -*-
"""A model server that is slow to say "I am here" is busy, not dead (BUG-2754).

A gateway may put the reachability check in the same queue as the answers it is writing. With
every slot taken the check timed out, and questions were refused for 20 seconds, 51 times in one
run. Offline: the server below accepts a connection and never answers it.
"""

import asyncio
import importlib
import time

import pytest

from orchestrator.llm_manager import GatewayUnreachable, LLMManager

pytestmark = pytest.mark.unit

# The package gives the name `llm_manager` to an object, so the module is asked for by its path.
llm_manager = importlib.import_module("orchestrator.llm_manager")


@pytest.fixture
async def silent_url(monkeypatch):
    """A server that takes connections and says nothing."""
    monkeypatch.setattr(llm_manager, "HOSTED_PROBE_TIMEOUT_S", 0.3)
    held = []

    async def _hold(reader, writer):
        held.append(writer)

    server = await asyncio.start_server(_hold, "127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
    for writer in held:
        writer.close()
    server.close()


def _manager(base_url):
    m = LLMManager.__new__(LLMManager)
    m.provider = "hosted"
    m.config = {"base_url": base_url, "api_key": "not-a-real-key"}
    return m


async def test_a_server_that_answered_a_moment_ago_is_busy(silent_url):
    m = _manager(silent_url)
    m._gateway_answered_at = time.monotonic()
    await m._probe_hosted_gateway()
    assert getattr(m, "_gateway_down_until", 0.0) == 0.0


async def test_a_server_that_never_answered_is_refused(silent_url):
    with pytest.raises(GatewayUnreachable):
        await _manager(silent_url)._probe_hosted_gateway()


async def test_a_server_silent_for_too_long_is_refused(silent_url, monkeypatch):
    monkeypatch.setattr(llm_manager, "HOSTED_BUSY_S", 0.0)
    m = _manager(silent_url)
    m._gateway_answered_at = time.monotonic() - 1.0
    with pytest.raises(GatewayUnreachable):
        await m._probe_hosted_gateway()


async def test_a_closed_port_is_refused_however_lately_it_answered():
    m = _manager("http://127.0.0.1:9/v1")
    m._gateway_answered_at = time.monotonic()
    with pytest.raises(GatewayUnreachable):
        await m._probe_hosted_gateway()


async def test_only_a_call_that_ended_well_counts_as_an_answer(monkeypatch):
    m = _manager("http://127.0.0.1:9/v1")
    monkeypatch.setattr(m, "_is_hosted", lambda: True, raising=False)
    with pytest.raises(RuntimeError):
        async with m._hosted_slot("test"):
            raise RuntimeError("cut off")
    assert getattr(m, "_gateway_answered_at", None) is None
    async with m._hosted_slot("test"):
        pass
    assert m._gateway_answered_at is not None
