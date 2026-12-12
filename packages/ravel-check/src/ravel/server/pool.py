"""The threads that run checks, off the event loop, with a bound on how many checks may wait.

A check is CPU work. Run on the event loop it would stop the server answering anything else, health included, so
each check runs on one of a fixed number of threads. At most `threads + max_queue` checks are held at once; the next
is refused at once (Overloaded) rather than queued without end. A request that waits longer than the time limit is
answered (CheckTimeout), and its place is given back when its check ends: a thread can't be stopped half way."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

T = TypeVar("T")


class Overloaded(Exception):
    """Every thread is busy and the queue is full."""


class CheckTimeout(Exception):
    """The check did not finish within the time limit."""


class CheckPool:
    def __init__(self, threads: int, max_queue: int, timeout: float):
        self._executor = ThreadPoolExecutor(max_workers=threads, thread_name_prefix="ravel-check")
        self.capacity = threads + max_queue
        self.timeout = timeout
        self.held = 0  # checks running or waiting; changed only on the event loop's thread

    @property
    def full(self) -> bool:
        """Every thread is busy and the queue is full: the next check would be refused."""
        return self.held >= self.capacity

    async def run(self, fn: Callable[[], T]) -> T:
        """fn() on a pool thread, within the time limit."""
        if self.full:
            raise Overloaded
        loop = asyncio.get_running_loop()
        self.held += 1
        try:
            future = self._executor.submit(fn)
        except BaseException:
            self.held -= 1
            raise

        def release(_) -> None:
            try:
                loop.call_soon_threadsafe(self._release)
            except RuntimeError:  # the loop has closed: the server is stopping
                pass

        future.add_done_callback(release)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), self.timeout)
        except TimeoutError:
            raise CheckTimeout from None

    async def warm(self, fn: Callable[[], T]) -> T:
        """fn() on a pool thread with no time limit and no bound: the start-up load of the classifier."""
        return await asyncio.wrap_future(self._executor.submit(fn))

    def _release(self) -> None:
        self.held -= 1

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
