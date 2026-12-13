"""What `ravel-security serve` hands uvicorn, and the parts of uvicorn it builds on."""

import asyncio
import inspect
import json
import os
import re
import subprocess
import sys
from importlib import metadata

import pytest
import uvicorn
from live_server import KEY, clean_env
from uvicorn.protocols.http import h11_impl

from ravel import cli
from ravel.server import serving, uvicorn_check

PROTOCOL = "uvicorn.protocols.http.h11_impl.H11Protocol"

# `ravel-security serve` up to uvicorn.run, which only records what it is given; then the config uvicorn builds from it
SERVE = """
import json, uvicorn
from ravel import cli
given = {}
uvicorn.run = lambda app, **options: given.update(options, app=app)
code = cli.main(["serve"])
config = uvicorn.Config(given.pop("app"), **given)
print(json.dumps({"code": code, "ws": config.ws}))
"""


def test_serve_turns_websockets_off_in_the_config_it_gives_uvicorn():
    """With no WebSocket library installed uvicorn serves no WebSocket either way, so a live request can't tell whether
    `ws: none` is set: this looks at the setting itself."""
    r = subprocess.run([sys.executable, "-c", SERVE], env=clean_env(RAVEL_API_KEY=KEY), capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout.splitlines()[-1]) == {"code": 0, "ws": "none"}


def test_the_installed_uvicorn_has_every_part_the_server_builds_on():
    assert uvicorn_check.missing() == []


def test_the_check_covers_every_method_and_attribute_the_subclass_takes_from_uvicorns_class():
    source = inspect.getsource(serving.HeaderDeadlineProtocol)
    assert set(re.findall(r"super\(\)\.(\w+)", source)) - {"__init__"} == set(uvicorn_check.METHODS)
    own = set(vars(serving.HeaderDeadlineProtocol)) | set(re.findall(r"\bself\.(\w+)\s*=(?!=)", source))
    assert set(re.findall(r"\bself\.(\w+)", source)) - own == set(uvicorn_check.ATTRIBUTES)


def test_the_package_requires_the_uvicorn_range_the_start_up_check_supports():
    """Below 1, and without 0.43 and 0.44: on those two a request still sending its body when the server stops is
    answered a plain-text 500, not the JSON 503 shutting_down."""
    (requirement,) = [r for r in metadata.requires("ravel-security") if r.startswith("uvicorn")]
    specifiers = requirement.split(";")[0].removeprefix("uvicorn").strip()
    expected = {">=0.30.0", "!=0.43.*", "!=0.44.*", "<1"}
    assert set(specifiers.split(",")) == expected == set(uvicorn_check.SUPPORTED.split(","))


@pytest.mark.parametrize("version, supported", [
    ("0.30.0", True), ("0.42.0", True), ("0.45.0", True), ("0.56.0", True), ("0.99.0", True), ("0.30", True),
    ("0.29.0", False), ("0.23.2", False), ("0.43.0", False), ("0.43.1", False), ("0.44", False), ("0.44.0", False),
    ("1.0.0", False), ("1", False), ("2.1.0", False), ("", False), ("unknown", False),
])
def test_a_uvicorn_version_is_supported_only_inside_the_range(version, supported):
    assert uvicorn_check.supported(version) is supported


@pytest.mark.parametrize("version", ["0.30.0", "0.45.0", "0.56.0"])
def test_a_uvicorn_inside_the_range_with_every_part_passes_the_check(monkeypatch, version):
    monkeypatch.setattr(uvicorn, "__version__", version)
    assert uvicorn_check.problem() is None


def serve_error(monkeypatch, capsys) -> str:
    """What `ravel-security serve` writes to stderr when it refuses to start; it must not start."""
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: pytest.fail("the server started"))
    for name in [name for name in os.environ if name.startswith("RAVEL_")]:
        monkeypatch.delenv(name)
    assert cli.main(["serve"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err.count("\n") == 1 and "Traceback" not in out.err
    return out.err


@pytest.mark.parametrize("version", ["0.44.0", "0.43.0", "0.23.2", "1.0.0"])
def test_serve_refuses_a_uvicorn_outside_the_range_naming_the_version_and_the_range(monkeypatch, capsys, version):
    monkeypatch.setattr(uvicorn, "__version__", version)
    error = serve_error(monkeypatch, capsys)
    assert error.startswith(f"ravel-security serve: uvicorn {version} is outside the range ravel-security ")
    assert error.endswith(f'Install a supported uvicorn: "uvicorn{uvicorn_check.SUPPORTED}".\n')


@pytest.mark.parametrize("method", ["shutdown", "connection_lost"])  # asyncio's own connection_lost does not count
def test_a_method_uvicorn_no_longer_has_is_named(monkeypatch, method):
    monkeypatch.delattr(h11_impl.H11Protocol, method)
    assert uvicorn_check.missing() == [f"{PROTOCOL}.{method}()"]


def test_a_protocol_class_or_module_that_has_gone_is_named(monkeypatch):
    monkeypatch.delattr(h11_impl, "H11Protocol")
    assert uvicorn_check.missing() == [PROTOCOL]
    monkeypatch.setitem(sys.modules, "uvicorn.protocols.http.h11_impl", None)  # import raises ImportError
    assert uvicorn_check.missing() == [PROTOCOL]


class WithoutCycle(asyncio.Protocol):
    """uvicorn's protocol class as a later release might have it: no `cycle`, the request being served."""

    def __init__(self, app_state, _loop=None):
        self.app_state = app_state
        self.loop = _loop

    def connection_made(self, transport):
        self.transport = transport

    def connection_lost(self, exc):
        pass

    def on_response_complete(self):
        self.done = self.cycle == "done"  # read, never set

    def shutdown(self):
        pass


def test_an_attribute_uvicorn_no_longer_sets_is_named(monkeypatch):
    monkeypatch.setattr(h11_impl, "H11Protocol", WithoutCycle)
    assert uvicorn_check.missing() == [f"{PROTOCOL}.cycle"]


def test_serve_stops_before_it_listens_and_names_what_is_missing_and_the_uvicorn_version(monkeypatch, capsys):
    monkeypatch.delattr(h11_impl.H11Protocol, "shutdown")
    monkeypatch.setattr(uvicorn, "__version__", "0.99.0")  # inside the range
    error = serve_error(monkeypatch, capsys)
    assert error.startswith(f"ravel-security serve: uvicorn 0.99.0 has no {PROTOCOL}.shutdown(),")
    assert f'Install another supported uvicorn: "uvicorn{uvicorn_check.SUPPORTED}"' in error


def test_without_uvicorns_source_the_methods_are_still_checked(monkeypatch):
    def no_source(_):
        raise OSError("could not get source code")

    monkeypatch.setattr(uvicorn_check.inspect, "getsource", no_source)
    assert uvicorn_check.missing() == []
    monkeypatch.delattr(h11_impl.H11Protocol, "on_response_complete")
    assert uvicorn_check.missing() == [f"{PROTOCOL}.on_response_complete()"]
