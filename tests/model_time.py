"""What a test may say about time, whatever the host's load (docs/TESTING.md
*No verdict rests on the host's speed*).

Stand-in work given a length in real seconds lasts that long only on an idle
host: on a loaded one two lengths meet, and what was to start first starts
second, though the code under test is right. So a test of a schedule runs on
the `model_time` fixture (tests/conftest.py), whose clock only the schedule
itself moves; a test of real processes asserts the order of what happened,
and bounds a hang by `HANG_SEC` and nothing tighter.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

# How long a real process may take before it is taken to hang: past any load,
# so the bound is red only when what it waits for never comes.
HANG_SEC = 60.0


def until(seen: Callable[[], Any]) -> Any:
    """Waits for the event itself, never for how long it should take: what
    `seen()` gives once it is true. `perf_counter` stays real on the
    `model_time` fixture."""
    end = time.perf_counter() + HANG_SEC
    while not (got := seen()):
        assert time.perf_counter() < end, "what the test waits for never came"
        time.sleep(0.01)
    return got


async def auntil(seen: Callable[[], Any]) -> Any:
    """`until`, for a test whose event loop must go on meanwhile."""
    end = time.perf_counter() + HANG_SEC
    while not (got := seen()):
        assert time.perf_counter() < end, "what the test waits for never came"
        await asyncio.sleep(0.01)
    return got


class ModelTime:
    """A clock an event loop moves: from one timer to the next, only when
    nothing can run and no real work is under way. Every stand-in sleep lasts
    exactly its length; what is real (the code's own work, an executor
    thread, a child process) takes no time. Two real works that end within
    one instant end in the order the host gives them: work whose order is
    asserted is given lengths that end at different instants. A timeout over
    real work never comes, so a test of one does not run on this clock."""

    def __init__(self) -> None:
        # From the real clock's reading, so a stamp the module under test
        # keeps past the test is not from another epoch.
        self.now = float(int(time.monotonic()))

    def sleep(self, sec: float) -> None:
        """A `time.sleep` for code that polls without a loop."""
        self.now += sec

    def new_event_loop(self) -> asyncio.AbstractEventLoop:
        return _ModelLoop(self)


class _ModelLoop(asyncio.SelectorEventLoop):
    def __init__(self, clock: ModelTime) -> None:
        self._model = clock
        self._real_work = 0
        super().__init__()
        self._real_select = self._selector.select
        self._selector.select = self._step

    def time(self) -> float:
        return self._model.now

    def _step(self, timeout: float | None = None) -> list:
        """The loop's one wait: real work is waited for as long as it takes,
        a timer by moving the clock to it."""
        if timeout is None or self._real_work and timeout:
            return self._real_select(None)
        events = self._real_select(0)
        if not events:
            self._model.now += max(timeout, 0)
        return events

    def run_in_executor(self, executor: Any, func: Callable[..., Any],
                        *args: Any) -> asyncio.Future:
        fut = super().run_in_executor(executor, func, *args)
        self._real_work += 1
        fut.add_done_callback(self._real_work_ended)
        return fut

    def _real_work_ended(self, _fut: asyncio.Future) -> None:
        self._real_work -= 1

    async def shutdown_default_executor(self, *args: Any,
                                        **kwargs: Any) -> None:
        # A thread of its own joins the executor's, under a timeout that
        # must not pass in an instant.
        self._real_work += 1
        try:
            await super().shutdown_default_executor(*args, **kwargs)
        finally:
            self._real_work -= 1

    async def _make_subprocess_transport(self, *args: Any,
                                         **kwargs: Any) -> Any:
        self._real_work += 1
        try:
            transport = await super()._make_subprocess_transport(
                *args, **kwargs)
        except BaseException:
            self._real_work -= 1
            raise
        self.create_task(transport._wait()).add_done_callback(
            self._real_work_ended)
        return transport
