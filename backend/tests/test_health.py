"""
The open health check asks the model server at most once every few seconds, and names the model only after a login.
"""

import sys

import httpx
import pytest

import config


@pytest.fixture
def model_server(monkeypatch):
    """Every request the server makes to the model server, and whether that server is up."""
    state = {"up": True, "asked": 0}

    def reply(request):
        state["asked"] += 1
        return httpx.Response(200 if state["up"] else 503, json={"models": []})

    monkeypatch.setattr(sys.modules["app"].slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(reply)))
    return state


def connected(client, headers=None):
    return client.get("/api/health", headers=headers or {}).json()["ollama_connected"]


def test_the_model_server_is_asked_at_most_once_every_ten_seconds(client, model_server):
    health = sys.modules["app"]._health
    assert [connected(client) for _ in range(20)] == [True] * 20
    assert model_server["asked"] == 1
    model_server["up"] = False
    health["checked"] -= 9.9
    assert connected(client) is True  # the last answer, less than ten seconds old
    assert model_server["asked"] == 1
    health["checked"] -= 0.1
    assert connected(client) is False
    assert model_server["asked"] == 2


def test_an_unreachable_model_server_is_reported_and_remembered(client, monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(sys.modules["app"].slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    assert [connected(client) for _ in range(3)] == [False] * 3


def test_the_model_is_named_only_to_a_logged_in_caller(client, regular_user, model_server):
    _, headers = regular_user
    assert client.get("/api/health").json() == {"status": "healthy", "ollama_connected": True}
    assert client.get("/api/health", headers={"Authorization": "Bearer not-a-token"}).json() == {
        "status": "healthy", "ollama_connected": True,
    }
    assert client.get("/api/health", headers=headers).json() == {
        "status": "healthy", "ollama_connected": True, "model": config.MODEL_NAME,
    }
