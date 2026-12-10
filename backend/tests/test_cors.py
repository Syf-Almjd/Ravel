"""
Which web origins may call the API from a browser, and where the server reads the login token.
"""

import pytest

import config

DEV = "http://localhost:3000"
OTHER = "https://other.example"


def preflight(client, origin, method="POST"):
    return client.options(
        "/api/chat",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )


def test_a_listed_origin_may_call_the_api(client):
    resp = preflight(client, DEV)
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == DEV
    assert client.get("/api/health", headers={"Origin": DEV}).headers["access-control-allow-origin"] == DEV


def test_an_origin_that_is_not_listed_gets_no_permission(client):
    resp = preflight(client, OTHER)
    assert resp.status_code == 400
    assert "access-control-allow-origin" not in resp.headers
    assert "access-control-allow-origin" not in client.get("/api/health", headers={"Origin": OTHER}).headers


def test_no_origin_is_told_to_send_credentials(client):
    for origin in (DEV, OTHER):
        assert "access-control-allow-credentials" not in preflight(client, origin).headers
        assert "access-control-allow-credentials" not in client.get("/api/health", headers={"Origin": origin}).headers


def test_only_the_methods_and_headers_the_api_uses_are_allowed(client):
    assert preflight(client, DEV, "PATCH").status_code == 400
    allowed = preflight(client, DEV).headers
    assert sorted(allowed["access-control-allow-methods"].split(", ")) == ["DELETE", "GET", "POST", "PUT"]
    resp = client.options(
        "/api/chat",
        headers={"Origin": DEV, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-other"},
    )
    assert resp.status_code == 400


def test_the_origins_come_from_the_environment():
    assert config.origins("https://a.example, https://b.example/ ,") == ["https://a.example", "https://b.example"]
    assert config.origins("") == []
    assert config.CORS_ORIGINS == ["http://localhost:3000", "http://127.0.0.1:3000"]


@pytest.mark.parametrize(
    "value",
    ["*", "https://a.example,*", "https://*.example.com", "null", "a.example", "ftp://a.example", "https://a.example/path"],
)
def test_an_origin_list_that_is_not_a_list_of_origins_is_refused(value):
    with pytest.raises(ValueError, match="RAVEL_CORS_ORIGINS"):
        config.origins(value)


def test_the_login_token_is_read_from_the_authorization_header_only(client, regular_user):
    _, headers = regular_user
    token = headers["Authorization"].removeprefix("Bearer ")
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    client.cookies.set("ravel_token", token)
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", params={"token": token}).status_code == 401
