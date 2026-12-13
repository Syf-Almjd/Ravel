"""
Every setting in config.py is read by the server: none is listed that changes nothing.
"""

import re
from pathlib import Path

import config

BACKEND = Path(__file__).resolve().parent.parent


def test_every_setting_in_config_is_read_by_the_server():
    sources = [path.read_text() for path in BACKEND.rglob("*.py") if "tests" not in path.parts and path.name != "config.py"]
    own = (BACKEND / "config.py").read_text()
    names = [name for name in vars(config) if name.isupper()]
    unread = [
        name for name in names
        if not any(f"config.{name}" in source for source in sources) and len(re.findall(rf"\b{name}\b", own)) < 2
    ]
    assert unread == []
