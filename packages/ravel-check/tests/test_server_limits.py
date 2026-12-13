"""The server's size limits, against a live server whose limits are small (conftest.LIMITS): the request body, one
text, and the number of texts in a batch. Each is answered 413 with its own code. A body over the limit is read to its
end and dropped, up to DRAIN_BYTES past the limit, so that the client gets the answer; a longer one is cut off."""

import json
import socket

import pytest
from conftest import LIMITS
from live_server import KEY

from ravel.server.gate import DRAIN_BYTES

BODY = int(LIMITS["RAVEL_MAX_BODY_BYTES"])
TEXT = int(LIMITS["RAVEL_MAX_TEXT_BYTES"])
BATCH = int(LIMITS["RAVEL_MAX_BATCH"])
HEAD = (f"POST /v1/check HTTP/1.1\r\nHost: test\r\nAuthorization: Bearer {KEY}\r\n"
        "Content-Type: application/json\r\n").encode()


def exchange(port: int, data: bytes, seconds: float = 5) -> bytes:
    """Send data over a raw socket and read the answer until the server closes the connection. A timeout fails the
    test: the server should answer without waiting for more of the body."""
    with socket.create_connection(("127.0.0.1", port), timeout=seconds) as s:
        s.sendall(data)
        answer = b""
        while chunk := s.recv(65536):
            answer += chunk
    return answer


def status_and_body(answer: bytes) -> tuple[int, dict]:
    head, _, body = answer.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(body)


def assert_too_large(answer: bytes) -> None:
    status, body = status_and_body(answer)
    assert status == 413 and body["error"]["code"] == "body_too_large" and str(BODY) in body["error"]["message"]
    assert b"connection: close" in answer.lower()


@pytest.mark.parametrize("length, expect", [(BODY + DRAIN_BYTES + 1, ""), (BODY + 1, "Expect: 100-continue\r\n")])
def test_a_declared_length_over_the_limit_is_answered_before_any_body_is_sent(server, length, expect):
    # too much to read and drop, or a client that waits to be told to send the body
    answer = exchange(server.port, HEAD + f"Content-Length: {length}\r\n{expect}\r\n".encode())  # and no body
    assert answer.startswith(b"HTTP/1.1 413 ")
    assert_too_large(answer)


@pytest.mark.parametrize("over", [1, DRAIN_BYTES])
def test_a_body_over_the_limit_is_read_to_its_end_so_the_client_gets_the_413(server, over):
    # The server reads the rest and drops it before it answers: a client still sending when the connection closes
    # can lose the answer to a reset. Several times, since that loss depends on timing.
    data = HEAD + f"Content-Length: {BODY + over}\r\n\r\n".encode() + b"x" * (BODY + over)
    for _ in range(10):
        assert_too_large(exchange(server.port, data))


def test_a_chunked_body_over_the_limit_is_read_to_its_end_so_the_client_gets_the_413(server):
    chunk = b"x" * 16384
    count = (BODY + DRAIN_BYTES) // len(chunk)  # over the limit, and within what is read past it
    assert count * len(chunk) > BODY
    data = HEAD + b"Transfer-Encoding: chunked\r\n\r\n"
    data += (hex(len(chunk))[2:].encode() + b"\r\n" + chunk + b"\r\n") * count + b"0\r\n\r\n"
    for _ in range(10):
        assert_too_large(exchange(server.port, data))


def test_a_body_far_over_the_limit_is_cut_off_without_being_read(server):
    chunk = b"x" * 65536
    piece = hex(len(chunk))[2:].encode() + b"\r\n" + chunk + b"\r\n"
    sent, most = 0, 64 * 1_048_576
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as s:
        s.sendall(HEAD + b"Transfer-Encoding: chunked\r\n\r\n")
        try:
            while sent < most:
                s.sendall(piece)
                sent += len(chunk)
        except TimeoutError:
            pytest.fail("the server stopped reading the body but kept the connection open")
        except OSError:  # reset, or the pipe broken: the server closed the connection
            pass
    # what the server read, then what the sockets' buffers held when it closed: far less than was offered
    assert BODY + DRAIN_BYTES <= sent < 32 * 1_048_576


def test_a_chunked_body_is_cut_off_as_soon_as_it_passes_what_is_read_past_the_limit(server):
    size = BODY + DRAIN_BYTES + 1  # all sent, and the body still not ended: the server must not wait for the rest
    data = HEAD + b"Transfer-Encoding: chunked\r\n\r\n" + hex(size + 100)[2:].encode() + b"\r\n" + b"x" * size
    assert_too_large(exchange(server.port, data))  # read to the last byte sent, so nothing is lost to a reset


def test_a_body_at_the_limit_is_read(server):
    text = "a" * TEXT
    body = json.dumps({"text": text, "policy": {"classifier": False}})
    padded = body[:-1] + " " * (BODY - len(body)) + "}"  # JSON allows the spaces; exactly BODY bytes
    assert len(padded.encode()) == BODY
    r = server.request("POST", "/v1/check", raw=padded.encode())
    assert r.status == 200


def test_one_text_may_be_as_long_as_the_limit_counted_in_utf8_bytes(server):
    at_limit = "\u00e9" * (TEXT // 2)  # two bytes each
    r = server.request("POST", "/v1/check", {"text": at_limit, "policy": {"classifier": False}})
    assert r.status == 200
    r = server.request("POST", "/v1/check", {"text": at_limit + "a", "policy": {"classifier": False}})
    assert r.status == 413 and r.json["error"]["code"] == "text_too_large"
    assert f"{TEXT + 1} bytes" in r.json["error"]["message"] and str(TEXT) in r.json["error"]["message"]


def test_a_lone_surrogate_counts_as_three_bytes(server):
    raw = json.dumps({"text": "a" * (TEXT - 2) + "\ud800"}).encode()
    assert server.request("POST", "/v1/check", raw=raw).json["error"]["code"] == "text_too_large"
    raw = json.dumps({"text": "a" * (TEXT - 3) + "\ud800"}).encode()
    assert server.request("POST", "/v1/check", raw=raw).status == 200


def test_text_over_the_librarys_input_limit_but_under_the_servers_gets_the_librarys_verdict(server):
    text = "dose " * 3500  # 17500 bytes: over Policy.max_bytes (16384), under the server's limit
    r = server.request("POST", "/v1/check", {"text": text})
    assert r.status == 200 and r.json["blocked"]
    assert [(f["code"], f["blocks"]) for f in r.json["reasons"]] == [("payload_too_large", True)]
    r = server.request("POST", "/v1/check", {"text": text, "policy": "documents"})
    assert r.status == 200 and not r.json["blocked"] and r.json["flagged"]


def test_a_batch_may_hold_up_to_the_limit(server):
    r = server.request("POST", "/v1/check/batch", {"items": [{"text": "hello"}] * BATCH})
    assert r.status == 200 and len(r.json["results"]) == BATCH
    r = server.request("POST", "/v1/check/batch", {"items": [{"text": "hello"}] * (BATCH + 1)})
    assert r.status == 413 and r.json["error"]["code"] == "batch_too_large"
    assert f"{BATCH + 1} items" in r.json["error"]["message"]


@pytest.mark.parametrize("at", [0, 2])
def test_a_text_over_the_limit_in_a_batch_is_named(server, at):
    items = [{"text": "hello"}] * 3
    items[at] = {"text": "a" * (TEXT + 1)}
    r = server.request("POST", "/v1/check/batch", {"items": items})
    assert r.status == 413 and r.json["error"]["code"] == "text_too_large"
    assert r.json["error"]["message"].startswith(f"items[{at}]: ")


def test_a_chunked_body_one_byte_over_the_limit_is_refused(server):
    body = b"x" * (BODY + 1)
    data = HEAD + b"Transfer-Encoding: chunked\r\n\r\n" + hex(len(body))[2:].encode() + b"\r\n" + body + b"\r\n0\r\n\r\n"
    status, answer = status_and_body(exchange(server.port, data))
    assert status == 413 and answer["error"]["code"] == "body_too_large"
