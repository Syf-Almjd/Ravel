"""Checks run on a bounded pool of threads, off the event loop. These tests serve the app with uvicorn in a thread,
on a real socket, with a check function that waits until the test lets it go, so a check can be held mid-way."""

import asyncio
import json
import threading
import time

import pytest
from live_server import KEY, HeldCheck, InProcess, open_request, read_reply

from ravel.server import serving
from ravel.server.app import create_app
from ravel.server.gate import Gate
from ravel.server.pool import CheckPool, CheckTimeout, ShuttingDown
from ravel.server.settings import Settings


@pytest.fixture
def held():
    servers = []

    def start(**options):
        check = HeldCheck()
        settings = Settings(api_key=KEY, **options)  # served as `ravel-security serve` serves it
        server = InProcess(create_app(settings, check_fn=check), **serving.uvicorn_options(settings))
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


def assert_shutting_down(r) -> None:
    assert r.status == 503 and r.headers["content-type"] == "application/json", (r.status, r.body)
    assert r.json["error"]["code"] == "shutting_down" and r.headers["connection"] == "close"


def test_checks_still_queued_when_the_server_stops_are_answered_503_at_once(held):
    server, check = held(threads=1, max_queue=2, shutdown_timeout=5)
    running, first = in_background(server)
    assert check.entered.acquire(timeout=10)
    queued = [in_background(server) for _ in range(2)]
    time.sleep(0.3)  # both wait in the queue
    started = time.monotonic()
    server.server.should_exit = True  # what SIGTERM does
    for thread, _ in queued:
        thread.join(3)
    assert time.monotonic() - started < 2  # at once, not after the 5 s the server waits for open requests
    for _, box in queued:
        assert_shutting_down(box[0])
    check.go.set()  # the check that was running is still answered
    running.join(10)
    assert first[0].status == 200
    assert not check.entered.acquire(timeout=0.2)  # the queued checks never ran


def test_a_check_still_running_when_the_shutdown_wait_ends_is_answered_503_in_json(held, caplog):
    server, check = held(threads=1, shutdown_timeout=0.5)
    thread, box = in_background(server)
    assert check.entered.acquire(timeout=10)
    server.server.should_exit = True
    thread.join(5)
    assert_shutting_down(box[0])
    assert "Exception in ASGI application" not in caplog.text


def test_a_pool_that_fills_while_the_body_is_read_is_answered_503_overloaded(held):
    server, check = held(threads=1, max_queue=0)
    body = json.dumps({"text": "hello"}).encode()
    sock = open_request(server.port, length=len(body), sent=body[:3])  # the pool is empty: no early refusal
    time.sleep(0.2)
    running, first = in_background(server)
    assert check.entered.acquire(timeout=10)  # now every place is taken
    sock.sendall(body[3:])
    r = read_reply(sock)
    assert r.status == 503 and r.json["error"]["code"] == "overloaded" and r.headers["retry-after"] == "1"
    check.go.set()
    running.join(10)
    assert first[0].status == 200


def test_a_request_without_the_key_is_answered_401_even_when_the_pool_is_full(held):
    server, check = held(threads=1, max_queue=0)
    running, _ = in_background(server)
    assert check.entered.acquire(timeout=10)
    r = server.request("POST", "/v1/check", {"text": "hello"}, key=None)
    assert r.status == 401 and r.json["error"]["code"] == "unauthorized"  # the key first, then the early refusals
    check.go.set()
    running.join(10)


def test_a_body_that_arrives_once_the_server_is_stopping_is_not_checked(held):
    server, check = held(threads=1, shutdown_timeout=5)
    body = json.dumps({"text": "hello"}).encode()
    sock = open_request(server.port, length=len(body), sent=body[:3])
    time.sleep(0.2)
    server.server.should_exit = True
    time.sleep(0.5)  # stopping, and waiting for this request
    sock.sendall(body[3:])
    assert_shutting_down(read_reply(sock))
    assert not check.entered.acquire(timeout=0.2)


def test_once_stopping_a_check_is_refused_before_its_body_is_read():
    app = create_app(Settings(api_key=KEY), check_fn=HeldCheck())
    assert app.precheck("/v1/check")[1] == "starting"
    app.stop()
    for path in ("/v1/check", "/v1/check/batch"):
        status, code, _, headers = app.precheck(path)
        assert (status, code, headers) == (503, "shutting_down", {"connection": "close"})
    assert app.precheck("/v1/version") is None


def test_a_request_the_server_cancels_as_it_stops_is_answered_503_and_its_connection_closed():
    async def cancelled(scope, receive, send):  # what uvicorn does to a request still open after the shutdown wait
        raise asyncio.CancelledError

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    sent = []

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/v1/check", "headers": [(b"content-type", b"application/json")]}
    asyncio.run(Gate(cancelled, Settings())(scope, receive, send))
    assert sent[0]["status"] == 503 and (b"connection", b"close") in sent[0]["headers"]
    assert json.loads(sent[1]["body"])["error"]["code"] == "shutting_down"


def test_the_gate_counts_a_request_while_it_is_open_and_down_once_it_is_answered():
    """The count the stop waits on: a request answered, one that failed, and one refused must each leave it."""
    seen = []

    async def app(scope, receive, send):
        seen.append(gate.open_requests)
        if scope["path"] == "/v1/fail":
            raise RuntimeError("failed")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        pass

    gate = Gate(app, Settings(api_key=KEY))
    for path, key in [("/v1/version", KEY), ("/v1/fail", KEY), ("/v1/version", "wrong")]:
        scope = {"type": "http", "method": "GET", "path": path, "headers": [(b"authorization", f"Bearer {key}".encode())]}
        asyncio.run(gate(scope, receive, send))
        assert gate.open_requests == 0, path
    assert seen == [1, 1]  # the request without the key never reached the app


def stop_time(gate: Gate, while_running) -> float:
    """Start the app's lifespan, call while_running(gate) once it has started, then stop it: the seconds the stop took."""
    async def main() -> float:
        inbox: asyncio.Queue = asyncio.Queue()
        sent = []

        async def send(message):
            sent.append(message["type"])

        lifespan = asyncio.create_task(gate({"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}, inbox.get,
                                            send))
        await inbox.put({"type": "lifespan.startup"})
        for _ in range(3000):
            if sent:
                break
            await asyncio.sleep(0.01)
        assert sent == ["lifespan.startup.complete"]
        while_running(gate)
        started = time.monotonic()
        await inbox.put({"type": "lifespan.shutdown"})
        await asyncio.wait_for(lifespan, 10)
        assert sent[-1] == "lifespan.shutdown.complete"
        return time.monotonic() - started

    return asyncio.run(main())


def test_the_stop_waits_for_the_requests_still_writing_their_503():
    def answered_soon(gate):  # a request uvicorn has just cancelled, writing its 503 for 0.3 s
        gate.open_requests += 1
        asyncio.get_running_loop().call_later(0.3, lambda: setattr(gate, "open_requests", gate.open_requests - 1))

    assert 0.25 < stop_time(create_app(Settings(api_key=KEY)), answered_soon) < 0.9


def test_the_stop_waits_one_second_at_most():
    def never_answered(gate):
        gate.open_requests += 1

    assert 0.9 < stop_time(create_app(Settings(api_key=KEY)), never_answered) < 2.5


def test_the_pool_forgets_each_check_once_it_is_done():
    """Whatever the end of a check (an answer, an error, the time limit, cancelled in the queue), the pool lets it go:
    nothing of it is held for the life of the server."""
    def fail():
        raise ValueError("no")

    async def main():
        pool = CheckPool(threads=1, max_queue=4, timeout=5)
        assert await pool.run(lambda: 1) == 1
        with pytest.raises(ValueError):
            await pool.run(fail)
        go = threading.Event()
        pool.timeout = 0.1
        with pytest.raises(CheckTimeout):
            await pool.run(lambda: go.wait(5))
        pool.timeout = 5
        queued = asyncio.ensure_future(pool.run(lambda: 2))  # behind the check that timed out, still running
        await asyncio.sleep(0.05)
        pool.stop()
        with pytest.raises(ShuttingDown):
            await queued
        go.set()
        for _ in range(500):
            if pool.held == 0 and not pool._waiting:
                break
            await asyncio.sleep(0.01)
        assert pool.held == 0 and pool._waiting == set()
        pool.shutdown()

    asyncio.run(main())
