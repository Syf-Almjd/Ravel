"""
The server reports through the "ravel" logger, never with print, so its messages carry a level and can be routed.
"""

import logging
import re
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parent.parent


def test_no_server_module_prints():
    printed = [
        f"{path.relative_to(BACKEND)}:{n}"
        for path in BACKEND.rglob("*.py") if not {"tests", "scripts"} & set(path.parts)
        for n, line in enumerate(path.read_text().splitlines(), 1) if re.match(r"\s*print\(", line)
    ]
    assert printed == []


def test_startup_and_shutdown_are_logged(caplog, monkeypatch):
    import sys

    monkeypatch.delenv("RAVEL_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("RAVEL_ADMIN_PASSWORD", raising=False)
    with caplog.at_level(logging.INFO, logger="ravel"), TestClient(sys.modules["app"].app):
        pass
    said = [(record.name, record.levelname, record.getMessage()) for record in caplog.records]
    assert ("ravel", "INFO", "Ravel 2.0.0 starting") in said
    assert any(message.startswith("Database ready at ") for _, _, message in said)
    assert ("ravel", "INFO", "Ravel shut down.") in said
