"""What `ravel-security serve` hands uvicorn, and the parts of uvicorn it builds on."""

import json
import subprocess
import sys

from live_server import KEY, clean_env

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
