"""
At most MAX_DB_REQUESTS requests use the database at once, and MAX_DB_REQUESTS_PER_CALLER of them from one caller (an
account, or for a request without a token, an address), and the pool has a connection for each of them and for each
worker thread, so that no request waits for a connection.
"""

import asyncio

import anyio
import pytest
from fastapi import HTTPException
from starlette.requests import Request

import database


def request_from(account: str | None = None, address: str = "127.0.0.1") -> Request:
    """A request with a checked token of `account`, or without a token, from `address`."""
    request = Request({"type": "http", "headers": [], "client": (address, 1234)})
    if account is not None:
        request.state.account_id = account
    return request


def callers(count: int) -> list[Request]:
    """Requests from `count` callers, each holding fewer places than one caller may."""
    return [request_from(f"account-{n // database.MAX_DB_REQUESTS_PER_CALLER}") for n in range(count)]


def test_past_the_limit_a_request_is_answered_503_with_retry_after_until_one_ends():
    held = [database.get_db(request) for request in callers(database.MAX_DB_REQUESTS)]
    for request in held:
        next(request)
    with pytest.raises(HTTPException) as busy:
        next(database.get_db(request_from("someone-else")))
    assert (busy.value.status_code, busy.value.headers) == (503, {"Retry-After": "5"})
    held.pop().close()  # One request ends
    another = database.get_db(request_from("someone-else"))
    next(another)
    for request in [*held, another]:
        request.close()


def test_a_request_turned_away_takes_no_place():
    for _ in range(3):
        with pytest.raises(HTTPException):
            held = [database.get_db(request) for request in callers(database.MAX_DB_REQUESTS + 1)]
            try:
                for request in held:
                    next(request)
            finally:
                for request in held:
                    request.close()


@pytest.mark.parametrize("caller", [{"account": "user-1"}, {"address": "10.0.0.1"}, {"address": "2001:db8::1"}])
def test_one_caller_holds_at_most_its_share_of_the_places_and_the_others_are_still_let_in(caller):
    assert database.MAX_DB_REQUESTS_PER_CALLER == 10
    held = [database.get_db(request_from(**caller)) for _ in range(database.MAX_DB_REQUESTS_PER_CALLER)]
    for request in held:
        next(request)
    try:
        with pytest.raises(HTTPException) as busy:
            next(database.get_db(request_from(**caller)))
        assert (busy.value.status_code, busy.value.headers) == (503, {"Retry-After": "5"})
        if "address" in caller and ":" in caller["address"]:  # Another address in the same /64 is the same caller
            with pytest.raises(HTTPException):
                next(database.get_db(request_from(address="2001:db8::2")))
        for other in (request_from("user-2"), request_from(address="10.0.0.2"), request_from(address="2001:db8:1::1")):
            another = database.get_db(other)
            next(another)
            another.close()
    finally:
        for request in held:
            request.close()
    assert database._db_requests == {}


def test_the_pool_has_a_connection_for_every_request_let_in_and_every_worker_thread():
    async def worker_threads():
        return anyio.to_thread.current_default_thread_limiter().total_tokens

    assert database.WORKER_THREADS == asyncio.run(worker_threads())
    pool = database.engine.pool
    assert (pool.size(), pool._max_overflow) == (database.MAX_DB_REQUESTS, database.WORKER_THREADS)
