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


CHUNKED = {"Transfer-Encoding": "chunked"}


def call(path, headers, chunks, method="POST", then=None):
    """Send one request straight to the application. Returns the status (None when there was no answer) and how many
    body chunks it read. then: "leave" when the client goes away after the chunks, before the end of the body, and
    "wait" when it sends nothing more."""
    return asyncio.run(request(path, headers, chunks, method, then))


async def request(path, headers, chunks, method="POST", then=None, address="127.0.0.1"):
    """call(), from `address`, on the running event loop."""
    read = []
    pending = list(chunks)

    async def receive():
        if not pending:
            if then == "wait":
                await asyncio.sleep(3600)
            return {"type": "http.disconnect"}
        read.append(1)
        return {"type": "http.request", "body": pending.pop(0), "more_body": bool(pending) or then is not None}

    sent = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (address, 1234), "server": ("testserver", 80),
    }
    await sys.modules["app"].app(scope, receive, send)
    return next((m["status"] for m in sent if m["type"] == "http.response.start"), None), len(read)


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
    status, read = call("/api/auth/login", {"Content-Type": "application/json", **CHUNKED}, [b"{", chunk, chunk, chunk, chunk])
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
    assert call(f"/api/memories/{memory.json()['id']}", {**headers, **CHUNKED}, [chunk] * 3, "DELETE") == (413, 3)
    assert call("/api/auth/logout", {**headers, **CHUNKED}, [chunk] * 3) == (413, 3)
    assert [m["content"] for m in client.get("/api/memories", headers=headers).json()] == ["Likes tea"]
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_a_body_without_a_length_within_the_limit_reaches_the_route_whole(client):
    body = json.dumps({"email": "a@example.com", "password": "x" * (LIMIT - 100)}).encode()
    chunks = [body[n:n + 4096] for n in range(0, len(body), 4096)]
    assert call("/api/auth/login", {"Content-Type": "application/json", **CHUNKED}, chunks) == (401, len(chunks))


def test_a_route_does_not_run_when_the_client_goes_away_before_the_end_of_its_body(client, regular_user):
    _, headers = regular_user
    assert call("/api/auth/logout", {**headers, **CHUNKED}, [b"x" * 100], then="leave") == (None, 1)
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_a_body_that_does_not_arrive_in_time_is_answered_408(client, regular_user, monkeypatch):
    _, headers = regular_user
    monkeypatch.setattr(sys.modules["app"], "BODY_READ_SECONDS", 0.2)
    assert call("/api/auth/logout", {**headers, **CHUNKED}, [b"x" * 100], then="wait") == (408, 1)
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_a_body_with_a_declared_length_that_does_not_arrive_in_time_is_answered_408_and_runs_no_route(
    client, regular_user, monkeypatch
):
    _, headers = regular_user
    monkeypatch.setattr(sys.modules["app"], "BODY_READ_SECONDS", 0.2)
    assert call("/api/auth/logout", {**headers, "Content-Length": "100"}, [b"x" * 10], then="wait") == (408, 1)
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_a_route_does_not_run_when_the_client_goes_away_before_the_end_of_its_declared_body(client, regular_user):
    _, headers = regular_user
    assert call("/api/auth/logout", {**headers, "Content-Length": "100"}, [b"x" * 10], then="leave") == (None, 1)
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_past_the_bodies_read_at_once_a_chunked_body_is_answered_503_and_each_read_gives_its_place_back(
    client, regular_user, monkeypatch
):
    _, headers = regular_user
    app_module = sys.modules["app"]
    monkeypatch.setattr(app_module, "BODY_READ_SECONDS", 0.2)
    monkeypatch.setattr(app_module, "MAX_BODIES_READING", 1)
    chunk = b"x" * (LIMIT // 2)
    login = {"Content-Type": "application/json", **CHUNKED}
    assert call("/api/auth/login", login, [b'{"email": "a@example.com", "password": "x"}'])[0] == 401
    assert call("/api/auth/login", login, [chunk] * 3)[0] == 413
    assert call("/api/auth/login", login, [b"{"], then="wait")[0] == 408
    assert call("/api/auth/login", login, [b"{"], then="leave")[0] is None
    assert call("/api/auth/me", headers, [b""], "GET")[0] == 200  # A request with no body is not counted
    monkeypatch.setattr(app_module, "MAX_BODIES_READING", 0)
    assert call("/api/auth/login", login, [b"{}"]) == (503, 0)


def test_one_address_reads_at_most_two_chunked_bodies_at_once(client, monkeypatch):
    app_module = sys.modules["app"]
    monkeypatch.setattr(app_module, "BODY_READ_SECONDS", 0.5)
    assert app_module.MAX_BODIES_READING_PER_ADDRESS == 2
    login = {"Content-Type": "application/json", **CHUNKED}
    body = [b'{"email": "a@example.com", "password": "x"}']

    async def run():
        slow = [asyncio.ensure_future(request("/api/auth/login", login, [b"{"], then="wait", address=address))
                for address in ("10.0.0.1", "10.0.0.1", "2001:db8::1")]
        await asyncio.sleep(0.1)  # Those bodies are now being read
        answers = [
            await request("/api/auth/login", login, body, address="10.0.0.1"),
            await request("/api/auth/login", login, body, address="2001:db8::1"),
            await request("/api/auth/login", login, body, address="2001:db8::2"),
            await request("/api/auth/login", login, body, address="10.0.0.2"),
        ]
        return answers, await asyncio.gather(*slow), await request("/api/auth/login", login, body, address="10.0.0.1")

    answers, slow, after = asyncio.run(run())
    assert answers == [(503, 0), (401, 1), (401, 1), (401, 1)]
    assert slow == [(408, 1)] * 3
    assert after == (401, 1)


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
