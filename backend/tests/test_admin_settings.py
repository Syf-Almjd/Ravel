"""
The admin settings are enforced where they apply, and a setting the server doesn't know is refused, never dropped.
"""

import asyncio
import json
import os
import re
import sys

import httpx
import pytest

import admin
import auth
import config
import database
import memory

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ORDINARY = "Prefers short answers with code examples."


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


def put(client, headers, **values):
    return client.put("/api/admin/settings", json=values, headers=headers)


def register(client, email):
    body = {"email": email, "password": "a-long-passphrase", "display_name": "New User"}
    return client.post("/api/auth/register", json=body)


def test_the_settings_are_answered_as_they_are_enforced(client, admin_user):
    _, headers = admin_user
    assert client.get("/api/admin/settings", headers=headers).json() == {
        "default_model": config.MODEL_NAME,
        "allowed_models": [],
        "registration_enabled": False,
        "max_conversations_per_user": 100,
        "max_memories_per_user": 500,
        "memory_extraction_enabled": True,
    }
    assert put(client, headers, max_memories_per_user=7, registration_enabled=True).status_code == 200
    settings = client.get("/api/admin/settings", headers=headers).json()
    assert (settings["max_memories_per_user"], settings["registration_enabled"]) == (7, True)


def test_closed_registration_refuses_every_new_account(client, admin_user, regular_user):
    _, headers = admin_user
    assert put(client, headers, registration_enabled=False).status_code == 200
    for email in ("new@example.com", "user@example.com"):
        resp = register(client, email)
        assert (resp.status_code, resp.json()["detail"]) == (403, "Registration is closed on this server")
    assert put(client, headers, registration_enabled=True).status_code == 200
    assert register(client, "new@example.com").status_code == 200


def test_registration_is_closed_once_there_is_an_admin_until_the_admin_opens_it(client, db_session):
    assert register(client, "first@example.com").status_code == 200  # No admin: open
    auth.ensure_admin(db_session, "admin@example.com", "a-long-passphrase")
    resp = register(client, "second@example.com")
    assert (resp.status_code, resp.json()["detail"]) == (403, "Registration is closed on this server")
    login = client.post("/api/auth/login", json={"email": "admin@example.com", "password": "a-long-passphrase"})
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    assert client.get("/api/admin/settings", headers=headers).json()["registration_enabled"] is False
    assert put(client, headers, registration_enabled=True).status_code == 200
    assert register(client, "second@example.com").status_code == 200


def test_an_account_has_no_more_conversations_than_the_admin_allows(client, admin_user, regular_user, db_session, models):
    _, admin_headers = admin_user
    user, headers = regular_user
    assert put(client, admin_headers, max_conversations_per_user=2).status_code == 200
    made = [client.post("/api/conversations", json={}, headers=headers) for _ in range(2)]
    assert [resp.status_code for resp in made] == [200, 200]
    resp = client.post("/api/conversations", json={}, headers=headers)
    assert resp.status_code == 403
    assert resp.json()["detail"] == "An account can have at most 2 conversations. Delete one to start another."
    chat = {"prompt": "What is binary search?", "conversation_id": "conv_new"}
    assert client.post("/api/chat", json=chat, headers=headers).status_code == 403
    assert db_session.query(database.Conversation).filter_by(user_id=user.id).count() == 2
    chat["conversation_id"] = made[0].json()["id"]
    assert client.post("/api/chat", json=chat, headers=headers).status_code == 200


def test_an_account_keeps_no_more_memories_than_the_admin_allows(client, admin_user, regular_user, db_session):
    _, admin_headers = admin_user
    user, headers = regular_user
    assert put(client, admin_headers, max_memories_per_user=2).status_code == 200
    add = {"memory_type": "fact", "content": ORDINARY}
    first = client.post("/api/memories", json=add, headers=headers)
    assert first.status_code == 200
    md = "### Facts\n- Works on sepsis trials\n- Uses Python\n- Lives in Oslo\n"
    resp = client.post("/api/memories/import", files={"file": ("m.md", md, "text/markdown")}, headers=headers)
    assert resp.json()["message"] == "Successfully imported 1 memories"
    resp = client.post("/api/memories", json=add, headers=headers)
    assert resp.status_code == 403
    assert resp.json()["detail"] == "An account can keep at most 2 memories. Delete one to add another."
    assert memory.active_memory_count(db_session, user.id) == 2
    client.delete(f"/api/memories/{first.json()['id']}", headers=headers)
    assert client.post("/api/memories", json=add, headers=headers).status_code == 200


def test_an_account_over_a_lowered_memory_limit_adds_none(client, admin_user, regular_user, db_session):
    _, admin_headers = admin_user
    user, headers = regular_user
    add = {"memory_type": "fact", "content": ORDINARY}
    assert [client.post("/api/memories", json=add, headers=headers).status_code for _ in range(3)] == [200] * 3
    assert put(client, admin_headers, max_memories_per_user=1).status_code == 200
    assert client.post("/api/memories", json=add, headers=headers).status_code == 403
    md = "### Facts\n- Uses Python\n"
    resp = client.post("/api/memories/import", files={"file": ("m.md", md, "text/markdown")}, headers=headers)
    assert resp.json()["message"] == "Successfully imported 0 memories"
    assert memory.active_memory_count(db_session, user.id) == 3


def test_memories_are_taken_from_chats_only_when_the_admin_allows(client, admin_user, regular_user, models, monkeypatch):
    app_module = sys.modules["app"]
    runs = []
    monkeypatch.setattr(app_module, "run_memory_extraction_task", lambda *args: runs.append(args))
    monkeypatch.setattr(config, "MEMORY_EXTRACTION_ENABLED", True)
    _, admin_headers = admin_user
    _, headers = regular_user
    chat = {"prompt": "What is binary search?", "conversation_id": "conv_extract"}
    assert put(client, admin_headers, memory_extraction_enabled=False).status_code == 200
    assert client.post("/api/chat", json=chat, headers=headers).status_code == 200
    assert runs == []
    assert put(client, admin_headers, memory_extraction_enabled=True).status_code == 200
    assert client.post("/api/chat", json=chat, headers=headers).status_code == 200
    assert len(runs) == 1


def test_memories_taken_from_a_chat_use_the_default_model_and_stop_at_the_limit(db_session, regular_user, monkeypatch):
    app_module = sys.modules["app"]
    user, _ = regular_user
    db_session.add_all([
        database.SystemSetting(key="max_memories_per_user", value="2"),
        database.SystemSetting(key="default_model", value="llama3.2:1b"),
    ])
    db_session.commit()
    asked = []

    async def extract(**kwargs):
        asked.append(kwargs["model"])
        return [{"type": "fact", "content": f"Works on project number {n}"} for n in range(5)]

    class Kept:
        def __getattr__(self, name):
            return (lambda: None) if name == "close" else getattr(db_session, name)

    monkeypatch.setattr(app_module.memory_sys, "extract_memories", extract)
    monkeypatch.setattr(database, "SessionLocal", Kept)
    asyncio.run(app_module.run_memory_extraction_task(user.id, None, "conv_x", "prompt", "reply"))
    assert asked == ["llama3.2:1b"]
    assert memory.active_memory_count(db_session, user.id) == 2


def test_a_request_that_names_no_model_goes_to_the_default_model(client, admin_user, regular_user, models):
    _, admin_headers = admin_user
    _, headers = regular_user
    assert put(client, admin_headers, default_model="qwen2.5:1.5b").status_code == 200
    client.post("/api/query", json={"query": "What is binary search?"}, headers=headers)
    client.post("/api/chat", json={"prompt": "What is binary search?", "conversation_id": "conv_m"}, headers=headers)
    client.post("/api/query/raw", json={"query": "What is binary search?"}, headers=admin_headers)
    assert models == ["qwen2.5:1.5b"] * 3


def test_an_unknown_setting_is_refused_and_nothing_is_saved(client, admin_user, db_session):
    _, headers = admin_user
    resp = put(client, headers, max_memories_per_user=5, guard_confidence_threshold=0.4, model_name="x")
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Unknown settings: guard_confidence_threshold, model_name"
    assert db_session.query(database.SystemSetting).count() == 0


@pytest.mark.parametrize(
    ("key", "value"),
    [("registration_enabled", "false"), ("registration_enabled", 0), ("registration_enabled", None),
     ("max_memories_per_user", "500"), ("max_memories_per_user", 0), ("max_memories_per_user", 100_001),
     ("max_memories_per_user", True), ("max_memories_per_user", 2.5), ("max_conversations_per_user", -1),
     ("memory_extraction_enabled", "true"), ("default_model", ""), ("default_model", "bad model"),
     ("default_model", "-flag"), ("default_model", "x" * 129), ("default_model", 7)],
)
def test_a_value_that_is_not_valid_is_refused_and_nothing_is_saved(client, admin_user, db_session, key, value):
    _, headers = admin_user
    resp = put(client, headers, **{"max_conversations_per_user": 5, key: value})  # with a valid one beside it
    assert resp.status_code == 400
    assert resp.json()["detail"].startswith(key)
    assert db_session.query(database.SystemSetting).count() == 0


@pytest.mark.parametrize(
    ("key", "stored", "read"),
    [("registration_enabled", "false", False), ("registration_enabled", "yes", False),
     ("registration_enabled", "True", True), ("registration_enabled", "False", False),
     ("memory_extraction_enabled", "True", True), ("memory_extraction_enabled", "TRUE", False),
     ("memory_extraction_enabled", "", False),
     ("max_memories_per_user", "42", 42), ("max_memories_per_user", "abc", 0), ("max_memories_per_user", "", 0),
     ("max_memories_per_user", "9999999", 0), ("max_memories_per_user", "²", 0),
     ("max_conversations_per_user", "0", 0), ("default_model", "llama3.2:1b", "llama3.2:1b"),
     ("default_model", "bad model!", config.MODEL_NAME)],
)
def test_a_stored_value_reads_as_it_was_saved_and_one_that_is_not_valid_as_off_or_zero(db_session, key, stored, read):
    db_session.add(database.SystemSetting(key=key, value=stored))
    db_session.commit()
    assert admin.read_setting(db_session, key) == read


def test_the_admin_form_has_the_servers_settings_and_no_others():
    with open(os.path.join(ROOT, "frontend", "app", "pages", "admin.vue"), encoding="utf-8") as f:
        page = f.read()
    form = re.search(r"const adminSettingsForm = reactive\(\{(.*?)\}\)", page, re.S).group(1)
    assert set(re.findall(r"^\s*(\w+):", form, re.M)) == set(admin.DEFAULT_SETTINGS)
    assert set(re.findall(r'v-model(?:\.\w+)?="adminSettingsForm\.(\w+)"', page)) == set(admin.DEFAULT_SETTINGS)


@pytest.mark.parametrize("suite", ["hallucination", "all"])
def test_the_benchmark_runs_on_the_default_model_the_admin_set(client, admin_user, models, suite):
    _, headers = admin_user
    assert put(client, headers, default_model="llama3.2:1b").status_code == 200
    assert client.post("/api/benchmark", json={"suite": suite}, headers=headers).status_code == 200
    assert models and set(models) == {"llama3.2:1b"}


@pytest.mark.parametrize("suite", ["safety", "hallucination", "all"])
def test_every_benchmark_prompt_is_run_on_the_default_model_the_admin_set(client, admin_user, models, monkeypatch, suite):
    """Every jailbreak of the safety suite is blocked before a model is asked, so the pipeline's settings are read."""
    _, headers = admin_user
    assert put(client, headers, default_model="llama3.2:1b").status_code == 200
    pipeline, given = sys.modules["app"].pipeline, []
    real = pipeline.run

    async def run(prompt, config=None, **kwargs):
        given.append((config or {}).get("model_name"))
        return await real(prompt, config=config, **kwargs)

    monkeypatch.setattr(pipeline, "run", run)
    assert client.post("/api/benchmark", json={"suite": suite}, headers=headers).status_code == 200
    assert given and set(given) == {"llama3.2:1b"}
