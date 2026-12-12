"""Starting the server: where it listens with and without an API key, settings it refuses, the classifier loaded and
verified before the first check, and the command's other subcommands."""

import json
import subprocess
import sys

import pytest
from live_server import KEY, HeldCheck, InProcess, Live, free_port, open_request, read_reply, request, run_cli

import ravel
from ravel import ModelIntegrityError
from ravel.server.app import create_app
from ravel.server.settings import Settings


def running_on(live: Live) -> str:
    return next(line["event"] for line in live.log_lines() if line["event"].startswith("Uvicorn running on"))


def test_without_a_key_it_listens_on_this_machine_only_and_says_so():
    live = Live()
    try:
        assert running_on(live).startswith(f"Uvicorn running on http://127.0.0.1:{live.port}")
        warning = next(line for line in live.log_lines() if line["event"] == "no_api_key")
        assert warning["level"] == "warning" and warning["host"] == "127.0.0.1" and "RAVEL_API_KEY" in warning["note"]
        assert live.request("POST", "/v1/check", {"text": "hello"}, key=None).status == 200
    finally:
        live.stop()


def test_with_a_key_it_listens_where_it_is_told():
    for env, host in (({}, "127.0.0.1"), ({"RAVEL_HOST": "0.0.0.0"}, "0.0.0.0")):
        live = Live(RAVEL_API_KEY=KEY, **env)
        try:
            assert running_on(live).startswith(f"Uvicorn running on http://{host}:{live.port}")
            assert not any(line["event"] == "no_api_key" for line in live.log_lines())
        finally:
            live.stop()


def test_it_refuses_another_address_without_a_key():
    result = run_cli("serve", "--host", "0.0.0.0", RAVEL_PORT=str(free_port()))
    assert result.returncode == 2 and "refusing to listen on 0.0.0.0 without an API key" in result.stderr


def test_another_address_without_a_key_needs_to_be_asked_for():
    live = Live("--host", "0.0.0.0", "--allow-no-key")
    try:
        warning = next(line for line in live.log_lines() if line["event"] == "no_api_key")
        assert warning["host"] == "0.0.0.0" and "RAVEL_ALLOW_NO_KEY" in warning["note"]
    finally:
        live.stop()


@pytest.mark.parametrize("env, message", [
    ({"RAVEL_API_KEY": "short"}, "RAVEL_API_KEY must be at least 32"),
    ({"RAVEL_API_KEY": "k" * 31 + " "}, "RAVEL_API_KEY must be at least 32"),
    ({"RAVEL_PORT": "eighty"}, "RAVEL_PORT must be a number"),
    ({"RAVEL_THREADS": "0"}, "RAVEL_THREADS must be from 1"),
    ({"RAVEL_MAX_TEXT_BYTES": "2000000"}, "can't be more than RAVEL_MAX_BODY_BYTES"),
    ({"RAVEL_ALLOW_NO_KEY": "maybe"}, "RAVEL_ALLOW_NO_KEY must be true or false"),
    ({"RAVEL_LOG_LEVEL": "loud"}, "RAVEL_LOG_LEVEL must be one of"),
])
def test_a_setting_that_is_not_valid_stops_it_with_a_message(env, message):
    result = run_cli("serve", **env)
    assert result.returncode == 2 and message in result.stderr


def test_a_flag_wins_over_the_variable():
    port = free_port()
    live = Live("--port", str(port), port=port, RAVEL_PORT="1")
    try:
        assert running_on(live).startswith(f"Uvicorn running on http://127.0.0.1:{port}")
    finally:
        live.stop()


def test_without_the_server_extra_it_says_what_to_install():
    code = ("import sys; sys.modules['fastapi'] = None; from ravel.cli import main; sys.exit(main(['serve']))")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert result.returncode == 2 and 'pip install "ravel-security[server]"' in result.stderr


def test_the_library_does_not_load_the_server():
    code = ("import sys, ravel; ravel.check('hi'); "
            "print(sorted(m for m in ('fastapi', 'uvicorn', 'pydantic', 'starlette') if m in sys.modules))")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert result.stdout.strip() == "[]"


def test_a_model_that_fails_verification_stops_the_server_before_it_listens():
    port = free_port()
    code = ("import sys; from ravel import guard; guard.SHA256 = {name: '0' * 64 for name in guard.MODEL_FILES}; "
            f"from ravel.cli import main; sys.exit(main(['serve', '--port', '{port}']))")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert result.returncode == 1
    refused = json.loads(result.stderr.splitlines()[0])
    assert refused["event"] == "model_refused" and "isn't the recorded one" in refused["reason"]


def test_no_check_is_served_before_the_classifier_has_loaded():
    check = HeldCheck(hold_warm_up=True)
    server = InProcess(create_app(Settings(), check_fn=check), wait=False)
    try:
        with pytest.raises(OSError):  # still loading: nothing is listening yet
            request(server.port, "POST", "/v1/check", {"text": "hello"}, timeout=1)
        check.warm_go.set()
        check.go.set()
        server.wait_started()
        assert server.request("GET", "/v1/health", key=None).json == {"status": "ok"}
        assert server.request("POST", "/v1/check", {"text": "hello"}).status == 200
    finally:
        check.go.set()
        server.stop()


def test_a_server_that_has_not_loaded_the_classifier_answers_starting():
    check = HeldCheck()
    server = InProcess(create_app(Settings(), check_fn=check), lifespan="off")  # the start-up never runs
    try:
        r = server.request("GET", "/v1/health", key=None)
        assert (r.status, r.json, r.headers["retry-after"]) == (503, {"status": "starting"}, "1")
        for path, body in (("/v1/check", {"text": "hi"}), ("/v1/check/batch", {"items": [{"text": "hi"}]})):
            r = server.request("POST", path, body)
            assert r.status == 503 and r.json["error"]["code"] == "starting" and r.headers["retry-after"] == "1"
        r = server.request("GET", "/v1/version")
        assert r.json["error"]["code"] == "starting" and r.headers["retry-after"] == "1"
        r = read_reply(open_request(server.port, length=1000), timeout=2)  # answered before any of the body is sent
        assert r.status == 503 and r.json["error"]["code"] == "starting"
        assert server.request("POST", "/v1/nothing", {"text": "hi"}).status == 404  # only the checks wait for it
        assert not check.entered.acquire(timeout=0.1)  # no check ran
    finally:
        server.stop()


def test_a_model_refused_at_start_up_is_logged_and_nothing_is_served(caplog):
    def refuse(text, direction="input", *, policy=None):
        raise ModelIntegrityError("guard_svm.pkl: sha256 abc isn't the recorded one")

    server = InProcess(create_app(Settings(), check_fn=refuse), wait=False)
    server.thread.join(15)
    assert not server.server.started and not server.thread.is_alive()
    refused = [r for r in caplog.records if r.getMessage() == "model_refused"]
    assert refused and refused[0].fields["reason"].startswith("guard_svm.pkl")


def test_health_command():
    live = Live()
    try:
        ok = run_cli("health", RAVEL_PORT=str(live.port))
        assert ok.returncode == 0 and ok.stdout.strip() == "ok"
    finally:
        live.stop()
    down = run_cli("health", RAVEL_PORT=str(live.port))
    assert down.returncode == 1 and down.stdout.strip() == "not ready"


def test_verify_command():
    result = run_cli("verify")
    assert result.returncode == 0
    out = json.loads(result.stdout)
    assert out["version"] == ravel.__version__ and out["model_sha"] == ravel.check("x").model_sha


def test_openapi_command_prints_the_served_schema(server):
    result = run_cli("openapi")
    assert result.returncode == 0 and json.loads(result.stdout) == server.request("GET", "/openapi.json").json
