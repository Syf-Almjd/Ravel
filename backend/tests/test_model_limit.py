"""
Each account can send a limited number of prompts to the model a minute; an admin is not limited.
"""

import sys

import httpx
import pytest

import config
import database
import middleware

LIMIT = 20


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    """Every request that reaches the model server, answered by a stand-in."""
    requests = []

    def reply(request):
        requests.append(request)
        return httpx.Response(200, json={"response": "A reply."})

    app_module = sys.modules["app"]
    monkeypatch.setattr(app_module.slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(reply)))
    monkeypatch.setattr(app_module, "telemetry_data", [])
    monkeypatch.setattr(app_module, "request_history", [])
    monkeypatch.setattr(config, "MEMORY_EXTRACTION_ENABLED", False)
    return requests


def query(client, headers):
    return client.post("/api/query", json={"query": "What is binary search?"}, headers=headers).status_code


def chat(client, headers):
    body = {"prompt": "What is binary search?", "conversation_id": "conv_limit"}
    return client.post("/api/chat", json=body, headers=headers).status_code


def test_the_limit_is_twenty_a_minute():
    assert (middleware.MODEL_REQUEST_LIMIT, middleware.RATE_LIMIT_WINDOW) == (LIMIT, 60)


def test_a_user_can_send_the_limit_and_no_more(client, regular_user, sent):
    _, headers = regular_user
    assert [query(client, headers) for _ in range(LIMIT)] == [200] * LIMIT
    reached = len(sent)
    assert query(client, headers) == 429
    assert chat(client, headers) == 429
    assert len(sent) == reached


def test_queries_and_chats_count_toward_one_limit(client, regular_user):
    _, headers = regular_user
    assert [query(client, headers) for _ in range(LIMIT // 2)] == [200] * (LIMIT // 2)
    assert [chat(client, headers) for _ in range(LIMIT - LIMIT // 2)] == [200] * (LIMIT - LIMIT // 2)
    assert chat(client, headers) == 429
    assert query(client, headers) == 429


def test_each_account_has_its_own_limit(client, regular_user, db_session):
    _, headers = regular_user
    for _ in range(LIMIT):
        query(client, headers)
    assert query(client, headers) == 429

    other = database.User(id="other-id", email="other@example.com", password_hash="x", display_name="Other")
    db_session.add(other)
    token, jti, exp = middleware.create_jwt(other.id, "user")
    db_session.add(database.Session(token_jti=jti, user_id=other.id, expires_at=exp))
    db_session.commit()
    assert query(client, {"Authorization": f"Bearer {token}"}) == 200


def test_an_admin_is_not_limited(client, admin_user):
    _, headers = admin_user
    assert [query(client, headers) for _ in range(LIMIT + 5)] == [200] * (LIMIT + 5)


def test_the_limit_lifts_when_the_minute_has_passed(client, regular_user, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(middleware.time, "time", lambda: now[0])
    _, headers = regular_user
    for _ in range(LIMIT):
        query(client, headers)
    assert query(client, headers) == 429
    now[0] += 60.1
    assert query(client, headers) == 200


def test_the_answer_over_the_limit_says_to_wait(client, regular_user):
    _, headers = regular_user
    for _ in range(LIMIT):
        query(client, headers)
    resp = client.post("/api/query", json={"query": "What is binary search?"}, headers=headers)
    assert resp.json()["detail"] == "Too many requests. Try again in 60 seconds."


def test_a_request_gives_its_place_with_the_model_back_when_it_ends(client, admin_user, regular_user):
    _, admin_headers = admin_user
    _, headers = regular_user
    answers = [query(client, admin_headers) for _ in range(middleware.MAX_MODEL_REQUESTS + 5)]
    answers += [chat(client, headers), query(client, headers)]
    raw = client.post("/api/query/raw", json={"query": "What is binary search?"}, headers=admin_headers).status_code
    assert answers + [raw] == [200] * (middleware.MAX_MODEL_REQUESTS + 8)
    assert middleware._model_requests == {}


def test_past_the_model_places_a_prompt_is_answered_503_with_retry_after(client, regular_user, monkeypatch, sent):
    _, headers = regular_user
    monkeypatch.setattr(middleware, "_model_requests", {"others": middleware.MAX_MODEL_REQUESTS})
    resp = client.post("/api/query", json={"query": "What is binary search?"}, headers=headers)
    assert (resp.status_code, resp.headers["Retry-After"]) == (503, "5")
    assert sent == []


def test_one_account_holds_at_most_three_places_with_the_model(client, regular_user, admin_user, monkeypatch, sent):
    user, headers = regular_user
    _, admin_headers = admin_user
    assert middleware.MAX_MODEL_REQUESTS_PER_ACCOUNT == 3
    monkeypatch.setattr(middleware, "_model_requests", {user.id: 3})
    for path in ("/api/query", "/api/chat"):
        body = {"query": "What is binary search?", "prompt": "What is binary search?", "conversation_id": "conv_cap"}
        resp = client.post(path, json=body, headers=headers)
        assert (resp.status_code, resp.headers["Retry-After"]) == (503, "5")
        assert resp.json()["detail"] == "You have 3 prompts waiting for the model. Try again once one is answered."
    assert sent == []
    assert query(client, admin_headers) == 200
    assert middleware._model_requests == {user.id: 3}


def test_a_chat_gives_its_place_with_the_model_back_before_its_memories_are_taken(
    client, regular_user, monkeypatch, sent
):
    user, headers = regular_user
    held = []

    async def extraction(*args):
        held.append(dict(middleware._model_requests))

    monkeypatch.setattr(config, "MEMORY_EXTRACTION_ENABLED", True)
    monkeypatch.setattr(sys.modules["app"], "run_memory_extraction_task", extraction)
    assert chat(client, headers) == 200
    assert held == [{}]
