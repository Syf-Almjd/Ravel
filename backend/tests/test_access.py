"""
Who may call what: every route under /api needs a login unless it is listed as open here.
"""

import sys

import httpx
import pytest

OPEN = {
    ("GET", "/api/health"),
    ("POST", "/api/auth/register"),
    ("POST", "/api/auth/login"),
}

ADMIN_ONLY = [
    ("GET", "/api/policy", None),
    ("POST", "/api/policy", {"yaml": "guard_slm:\n  threat_threshold: 0.5\n"}),
    ("POST", "/api/query/raw", {"query": "What is binary search?"}),
    ("POST", "/api/benchmark", {"suite": "none"}),
    ("POST", "/api/reset", None),
    ("POST", "/api/reset-metrics", None),
    ("GET", "/api/metrics/prometheus", None),
    ("GET", "/api/metrics", None),
]

LOGIN_ONLY = [
    ("POST", "/api/query", {"query": "What is binary search?"}),
    ("GET", "/api/telemetry", None),
    ("GET", "/api/requests/history", None),
]


@pytest.fixture(autouse=True)
def model(monkeypatch):
    """A stand-in for the model server, so that no test leaves the process."""
    def reply(request):
        return httpx.Response(200, json={"response": "A reply."})

    app_module = sys.modules["app"]
    monkeypatch.setattr(app_module.slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(reply)))
    monkeypatch.setattr(app_module, "telemetry_data", [])
    monkeypatch.setattr(app_module, "request_history", [])
    monkeypatch.setattr(app_module.policy_engine, "save_policy_yaml", lambda text: None)


def test_every_api_route_needs_a_login_unless_it_is_listed_as_open(client):
    """Read from the application's own route table, so a new route is covered when it is added."""
    checked = 0
    for path, methods in client.app.openapi()["paths"].items():
        if not path.startswith("/api/"):
            continue
        for method in methods:
            if (method.upper(), path) in OPEN:
                continue
            resp = client.request(method, path.replace("{", "").replace("}", ""), json={})
            assert resp.status_code == 401, f"{method} {path} answered {resp.status_code} without a login"
            checked += 1
    assert checked >= 40


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ONLY)
def test_an_admin_route_refuses_a_user_who_is_not_an_admin(client, regular_user, method, path, body):
    _, headers = regular_user
    assert client.request(method, path, json=body, headers=headers).status_code == 403


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ONLY)
def test_an_admin_route_answers_an_admin(client, admin_user, method, path, body):
    _, headers = admin_user
    assert client.request(method, path, json=body, headers=headers).status_code == 200


@pytest.mark.parametrize(("method", "path", "body"), LOGIN_ONLY)
def test_a_user_route_answers_a_user(client, regular_user, method, path, body):
    _, headers = regular_user
    assert client.request(method, path, json=body, headers=headers).status_code == 200


def test_the_policy_is_not_changed_by_a_user_who_is_not_an_admin(client, regular_user, monkeypatch):
    saved = []
    monkeypatch.setattr(sys.modules["app"].policy_engine, "save_policy_yaml", saved.append)
    _, headers = regular_user
    client.post("/api/policy", json={"yaml": "guard_slm:\n  threat_threshold: 0.0\n"}, headers=headers)
    client.post("/api/policy", json={"yaml": "guard_slm:\n  threat_threshold: 0.0\n"})
    assert saved == []


def test_a_user_sees_only_their_own_history_and_an_admin_sees_all(client, regular_user, admin_user):
    _, user_headers = regular_user
    _, admin_headers = admin_user
    client.post("/api/query", json={"query": "What is binary search?"}, headers=user_headers)
    client.post("/api/query", json={"query": "What is a hash table?"}, headers=admin_headers)

    mine = client.get("/api/requests/history", headers=user_headers).json()
    assert [entry["prompt"] for entry in mine] == ["What is binary search?"]
    assert len(client.get("/api/telemetry", headers=user_headers).json()) == 1

    everything = client.get("/api/requests/history", headers=admin_headers).json()
    assert [entry["prompt"] for entry in everything] == ["What is binary search?", "What is a hash table?"]
    assert len(client.get("/api/telemetry", headers=admin_headers).json()) == 2


def test_the_dashboard_statistics_with_the_latest_prompts_are_for_admins(client, regular_user, admin_user):
    _, user_headers = regular_user
    _, admin_headers = admin_user
    client.post("/api/query", json={"query": "What is a hash table?"}, headers=admin_headers)
    resp = client.get("/api/metrics", headers=user_headers)
    assert resp.status_code == 403
    assert "hash table" not in resp.text
    assert "hash table" in client.get("/api/metrics", headers=admin_headers).text


def test_resetting_the_history_is_for_admins(client, regular_user, admin_user):
    _, user_headers = regular_user
    _, admin_headers = admin_user
    client.post("/api/query", json={"query": "What is binary search?"}, headers=user_headers)
    for path in ("/api/reset", "/api/reset-metrics"):
        client.post(path, headers=user_headers)
        client.post(path)
    assert len(client.get("/api/requests/history", headers=admin_headers).json()) == 1
    assert client.post("/api/reset-metrics", headers=admin_headers).status_code == 200
    assert client.get("/api/requests/history", headers=admin_headers).json() == []


@pytest.mark.parametrize(("method", "path", "body"), [*LOGIN_ONLY, ("GET", "/api/auth/me", None)])
def test_a_suspended_account_is_refused(client, db_session, regular_user, method, path, body):
    user, headers = regular_user
    user.is_active = False
    db_session.commit()
    assert client.request(method, path, json=body, headers=headers).status_code == 401
