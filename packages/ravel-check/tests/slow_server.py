"""`ravel-security serve` as the CLI runs it, with a check that takes a minute: for a test of a server that stops while
a check is still running. Run as `python slow_server.py PORT KEY`."""

import sys
import time

import uvicorn

from ravel import check
from ravel.server import logs, serving
from ravel.server.app import create_app
from ravel.server.settings import Settings


def slow(text, direction="input", *, policy=None):
    if text != "warm-up":
        time.sleep(60)
    return check(text, direction, policy=policy)


if __name__ == "__main__":
    settings = Settings(api_key=sys.argv[2], port=int(sys.argv[1]), shutdown_timeout=1)
    uvicorn.run(create_app(settings, check_fn=slow), host="127.0.0.1", port=settings.port,
                log_config=logs.uvicorn_config(settings.log_level), **serving.uvicorn_options(settings))
