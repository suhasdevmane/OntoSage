"""A slow look at the building is made once for everybody who asks at the same time."""

import asyncio

import pytest

from orchestrator.services.shared_looks import SharedLooks

pytestmark = pytest.mark.unit


class _Slow:
    def __init__(self) -> None:
        self.made, self.gate = 0, asyncio.Event()

    async def __call__(self) -> int:
        self.made += 1
        mine = self.made
        await self.gate.wait()
        return mine


def test_those_who_ask_at_once_share_one_look_and_its_result_is_kept():
    async def run():
        looks, slow = SharedLooks(), _Slow()
        asked = [asyncio.ensure_future(looks.get("steps", slow)) for _ in range(3)]
        await asyncio.sleep(0)
        slow.gate.set()
        assert await asyncio.gather(*asked) == [1, 1, 1]
        assert await looks.get("steps", slow) == 1 and slow.made == 1

    asyncio.run(run())


def test_after_a_change_nobody_gets_what_was_seen_before_it():
    async def run():
        looks, slow = SharedLooks(), _Slow()
        early = asyncio.ensure_future(looks.get("steps", slow))
        await asyncio.sleep(0)
        looks.forget()
        late = asyncio.ensure_future(looks.get("steps", slow))
        await asyncio.sleep(0)
        slow.gate.set()
        assert (await early, await late) == (1, 2)
        assert await looks.get("steps", slow) == 2

    asyncio.run(run())


def test_a_look_that_failed_is_made_again():
    async def run():
        looks, made = SharedLooks(), []

        async def look():
            made.append(1)
            if len(made) == 1:
                raise ConnectionError("the graph did not answer")
            return "seen"

        with pytest.raises(ConnectionError):
            await looks.get("steps", look)
        await asyncio.sleep(0)
        assert await looks.get("steps", look) == "seen"

    asyncio.run(run())


def test_it_is_looked_at_again_when_old_and_when_the_first_who_asked_has_left():
    async def run():
        looks, slow = SharedLooks(keep_s=0.0), _Slow()
        first = asyncio.ensure_future(looks.get("steps", slow))
        await asyncio.sleep(0)
        second = asyncio.ensure_future(looks.get("steps", slow))
        await asyncio.sleep(0)
        first.cancel()
        slow.gate.set()
        assert await second == 1
        assert await looks.get("steps", slow) == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    "path,may",
    [
        ("/api/v1/admin/files/upload", True),
        ("/api/v1/admin/drawings/read", True),
        ("/api/v1/admin/opening", True),
        ("/api/v1/admin/ai-config/test", False),
        ("/api/v1/admin/ontology/validate", False),
        ("/api/v1/admin/files/check", False),
    ],
)
def test_only_a_request_that_may_change_something_makes_them_look_again(path, may):
    from orchestrator.main import _may_change_the_building

    assert _may_change_the_building(path) is may
