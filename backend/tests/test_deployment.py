"""
How the server is run and packaged: what it listens on, and what goes into the image.
"""

import importlib
import os
import sys

import pytest
import yaml

import config

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def test_run_directly_the_server_listens_on_this_machine_only_and_does_not_reload(monkeypatch):
    import uvicorn

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    sys.modules["app"].run()
    assert calls == [(
        ("app:app",), {"host": "127.0.0.1", "port": 8000, "http": "server_protocol:Protocol", "timeout_keep_alive": 5}
    )]


def test_the_image_runs_the_server_with_the_header_timeout_and_no_limit_on_connections():
    """uvicorn's limit on connections counts idle ones, so it could keep every request out; the image has none."""
    with open(os.path.join(ROOT, "Dockerfile")) as f:
        command = [line for line in f if line.startswith("CMD [")][-1]
    assert '"--http", "server_protocol:Protocol", "--timeout-keep-alive", "5"' in command
    assert "--limit-concurrency" not in command


def test_the_address_and_port_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.setenv("PORT", "9000")
    try:
        reloaded = importlib.reload(config)
        assert (reloaded.HOST, reloaded.PORT) == ("0.0.0.0", 9000)
    finally:
        monkeypatch.delenv("HOST")
        monkeypatch.delenv("PORT")
        importlib.reload(config)
    assert (config.HOST, config.PORT) == ("127.0.0.1", 8000)


def ignored():
    with open(os.path.join(ROOT, ".dockerignore")) as f:
        return {line.strip() for line in f if line.strip() and not line.startswith("#")}


@pytest.mark.parametrize(
    "pattern",
    [
        "backend/data/.secret_key",
        "backend/data/*.db",
        "backend/data/*.db-*",
        "backend/data/*.sqlite3",
        "backend/data/chroma_db",
        "**/.env*",
        ".git",
    ],
)
def test_local_secrets_and_data_stay_out_of_the_image(pattern):
    assert pattern in ignored()


def test_the_files_the_image_needs_are_not_ignored():
    patterns = ignored()
    assert not any(p in patterns for p in ("backend", "backend/data", "backend/data/*", "frontend", "packages"))


def compose():
    with open(os.path.join(ROOT, "docker-compose.yml")) as f:
        return yaml.safe_load(f)["services"]


def test_the_model_server_is_a_pinned_release_reachable_only_by_the_app():
    ollama = compose()["ollama"]
    name, _, tag = ollama["image"].partition(":")
    assert name == "ollama/ollama"
    assert tag and tag != "latest" and all(part.isdigit() for part in tag.split("."))
    assert "ports" not in ollama


def test_ci_lints_every_python_file_in_the_repository():
    with open(os.path.join(ROOT, ".github", "workflows", "ci.yml")) as f:
        steps = yaml.safe_load(f)["jobs"]["backend-test"]["steps"]
    lint = [step for step in steps if "ruff" in step.get("run", "") and "pip install" not in step["run"]]
    assert len(lint) == 1 and "working-directory" not in lint[0]
    assert lint[0]["run"].split() == ["ruff", "check", "."]


def test_the_app_is_published_on_this_machine_only():
    assert compose()["ravel"]["ports"] == ["127.0.0.1:8000:8000"]


def test_the_proxy_trusted_for_the_client_address_is_set_by_the_deployment():
    """Login limits count each client's address; behind a reverse proxy the app has to know which proxy to trust."""
    assert "FORWARDED_ALLOW_IPS=${FORWARDED_ALLOW_IPS:-127.0.0.1}" in compose()["ravel"]["environment"]


@pytest.mark.parametrize("name", ["RAVEL_JWT_SECRET", "RAVEL_CORS_ORIGINS", "RAVEL_MAX_BODY_BYTES", "RAVEL_API_DOCS"])
def test_an_optional_setting_reaches_the_app_only_when_it_is_set(name):
    """Named without a value, compose passes the variable when it is set and leaves it out when it is not,
    so an unset value never reaches the server as an empty string."""
    assert name in compose()["ravel"]["environment"]


def test_the_server_needs_a_uvicorn_that_loads_its_protocol_and_has_the_internals_it_uses():
    with open(os.path.join(ROOT, "backend", "requirements.txt")) as f:
        uvicorn = [line.strip() for line in f if line.startswith("uvicorn")]
    assert uvicorn == ["uvicorn>=0.36.0,<1"]


def test_ci_tests_the_backend_on_the_oldest_dependencies_it_allows():
    with open(os.path.join(ROOT, ".github", "workflows", "ci.yml")) as f:
        steps = yaml.safe_load(f)["jobs"]["backend-oldest"]["steps"]
    runs = [step.get("run", "") for step in steps]
    assert any("--resolution lowest-direct -r backend/requirements.txt ./packages/ravel-check" in run for run in runs)
    assert any("pytest backend/tests/" in run for run in runs)


def test_the_app_may_open_enough_files_for_many_connections():
    with open(os.path.join(ROOT, "docker-compose.yml")) as f:
        limits = yaml.safe_load(f)["services"]["ravel"]["ulimits"]["nofile"]
    assert limits == {"soft": 65536, "hard": 65536}
