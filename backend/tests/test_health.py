"""
The open health check asks the model server at most once every few seconds, names no model, and uses no database
connection, so it answers while every connection is in use.
"""

import sys
import time
import types

import httpx
import pytest

import database


@pytest.fixture
def model_server(monkeypatch):
    """Every request the server makes to the model server, and whether that server is up."""
    state = {"up": True, "asked": 0}

    def reply(request):
        state["asked"] += 1
        return httpx.Response(200 if state["up"] else 503, json={"models": []})

    monkeypatch.setattr(sys.modules["app"].slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(reply)))
    return state


@pytest.fixture
def clock(monkeypatch):
    """The server's monotonic clock, moved on by hand."""
    now = [1000.0]
    monkeypatch.setattr(sys.modules["app"], "time", types.SimpleNamespace(**{**vars(time), "monotonic": lambda: now[0]}))
    return now


def connected(client, headers=None):
    return client.get("/api/health", headers=headers or {}).json()["ollama_connected"]


def test_the_model_server_is_asked_at_most_once_every_ten_seconds(client, model_server, clock):
    assert [connected(client) for _ in range(20)] == [True] * 20
    assert model_server["asked"] == 1
    model_server["up"] = False
    clock[0] += 9.5
    assert connected(client) is True  # the last answer, less than ten seconds old
    assert model_server["asked"] == 1
    clock[0] += 0.5
    assert connected(client) is False
    assert model_server["asked"] == 2


def test_a_model_server_that_stops_answering_is_reported_once_the_last_answer_is_ten_seconds_old(
    client, model_server, clock, monkeypatch
):
    assert connected(client) is True
    clock[0] += 10

    def refuse(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(sys.modules["app"].slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    assert connected(client) is False


def test_an_unreachable_model_server_is_reported_and_remembered(client, monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(sys.modules["app"].slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    assert [connected(client) for _ in range(3)] == [False] * 3


def test_the_health_check_names_no_model_logged_in_or_not(client, regular_user, model_server):
    _, headers = regular_user
    for given in ({}, {"Authorization": "Bearer not-a-token"}, headers):
        assert client.get("/api/health", headers=given).json() == {"status": "healthy", "ollama_connected": True}


def test_the_health_check_answers_when_no_database_connection_can_be_had(client, regular_user, model_server):
    _, headers = regular_user

    def no_connection():
        raise TimeoutError("no database connection is free")
        yield

    app = sys.modules["app"].app
    app.dependency_overrides[database.get_db] = no_connection
    assert client.get("/api/health", headers=headers).json() == {"status": "healthy", "ollama_connected": True}
