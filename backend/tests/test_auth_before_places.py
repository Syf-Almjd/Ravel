"""
A request is checked for a valid token, and a login counted against its address, before it takes one of the places
that bound the requests using the database or the model: a request that would be refused anyway takes none, and is
answered 401 or 429 even when every place is taken.
"""

import pytest

import database
import middleware
from database import get_db

BAD_TOKEN = {"Authorization": "Bearer not-a-token"}


@pytest.fixture
def places_taken(client, monkeypatch):
    """Requests get their database session from the real get_db, and every place it gives is taken."""
    client.app.dependency_overrides.pop(get_db)
    monkeypatch.setattr(database, "MAX_DB_REQUESTS", 0)


def test_without_a_valid_token_a_request_is_answered_401_when_every_database_place_is_taken(
    client, regular_user, places_taken
):
    _, headers = regular_user
    assert client.get("/api/conversations", headers=BAD_TOKEN).status_code == 401
    assert client.get("/api/conversations").status_code == 401
    assert client.get("/api/conversations", headers=headers).status_code == 503  # Every place is taken


def test_a_login_past_its_addresss_attempts_is_answered_429_when_every_database_place_is_taken(client, monkeypatch):
    body = {"email": "nobody@example.com", "password": "wrong-password"}
    for _ in range(middleware.RATE_LIMIT_MAX):
        assert client.post("/api/auth/login", json=body).status_code == 401
    client.app.dependency_overrides.pop(get_db)
    monkeypatch.setattr(database, "MAX_DB_REQUESTS", 0)
    assert client.post("/api/auth/login", json=body).status_code == 429
    register = {"email": "new@example.com", "password": "a-long-passphrase", "display_name": "New"}
    assert client.post("/api/auth/register", json=register).status_code == 429


def test_without_a_valid_token_a_prompt_is_answered_401_when_every_model_place_is_taken(client, monkeypatch):
    monkeypatch.setattr(middleware, "_model_requests", {"someone": middleware.MAX_MODEL_REQUESTS})
    chat = {"prompt": "Hello", "conversation_id": "conv_x"}
    assert client.post("/api/chat", json=chat, headers=BAD_TOKEN).status_code == 401
    assert client.post("/api/query", json={"query": "Hello"}).status_code == 401
    assert client.post("/api/query/raw", json={"query": "Hello"}, headers=BAD_TOKEN).status_code == 401
    assert client.post("/api/benchmark", json={"suite": "latency"}).status_code == 401


def test_a_request_refused_after_its_session_is_checked_gives_its_place_back(client, regular_user):
    _, headers = regular_user
    client.app.dependency_overrides.pop(get_db)
    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    for _ in range(database.MAX_DB_REQUESTS_PER_CALLER + 2):
        assert client.get("/api/conversations", headers=headers).status_code == 401
    assert database._db_requests == {}
