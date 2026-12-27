"""Stores of one schema share one connection pool (CAVEAT-1770).

A building registers about twenty stores and most are tables of one schema. With a pool of ten
each, a second process ran MySQL out of connections and stores failed to open.
"""

import asyncio

import aiomysql
import pytest

from orchestrator.services.adapters import mysql_adapter as ma
from orchestrator.services.adapters.mysql_narrow_adapter import MySQLNarrowAdapter

pytestmark = pytest.mark.unit

SAME = {"host": "db", "port": 3306, "user": "u", "password": "p", "database": "readings"}


class Pool:
    def __init__(self, **kwargs):
        self.kwargs, self.closed = kwargs, False

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


@pytest.fixture
def opened(monkeypatch):
    """Every pool opened, in order. Opening one takes a moment, as it does in life."""
    pools = []

    async def create_pool(**kwargs):
        await asyncio.sleep(0.01)
        pools.append(Pool(**kwargs))
        return pools[-1]

    monkeypatch.setattr(aiomysql, "create_pool", create_pool)
    monkeypatch.setattr(ma, "_POOLS", {})
    return pools


def test_stores_opened_together_open_one_pool(opened):
    async def go():
        stores = [ma.MySQLAdapter(**SAME) for _ in range(12)]
        got = await asyncio.gather(*(s._ensure_pool() for s in stores))
        assert len(opened) == 1 and all(p is opened[0] for p in got)

    asyncio.run(go())
    assert opened[0].kwargs["maxsize"] == ma.settings.MYSQL_POOL_MAX
    assert opened[0].kwargs["init_command"] == "SET time_zone='+00:00'"


def test_another_schema_has_a_pool_of_its_own(opened):
    async def go():
        await ma.MySQLAdapter(**SAME)._ensure_pool()
        await ma.MySQLAdapter(**{**SAME, "database": "other"})._ensure_pool()

    asyncio.run(go())
    assert [p.kwargs["db"] for p in opened] == ["readings", "other"]


def test_the_pool_closes_with_its_last_store_and_opens_again_when_needed(opened):
    async def go():
        first, second = ma.MySQLAdapter(**SAME), ma.MySQLAdapter(**SAME)
        await first._ensure_pool()
        await second._ensure_pool()
        await first.close()
        await first.close()  # twice is harmless
        assert not opened[0].closed
        await second.close()
        assert opened[0].closed
        await first._ensure_pool()
        assert len(opened) == 2 and not opened[1].closed

    asyncio.run(go())


def test_a_pool_is_not_used_from_another_event_loop(opened):
    async def go():
        return await ma.MySQLAdapter(**SAME)._ensure_pool()

    assert asyncio.run(go()) is not asyncio.run(go())


def test_the_narrow_stores_use_the_same_pool():
    """They are the many; a pool of their own would keep the fault."""
    assert MySQLNarrowAdapter._ensure_pool is ma.MySQLAdapter._ensure_pool
