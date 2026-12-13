"""
At most MAX_DB_REQUESTS requests use the database at once, and the pool has a connection for each of them and for
each worker thread, so that no request waits for a connection.
"""

import asyncio

import anyio
import pytest
from fastapi import HTTPException

import database


def test_past_the_limit_a_request_is_answered_503_with_retry_after_until_one_ends():
    held = [database.get_db() for _ in range(database.MAX_DB_REQUESTS)]
    for request in held:
        next(request)
    with pytest.raises(HTTPException) as busy:
        next(database.get_db())
    assert (busy.value.status_code, busy.value.headers) == (503, {"Retry-After": "5"})
    held.pop().close()  # One request ends
    another = database.get_db()
    next(another)
    for request in [*held, another]:
        request.close()


def test_a_request_turned_away_takes_no_place():
    for _ in range(3):
        with pytest.raises(HTTPException):
            held = [database.get_db() for _ in range(database.MAX_DB_REQUESTS + 1)]
            try:
                for request in held:
                    next(request)
            finally:
                for request in held:
                    request.close()


def test_the_pool_has_a_connection_for_every_request_let_in_and_every_worker_thread():
    async def worker_threads():
        return anyio.to_thread.current_default_thread_limiter().total_tokens

    assert database.WORKER_THREADS == asyncio.run(worker_threads())
    pool = database.engine.pool
    assert (pool.size(), pool._max_overflow) == (database.MAX_DB_REQUESTS, database.WORKER_THREADS)
