"""
A request may name only a model the admin allows: the default model, or one on the admin's list.
"""

import json
import sys

import httpx
import pytest

import admin
import config
import database

QUESTION = "What is binary search?"


@pytest.fixture
def models(monkeypatch):
    """The model named in every request that reaches the model server, answered by a stand-in."""
    named = []

    def reply(request):
        named.append(json.loads(request.content)["model"])
        return httpx.Response(200, json={"response": "A reply."})

    app_module = sys.modules["app"]
    monkeypatch.setattr(app_module.slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(reply)))
    monkeypatch.setattr(app_module, "telemetry_data", [])
    monkeypatch.setattr(app_module, "request_history", [])
    monkeypatch.setattr(config, "MEMORY_EXTRACTION_ENABLED", False)
    return named


def ask(client, headers, path, model):
    body = {"query": QUESTION, "model_name": model}
    if path == "/api/chat":
        body = {"prompt": QUESTION, "conversation_id": "conv_models", "model_name": model}
    return client.post(path, json=body, headers=headers)


def test_by_default_only_the_configured_model_is_allowed(client, regular_user):
    _, headers = regular_user
    assert client.get("/api/models", headers=headers).json() == {"default": config.MODEL_NAME, "allowed": [config.MODEL_NAME]}


def test_the_models_are_listed_only_after_a_login(client):
    assert client.get("/api/models").status_code == 401
    assert client.get("/api/models", headers={"Authorization": "Bearer not-a-token"}).status_code == 401


@pytest.mark.parametrize("path", ["/api/query", "/api/chat"])
def test_a_model_that_is_not_allowed_is_refused_before_anything_is_sent_or_saved(client, regular_user, db_session, models, path):
    _, headers = regular_user
    resp = ask(client, headers, path, "llama3.2:1b")
    assert resp.status_code == 400
    assert resp.json()["detail"] == f"model_name must be one of: {config.MODEL_NAME}"
    assert models == []
    assert db_session.query(database.Conversation).count() == 0
    assert db_session.query(database.Message).count() == 0


@pytest.mark.parametrize("path", ["/api/query", "/api/chat"])
def test_the_default_model_and_no_model_both_go_to_the_default(client, regular_user, models, path):
    _, headers = regular_user
    assert ask(client, headers, path, config.MODEL_NAME).status_code == 200
    assert ask(client, headers, path, None).status_code == 200
    assert ask(client, headers, path, "").status_code == 200
    assert models == [config.MODEL_NAME] * 3


def test_a_model_the_admin_allows_can_be_named(client, admin_user, regular_user, models):
    _, admin_headers = admin_user
    _, headers = regular_user
    resp = client.put("/api/admin/settings", json={"allowed_models": ["llama3.2:1b", "qwen2.5:1.5b"]}, headers=admin_headers)
    assert resp.status_code == 200
    assert client.get("/api/models", headers=headers).json()["allowed"] == [config.MODEL_NAME, "llama3.2:1b", "qwen2.5:1.5b"]
    assert ask(client, headers, "/api/chat", "qwen2.5:1.5b").status_code == 200
    assert ask(client, headers, "/api/query", "gemma3:3b").status_code == 400
    assert models == ["qwen2.5:1.5b"]


def test_an_admin_names_only_allowed_models_too(client, admin_user, models):
    _, headers = admin_user
    for path in ("/api/query", "/api/query/raw"):
        assert ask(client, headers, path, "llama3.2:1b").status_code == 400
    assert models == []


@pytest.mark.parametrize(
    "value",
    ["llama3.2:1b", ["bad model"], ["ok", 3], ["-flag"], [f"m{n}" for n in range(21)], None],
)
def test_the_allowed_models_are_a_short_list_of_model_names(client, admin_user, db_session, value):
    _, headers = admin_user
    resp = client.put("/api/admin/settings", json={"allowed_models": value}, headers=headers)
    assert resp.status_code == 400
    assert db_session.query(database.SystemSetting).count() == 0


def test_a_stored_entry_that_is_not_a_model_name_is_not_allowed(db_session):
    db_session.add(database.SystemSetting(key="allowed_models", value="llama3.2:1b,bad model!,,qwen2.5:1.5b"))
    db_session.commit()
    assert admin.allowed_models(db_session) == [config.MODEL_NAME, "llama3.2:1b", "qwen2.5:1.5b"]


def test_the_default_model_is_listed_once_and_first(db_session):
    db_session.add_all([database.SystemSetting(key="allowed_models", value="a:1,b:2,a:1"),
                        database.SystemSetting(key="default_model", value="b:2")])
    db_session.commit()
    assert admin.allowed_models(db_session) == ["b:2", "a:1"]


@pytest.mark.parametrize("path", ["/api/query", "/api/chat"])
@pytest.mark.parametrize("spelling", ["GEMMA3:1B", "Gemma3:1b", " gemma3:1b", "gemma3:1b ", "gemma3:1b\n", "gemma3 :1b"])
def test_the_model_check_takes_only_the_exact_name(client, regular_user, models, path, spelling):
    assert config.MODEL_NAME == "gemma3:1b"
    _, headers = regular_user
    assert ask(client, headers, path, spelling).status_code == 400
    assert models == []
