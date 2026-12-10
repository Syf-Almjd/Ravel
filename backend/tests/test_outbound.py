"""
The server calls the model server it was configured with, and no address a caller sends.
"""

import sys

import httpx
import pytest

import config

ELSEWHERE = "http://198.51.100.7:8080"


@pytest.fixture
def called(monkeypatch):
    """Every URL the server requests, answered by a stand-in model server."""
    urls = []

    def reply(request):
        urls.append(str(request.url))
        return httpx.Response(200, json={"response": "A reply.", "models": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(sys.modules["app"].slm, "client", client)
    return urls


def only_the_configured_server(urls):
    return bool(urls) and all(url.startswith(config.OLLAMA_BASE_URL + "/") for url in urls)


def test_a_query_goes_to_the_configured_model_server_whatever_the_request_names(client, admin_user, called):
    _, headers = admin_user
    for path in ("/api/query", "/api/query/raw"):
        resp = client.post(path, json={"query": "What is binary search?", "ollama_endpoint": ELSEWHERE}, headers=headers)
        assert resp.status_code == 200
    assert len(called) == 2
    assert only_the_configured_server(called)


def test_a_chat_goes_to_the_configured_model_server_whatever_the_request_names(client, regular_user, called, monkeypatch):
    monkeypatch.setattr(config, "MEMORY_EXTRACTION_ENABLED", False)
    _, headers = regular_user
    body = {"prompt": "What is binary search?", "conversation_id": "conv_outbound", "ollama_endpoint": ELSEWHERE}
    assert client.post("/api/chat", json=body, headers=headers).status_code == 200
    assert only_the_configured_server(called)


def test_the_health_check_asks_the_configured_model_server_whatever_the_request_names(client, called):
    resp = client.get("/api/health", params={"ollama_endpoint": ELSEWHERE})
    assert resp.json()["ollama_connected"] is True
    assert called == [config.OLLAMA_BASE_URL + "/api/tags"]


def test_the_model_server_is_set_by_the_environment(monkeypatch):
    import importlib

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama:11434")
    try:
        assert importlib.reload(config).OLLAMA_BASE_URL == "http://ollama:11434"
    finally:
        monkeypatch.delenv("OLLAMA_BASE_URL")
        importlib.reload(config)
    assert config.OLLAMA_BASE_URL == "http://localhost:11434"


def test_no_stored_setting_names_a_model_server(client, admin_user, db_session):
    import database

    _, headers = admin_user
    assert client.put("/api/admin/settings", json={"default_ollama_endpoint": ELSEWHERE}, headers=headers).status_code == 200
    assert not any("ollama" in key for key in client.get("/api/admin/settings", headers=headers).json())
    assert db_session.query(database.SystemSetting).filter(database.SystemSetting.key.contains("ollama")).count() == 0
