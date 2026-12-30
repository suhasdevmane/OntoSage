"""Slow looks at the whole building: shared by those who ask at once, and kept for a short time.

What the console shows of a building is measured on the running system, which on a building with
thousands of sensors takes seconds of the graph's time. Each visit to a page measured anew, two
visits at once measured twice, and meanwhile people's questions waited behind them.
"""

import asyncio
import time
from typing import Any, Awaitable, Callable, Dict, Tuple

KEEP_S = 60.0


class SharedLooks:
    """One running look for each name, and its result until something changes or it is old."""

    def __init__(self, keep_s: float = KEEP_S) -> None:
        self.keep_s = keep_s
        self._held: Dict[str, Tuple[float, Any]] = {}
        self._running: Dict[str, "asyncio.Task[Any]"] = {}

    async def get(self, name: str, look: Callable[[], Awaitable[Any]]) -> Any:
        """The result of ``look``: a recent one, the one being made, or a new one."""
        held = self._held.get(name)
        if held and time.monotonic() - held[0] < self.keep_s:
            return held[1]
        task = self._running.get(name)
        if task is None or task.done():
            task = asyncio.ensure_future(look())
            self._running[name] = task
            task.add_done_callback(lambda done: self._keep(name, done))
        # Whoever asked first may close the page; the others still want the result.
        return await asyncio.shield(task)

    def _keep(self, name: str, done: "asyncio.Task[Any]") -> None:
        """Hold what a look found, unless it failed or something changed while it ran."""
        if self._running.get(name) is not done:
            return
        del self._running[name]
        if not done.cancelled() and done.exception() is None:
            self._held[name] = (time.monotonic(), done.result())

    def forget(self) -> None:
        """Something changed: the next one to ask looks again, and joins no look begun before."""
        self._held.clear()
        self._running.clear()


looks = SharedLooks()
