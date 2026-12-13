"""The threads that run checks, off the event loop, with a bound on how many checks may wait.

A check is CPU work. Run on the event loop it would stop the server answering anything else, health included, so
each check runs on one of a fixed number of threads. At most `threads + max_queue` checks are held at once; the next
is refused at once (Overloaded) rather than queued without end. A request that waits longer than the time limit is
answered (CheckTimeout), and its place is given back when its check ends: a thread can't be stopped half way.

When the server stops, the checks still queued are cancelled and their requests answered at once (ShuttingDown). The
threads are daemon threads, so the process exits without waiting for a check that is still running."""

import asyncio
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import TypeVar

T = TypeVar("T")


class Overloaded(Exception):
    """Every thread is busy and the queue is full."""


class CheckTimeout(Exception):
    """The check did not finish within the time limit."""


class ShuttingDown(Exception):
    """The server is stopping: the check was cancelled before it ran, or was not taken."""


class CheckPool:
    def __init__(self, threads: int, max_queue: int, timeout: float):
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()  # (future, fn), in order; None ends a thread
        self._waiting: set[Future] = set()  # submitted and not yet done; only touched on the event loop's thread
        for i in range(threads):
            threading.Thread(target=self._work, name=f"ravel-check_{i}", daemon=True).start()
        self._threads = threads
        self.capacity = threads + max_queue
        self.timeout = timeout
        self.held = 0  # checks running or waiting; changed only on the event loop's thread
        self.stopping = False

    @property
    def full(self) -> bool:
        """Every thread is busy and the queue is full: the next check would be refused."""
        return self.held >= self.capacity

    async def run(self, fn: Callable[[], T]) -> T:
        """fn() on a pool thread, within the time limit."""
        if self.stopping:
            raise ShuttingDown
        if self.full:
            raise Overloaded
        loop = asyncio.get_running_loop()
        future = self._submit(fn)
        self.held += 1
        self._waiting.add(future)

        def release(_) -> None:
            try:
                loop.call_soon_threadsafe(self._release, future)
            except RuntimeError:  # the loop has closed: the server is stopping
                pass

        future.add_done_callback(release)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), self.timeout)
        except TimeoutError:
            raise CheckTimeout from None
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if future.cancelled() and self.stopping and not (task and task.cancelling()):
                raise ShuttingDown from None  # stop() cancelled it in the queue; the request itself goes on
            raise

    async def warm(self, fn: Callable[[], T]) -> T:
        """fn() on a pool thread with no time limit and no bound: the start-up load of the classifier."""
        return await asyncio.wrap_future(self._submit(fn))

    def stop(self) -> None:
        """The server is stopping: take no more checks, and cancel those still queued. Running ones go on."""
        self.stopping = True
        for future in list(self._waiting):
            future.cancel()  # False for a running check: a thread can't be stopped half way

    def shutdown(self) -> None:
        """Stop, and end each thread once its check, if any, is done."""
        self.stop()
        for _ in range(self._threads):
            self._jobs.put(None)

    def _submit(self, fn: Callable[[], T]) -> "Future[T]":
        future: Future = Future()
        self._jobs.put((future, fn))
        return future

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            future, fn = job
            if not future.set_running_or_notify_cancel():  # cancelled while it waited
                continue
            try:
                result = fn()
            except BaseException as error:  # handed to the request that waits for it
                future.set_exception(error)
            else:
                future.set_result(result)

    def _release(self, future: Future) -> None:
        self.held -= 1
        self._waiting.discard(future)
