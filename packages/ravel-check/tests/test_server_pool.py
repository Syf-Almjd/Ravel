"""Checks run on a bounded pool of threads, off the event loop. These tests serve the app with uvicorn in a thread,
on a real socket, with a check function that waits until the test lets it go, so a check can be held mid-way."""

import threading
import time

import pytest
from live_server import KEY, HeldCheck, InProcess, open_request, read_reply

from ravel.server.app import create_app
from ravel.server.settings import Settings


@pytest.fixture
def held():
    servers = []

    def start(**settings):
        check = HeldCheck()
        server = InProcess(create_app(Settings(api_key=KEY, **settings), check_fn=check))
        servers.append((server, check))
        return server, check

    yield start
    for server, check in servers:
        check.go.set()
        server.stop()


def in_background(server, path="/v1/check", body=None):
    """Send a request from another thread; the result is in box[0] when the thread ends."""
    box = []
    thread = threading.Thread(target=lambda: box.append(server.request("POST", path, body or {"text": "hello"})))
    thread.start()
    return thread, box


def test_the_server_answers_while_a_check_runs(held):
    server, check = held(threads=1)
    thread, box = in_background(server)
    assert check.entered.acquire(timeout=10)  # the check is running on its thread, and is held there
    started = time.perf_counter()
    assert server.request("GET", "/v1/health", key=None).status == 200
    assert time.perf_counter() - started < 1
    check.go.set()
    thread.join(10)
    assert box[0].status == 200


def test_a_full_pool_and_queue_is_answered_503_at_once(held):
    server, check = held(threads=1, max_queue=1)
    running, first = in_background(server)
    assert check.entered.acquire(timeout=10)
    waiting, second = in_background(server)
    time.sleep(0.3)  # the second is now in the queue
    started = time.perf_counter()
    r = server.request("POST", "/v1/check", {"text": "hello"})
    assert time.perf_counter() - started < 1
    assert r.status == 503 and r.headers["retry-after"] == "1"
    assert r.json["error"]["code"] == "overloaded"
    check.go.set()
    running.join(10)
    waiting.join(10)
    assert first[0].status == second[0].status == 200
    assert server.request("POST", "/v1/check", {"text": "hello"}).status == 200  # the places were given back


def test_a_batch_takes_one_place(held):
    server, check = held(threads=1, max_queue=0)
    thread, box = in_background(server, "/v1/check/batch", {"items": [{"text": "a"}, {"text": "b"}]})
    assert check.entered.acquire(timeout=10)
    assert server.request("POST", "/v1/check", {"text": "c"}).status == 503
    check.go.set()
    thread.join(10)
    assert box[0].status == 200 and len(box[0].json["results"]) == 2


def test_a_check_over_the_time_limit_is_answered_504_and_keeps_its_place_until_it_ends(held):
    server, check = held(threads=1, max_queue=0, timeout=0.3)
    r = server.request("POST", "/v1/check", {"text": "hello"})
    assert r.status == 504 and r.json["error"]["code"] == "timeout"
    # The thread can't be stopped, so its place stays taken until the check ends.
    assert server.request("POST", "/v1/check", {"text": "hello"}).json["error"]["code"] == "overloaded"
    check.go.set()
    deadline = time.monotonic() + 10
    while server.request("POST", "/v1/check", {"text": "hello"}).status != 200:
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_a_queued_check_that_times_out_never_runs(held):
    server, check = held(threads=1, max_queue=1, timeout=0.5)
    running, _ = in_background(server, body={"text": "first"})
    assert check.entered.acquire(timeout=10)
    r = server.request("POST", "/v1/check", {"text": "second"})  # waits in the queue, then gives up
    assert r.status == 504
    check.go.set()
    running.join(10)
    time.sleep(0.2)
    assert not check.entered.acquire(timeout=0.2)  # only the first check ever ran


def test_a_full_pool_refuses_a_check_before_its_body_is_read(held):
    server, check = held(threads=1, max_queue=0)
    running, first = in_background(server)
    assert check.entered.acquire(timeout=10)
    sock = open_request(server.port, length=900_000)  # the body is never sent: the answer can't wait for it
    started = time.perf_counter()
    r = read_reply(sock, timeout=3)
    assert time.perf_counter() - started < 1
    assert r.status == 503 and r.json["error"]["code"] == "overloaded" and r.headers["retry-after"] == "1"
    assert server.request("GET", "/v1/version").status == 200  # a route that runs no check is not refused
    check.go.set()
    running.join(10)
    assert first[0].status == 200
