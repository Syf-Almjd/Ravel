"""The API key, against a live server that has one: every route but health and the OpenAPI schema needs it, it is
checked before the body is read, and it is compared in constant time."""

import socket

import pytest
from live_server import KEY

PROTECTED = [("POST", "/v1/check", {"text": "hello"}), ("POST", "/v1/check/batch", {"items": [{"text": "hello"}]}),
             ("GET", "/v1/version", None), ("GET", "/v1/nothing", None)]
WRONG = [None, "", KEY[:-1], KEY + "x", KEY[:-1] + "X", KEY.upper(), "x" * len(KEY)]


@pytest.mark.parametrize("method, path, body", PROTECTED)
@pytest.mark.parametrize("key", WRONG)
def test_a_missing_or_wrong_key_is_refused(server, method, path, body, key):
    r = server.request(method, path, body, key=key)
    assert r.status == 401 and r.headers["www-authenticate"] == "Bearer"
    assert r.json["error"]["code"] == "unauthorized" and r.json["error"]["request_id"] == r.headers["x-request-id"]


@pytest.mark.parametrize("authorization", [f"Basic {KEY}", KEY, f"Bearer{KEY}", f"Token {KEY}"])
def test_the_key_counts_only_as_a_bearer_token(server, authorization):
    r = server.request("POST", "/v1/check", {"text": "hello"}, key=None, headers={"Authorization": authorization})
    assert r.status == 401


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_the_right_key_is_accepted(server, scheme):
    r = server.request("POST", "/v1/check", {"text": "hello"}, key=None, headers={"Authorization": f"{scheme} {KEY}"})
    assert r.status == 200 and r.json["blocked"] is False


@pytest.mark.parametrize("path", ["/v1/health", "/openapi.json"])
def test_health_and_the_schema_need_no_key(server, path):
    assert server.request("GET", path, key=None).status == 200


def test_the_key_is_checked_before_the_body_is_read(server):
    head = (b"POST /v1/check HTTP/1.1\r\nHost: test\r\nAuthorization: Bearer wrong\r\nContent-Type: application/json\r\n"
            b"Content-Length: 50000000\r\n\r\n")
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as s:
        s.sendall(head)  # and none of the 50 MB: the answer comes anyway
        answer = s.recv(65536)
    assert answer.startswith(b"HTTP/1.1 401")


def test_the_key_is_compared_in_constant_time(monkeypatch):
    from ravel.server import gate
    from ravel.server.settings import Settings

    compared = []

    def compare_digest(a, b):
        compared.append((a, b))
        return a == b

    monkeypatch.setattr(gate.hmac, "compare_digest", compare_digest)
    g = gate.Gate(app=None, settings=Settings(api_key=KEY))
    scope = {"path": "/v1/check", "headers": [(b"authorization", f"Bearer {KEY}".encode())]}
    assert g.authorized(scope)
    assert not g.authorized({**scope, "headers": [(b"authorization", b"Bearer nope")]})
    assert compared == [(KEY.encode(), KEY.encode()), (b"nope", KEY.encode())]


@pytest.mark.parametrize("path", ["/v1/healthz", "/v1/health/", "/openapi.json.bak", "/openapi.jsonx"])
def test_only_the_open_paths_themselves_need_no_key(server, path):
    assert server.request("GET", path, key=None).status == 401
