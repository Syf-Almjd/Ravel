"""
The server reads no request body over its limit, JSON or upload, and runs no route for one: a larger one is answered
413 before it is read when its length is declared, and as soon as it passes the limit when it is not.
"""

import asyncio
import importlib
import json
import sys

import pytest

import config

LIMIT = config.MAX_BODY_BYTES


def call(path, headers, chunks, method="POST"):
    """Send one request straight to the application. Returns the status and how many body chunks it read."""
    read = []
    pending = list(chunks)

    async def receive():
        if not pending:
            return {"type": "http.disconnect"}
        read.append(1)
        return {"type": "http.request", "body": pending.pop(0), "more_body": bool(pending)}

    sent = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 1234), "server": ("testserver", 80),
    }
    asyncio.run(sys.modules["app"].app(scope, receive, send))
    return next(m["status"] for m in sent if m["type"] == "http.response.start"), len(read)


def test_the_limit_is_one_mebibyte_by_default():
    assert LIMIT == 1_048_576
    assert sys.modules["app"].app.max_body_size == LIMIT


def test_a_json_body_over_the_limit_is_refused(client):
    body = json.dumps({"email": "a@example.com", "password": "x" * LIMIT})
    resp = client.post("/api/auth/login", content=body, headers={"Content-Type": "application/json"})
    assert resp.status_code == 413


def test_a_json_body_of_exactly_the_limit_is_read(client):
    body = json.dumps({"email": "a@example.com", "password": ""})
    body = body.replace('""', '"' + "x" * (LIMIT - len(body)) + '"')
    assert len(body) == LIMIT
    resp = client.post("/api/auth/login", content=body, headers={"Content-Type": "application/json"})
    assert resp.status_code == 401


def test_an_upload_over_the_limit_is_refused_before_any_of_it_is_read(client, regular_user):
    _, headers = regular_user
    headers = {**headers, "Content-Type": "multipart/form-data; boundary=b", "Content-Length": str(LIMIT + 1)}
    assert call("/api/memories/import", headers, [b"x" * 1000] * 3) == (413, 0)


def test_a_json_body_over_the_limit_is_refused_before_any_of_it_is_read(client):
    headers = {"Content-Type": "application/json", "Content-Length": str(10 * LIMIT)}
    assert call("/api/auth/login", headers, [b"{" + b" " * 1000] * 3) == (413, 0)


def test_a_body_without_a_length_is_refused_once_it_passes_the_limit(client):
    chunk = b" " * (LIMIT // 2)
    status, read = call("/api/auth/login", {"Content-Type": "application/json"}, [b"{", chunk, chunk, chunk, chunk])
    assert status == 413
    assert read == 3  # the third chunk took the body over the limit, and nothing after it was read


def test_a_route_that_reads_no_body_does_not_run_when_the_declared_body_is_over_the_limit(client, regular_user):
    _, headers = regular_user
    memory = client.post("/api/memories", json={"memory_type": "fact", "content": "Likes tea"}, headers=headers)
    over = {**headers, "Content-Length": str(LIMIT + 1)}
    assert call(f"/api/memories/{memory.json()['id']}", over, [b""], "DELETE") == (413, 0)
    assert call("/api/auth/logout", over, [b""]) == (413, 0)
    assert [m["content"] for m in client.get("/api/memories", headers=headers).json()] == ["Likes tea"]
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_a_route_that_reads_no_body_does_not_run_when_a_body_without_a_length_passes_the_limit(client, regular_user):
    _, headers = regular_user
    memory = client.post("/api/memories", json={"memory_type": "fact", "content": "Likes tea"}, headers=headers)
    chunk = b"x" * (LIMIT // 2)
    assert call(f"/api/memories/{memory.json()['id']}", headers, [chunk] * 3, "DELETE") == (413, 3)
    assert call("/api/auth/logout", headers, [chunk] * 3) == (413, 3)
    assert [m["content"] for m in client.get("/api/memories", headers=headers).json()] == ["Likes tea"]
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_a_body_without_a_length_within_the_limit_reaches_the_route_whole(client):
    body = json.dumps({"email": "a@example.com", "password": "x" * (LIMIT - 100)}).encode()
    chunks = [body[n:n + 4096] for n in range(0, len(body), 4096)]
    assert call("/api/auth/login", {"Content-Type": "application/json"}, chunks) == (401, len(chunks))


@pytest.mark.parametrize("length", ["9" * 30, "1x", "-1", " 1048577 "])
def test_a_declared_length_that_is_not_a_whole_number_within_the_limit_is_refused(client, length):
    assert call("/api/auth/login", {"Content-Length": length}, [b""]) == (413, 0)


def test_a_declared_length_within_the_limit_reaches_the_route(client, regular_user):
    _, headers = regular_user
    assert call("/api/auth/me", {**headers, "Content-Length": str(LIMIT)}, [b""], "GET")[0] == 200


@pytest.mark.parametrize("value", ["1", "4096", "1048576"])
def test_the_limit_can_be_set_lower(value):
    assert config.body_limit(value) == int(value)


@pytest.mark.parametrize("value", ["1048577", "10000000", "0", "", "-1", "1e6", "1 MB", " 4096", "²"])
def test_a_limit_above_one_mebibyte_or_not_a_whole_number_stops_the_server(value):
    with pytest.raises(ValueError, match="RAVEL_MAX_BODY_BYTES"):
        config.body_limit(value)


def test_the_limit_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("RAVEL_MAX_BODY_BYTES", "65536")
    try:
        assert importlib.reload(config).MAX_BODY_BYTES == 65536
    finally:
        monkeypatch.delenv("RAVEL_MAX_BODY_BYTES")
        importlib.reload(config)
    assert config.MAX_BODY_BYTES == 1_048_576
