"""Time limits and bounds on connections, against a live `ravel-security serve`: a request that stops arriving is cut
off, a stopping server doesn't wait on it for ever, and the number of open connections is capped."""

import json
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from live_server import KEY, Live, clean_env, closed_within, free_port, open_request, read_reply, request, wait_ready

from ravel.server.settings import Settings

BODY = json.dumps({"text": "hello"}).encode()


@pytest.fixture(scope="module")
def quick():
    """A server whose body and header deadlines are short, so a test can pass them."""
    live = Live(RAVEL_API_KEY=KEY, RAVEL_BODY_TIMEOUT="0.5", RAVEL_HEADER_TIMEOUT="0.5")
    yield live
    live.stop()


def test_a_body_that_stops_arriving_is_answered_408_and_the_connection_closed(quick):
    sock = open_request(quick.port, length=1000, sent=b'{"text": "hel')
    started = time.monotonic()
    r = read_reply(sock, timeout=5)
    assert 0.4 < time.monotonic() - started < 3
    assert r.status == 408 and r.headers["connection"] == "close"
    assert r.json["error"]["code"] == "body_timeout" and r.json["error"]["request_id"] == r.headers["x-request-id"]
    assert closed_within(sock, 2)
    assert quick.request("POST", "/v1/check", {"text": "hello"}).status == 200  # and it serves on
    line = quick.logged(r.headers["x-request-id"])
    assert line["status"] == 408 and "hel" not in json.dumps(line)


def test_a_body_that_passes_the_limit_then_stops_arriving_is_answered_413_not_408(quick):
    limit = Settings().max_body_bytes  # quick's limit
    sock = open_request(quick.port, length=limit + 1000, sent=b"x" * (limit + 10))  # over it, and not all sent
    started = time.monotonic()
    r = read_reply(sock, timeout=5)
    assert 0.4 < time.monotonic() - started < 3  # the server waited for the rest, up to the body deadline
    assert r.status == 413 and r.json["error"]["code"] == "body_too_large" and r.headers["connection"] == "close"
    assert closed_within(sock, 2)


def test_the_body_deadline_counts_the_whole_body_not_each_piece(quick):
    sock = open_request(quick.port, length=len(BODY), sent=BODY[:2])
    for i in range(2, len(BODY)):  # each piece well within 0.5 s, the whole body not
        time.sleep(0.1)
        try:
            sock.sendall(BODY[i:i + 1])
        except OSError:  # cut off: the answer below says why
            break
    assert read_reply(sock, timeout=5).status == 408


def test_a_slow_body_within_the_deadline_is_read_even_after_the_header_deadline():
    live = Live(RAVEL_API_KEY=KEY, RAVEL_BODY_TIMEOUT="5", RAVEL_HEADER_TIMEOUT="0.3")
    try:
        sock = open_request(live.port, length=len(BODY), sent=BODY[:3])
        time.sleep(1)  # past the header deadline: it no longer applies once the headers are in
        sock.sendall(BODY[3:])
        assert read_reply(sock).status == 200
    finally:
        live.stop()


def test_headers_that_stop_arriving_close_the_connection(quick):
    sock = socket.create_connection(("127.0.0.1", quick.port))
    sock.sendall(b"POST /v1/check HTTP/1.1\r\nHost: 127.0.0.1\r\n")
    assert closed_within(sock, 3)
    silent = socket.create_connection(("127.0.0.1", quick.port))
    assert closed_within(silent, 3)


def test_a_connection_gets_the_header_deadline_again_after_each_answer(quick):
    sock = socket.create_connection(("127.0.0.1", quick.port))
    request = b"GET /v1/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
    sock.sendall(request)
    assert read_reply(sock).status == 200
    time.sleep(0.2)  # within the deadline: the connection is kept and serves the next request
    sock.sendall(request)
    assert read_reply(sock).status == 200
    sock.sendall(b"GET /v1/health HTTP/1.1\r\n")  # and a request that stops half way through its headers
    assert closed_within(sock, 3)


def headers_in_two_pieces(port: int, padding: int) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", port))
    sock.sendall(b"GET /v1/health HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Padding: " + b"p" * padding)
    time.sleep(0.2)  # the server has read the first piece and holds it, incomplete
    sock.sendall(b"\r\n\r\n")
    return sock


def test_headers_held_incomplete_over_the_size_limit_are_refused(quick):
    sock = headers_in_two_pieces(quick.port, 20_000)
    try:
        assert read_reply(sock, timeout=5).status == 400
    except ConnectionError:  # or the connection is closed with no answer
        pass
    assert read_reply(headers_in_two_pieces(quick.port, 4_000)).status == 200


def test_an_idle_kept_alive_connection_is_closed_after_5_s(server):
    sock = socket.create_connection(("127.0.0.1", server.port))
    sock.sendall(b"GET /v1/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
    assert read_reply(sock).status == 200
    assert not closed_within(sock, 4.5)  # the header deadline (10 s) is not the one that closes it
    assert closed_within(sock, 1)


def test_connections_past_the_cap_are_refused_until_one_closes():
    live = Live(RAVEL_API_KEY=KEY, RAVEL_MAX_CONNECTIONS="2")
    try:
        held = [socket.create_connection(("127.0.0.1", live.port))]
        time.sleep(0.2)
        assert live.request("GET", "/v1/health", key=None).status == 200  # two open: the one held, and this one
        held.append(socket.create_connection(("127.0.0.1", live.port)))
        time.sleep(0.2)
        assert live.request("GET", "/v1/health", key=None).status == 503
        for sock in held:
            sock.close()
        time.sleep(0.2)
        assert live.request("GET", "/v1/health", key=None).status == 200
    finally:
        live.stop()


def test_a_client_that_goes_away_mid_body_is_logged_and_nothing_is_checked(quick):
    sock = open_request(quick.port, length=1000, sent=b'{"text": "a', headers={"X-Request-ID": "gone-mid-body"})
    time.sleep(0.1)
    sock.close()
    line = quick.logged("gone-mid-body")
    assert line["status"] == 0 and line["disconnected"] is True and "text_sha" not in line


def test_a_websocket_upgrade_is_answered_as_plain_http(quick):
    r = quick.request("GET", "/v1/health", key=None, headers={
        "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        "Sec-WebSocket-Version": "13"})
    assert r.status == 200 and r.json == {"status": "ok"} and "upgrade" not in r.headers


def test_answers_carry_no_server_header(quick):
    r = quick.request("GET", "/v1/health", key=None)
    assert "server" not in r.headers


def test_a_stopping_server_ends_a_request_still_open_and_exits_within_the_shutdown_time():
    live = Live(RAVEL_API_KEY=KEY, RAVEL_BODY_TIMEOUT="30", RAVEL_SHUTDOWN_TIMEOUT="1")
    try:
        sock = open_request(live.port, length=1000, sent=b'{"text": "hel')
        time.sleep(0.2)
        started = time.monotonic()
        live.process.send_signal(signal.SIGTERM)
        # uvicorn ends by raising the signal it caught again: exit -15 here, 0 as PID 1 in a container
        assert live.process.wait(10) in (0, -signal.SIGTERM)
        assert time.monotonic() - started < 5
        r = read_reply(sock, timeout=2)  # told to send it again, in JSON, and the connection closed
        assert r.status == 503 and r.json["error"]["code"] == "shutting_down" and r.headers["connection"] == "close"
        assert closed_within(sock, 2)
        assert all(isinstance(line, dict) for line in live.log_lines())  # every line JSON, the ending included
        assert "hel" not in live.log()
    finally:
        live.stop()


def test_a_stopping_server_answers_a_check_still_running_and_exits_without_waiting_for_it():
    port = free_port()
    process = subprocess.Popen([sys.executable, str(Path(__file__).with_name("slow_server.py")), str(port), KEY],
                               env=clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_ready(port, process)
        box = []
        thread = threading.Thread(target=lambda: box.append(request(port, "POST", "/v1/check", {"text": "hello"})))
        thread.start()
        time.sleep(0.5)  # the check is running, for a minute
        started = time.monotonic()
        process.send_signal(signal.SIGTERM)
        assert process.wait(10) in (0, -signal.SIGTERM)
        assert time.monotonic() - started < 5  # the shutdown wait (1 s), not the check's minute
        thread.join(5)
        r = box[0]
        assert r.status == 503 and r.json["error"]["code"] == "shutting_down" and r.headers["connection"] == "close"
    finally:
        process.kill()
        process.wait()
