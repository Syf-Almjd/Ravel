"""
An error while asking the model is logged on the server; the caller gets a plain message with a request id.
"""

import re
import sys

import httpx
import pytest

import config

SECRET = "connection pool at /srv/ravel/internal.sock exhausted"


@pytest.fixture
def failing_model(monkeypatch):
    def fail(request):
        raise RuntimeError(SECRET)

    app_module = sys.modules["app"]
    monkeypatch.setattr(app_module.slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(fail)))
    monkeypatch.setattr(app_module, "telemetry_data", [])
    monkeypatch.setattr(app_module, "request_history", [])
    monkeypatch.setattr(config, "MEMORY_EXTRACTION_ENABLED", False)


@pytest.mark.parametrize(
    ("path", "body"),
    [("/api/query", {"query": "What is binary search?"}),
     ("/api/chat", {"prompt": "What is binary search?", "conversation_id": "conv_err"})],
)
def test_the_error_text_is_logged_and_not_returned(client, regular_user, failing_model, caplog, path, body):
    _, headers = regular_user
    resp = client.post(path, json=body, headers=headers)
    assert resp.status_code == 200
    assert SECRET not in resp.text
    answer = resp.json()["response"]
    request_id = re.fullmatch(r"The model could not answer this request \(request id ([0-9a-f]{12})\)\. Try again later\.", answer)
    assert request_id, answer
    logged = [r for r in caplog.records if r.name == "ravel" and request_id.group(1) in r.getMessage()]
    assert len(logged) == 1
    assert SECRET in logged[0].exc_text


def test_each_failure_gets_its_own_request_id(client, regular_user, failing_model):
    _, headers = regular_user
    answers = {client.post("/api/query", json={"query": "What is a heap?"}, headers=headers).json()["response"] for _ in range(3)}
    assert len(answers) == 3
