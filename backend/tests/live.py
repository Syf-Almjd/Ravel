"""
A copy of the backend served for real by uvicorn, its database in a file, for the tests that need requests to be
handled at the same time.
"""

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import bcrypt
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session as DBSession

import database
import middleware

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PASSWORD = "a-long-passphrase"


def image_command() -> list[str]:
    """The uvicorn command the Docker image runs, without its address and port, so that the tests serve the way the
    image does."""
    with open(os.path.join(BACKEND, "..", "Dockerfile")) as f:
        command = json.loads([line for line in f if line.startswith("CMD [")][-1][len("CMD "):])
    for option in ("--host", "--port"):
        at = command.index(option)
        del command[at:at + 2]
    return command[1:]  # Without "uvicorn"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def allow_many_files(count: int):
    """Let this process, and the servers it starts, open `count` files and connections, which some systems don't by
    default."""
    if sys.platform == "win32":
        return
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = count if hard == resource.RLIM_INFINITY else min(count, hard)
    if soft < wanted:
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))


def limit_open_files(count: int):
    import resource

    resource.setrlimit(resource.RLIMIT_NOFILE, (count, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))


@contextmanager
def model_server(delay: float = 0.0):
    """A stand-in for Ollama that answers every prompt after `delay` seconds. Yields its address."""

    class Answer(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def send(self, answer):
            data = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.send({"models": [{"name": "gemma3:1b"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            time.sleep(delay)
            self.send({"model": body.get("model"), "response": "A stand-in answer.", "done": True})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def live_server(
    tmp_path, accounts: int = 40, settings: dict[str, str] | None = None, admin: bool = False, model: str | None = None,
    open_files: int | None = None,
):
    """Serve a copy of the backend with `accounts` accounts (user{n}@example.com, PASSWORD), each with a session,
    and the given admin settings stored; account 0 is an admin when `admin` is set. The model server is `model`,
    else an address where none answers; `open_files` is the server's open-files limit, else this process's. Yields
    its address, the accounts' tokens and the server process."""
    backend = tmp_path / "backend"
    shutil.copytree(
        BACKEND, backend, ignore=shutil.ignore_patterns("tests", "__pycache__", "*.db", "chroma_db", ".secret_key")
    )
    engine = create_engine(f"sqlite:///{backend / 'data' / 'ravel.db'}")
    database.Base.metadata.create_all(engine)
    hashed = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(12)).decode()
    tokens = []
    with DBSession(engine) as db:
        for n in range(accounts):
            user_id, role = f"user-{n}", "admin" if admin and n == 0 else "user"
            db.add(database.User(
                id=user_id, email=f"user{n}@example.com", password_hash=hashed, display_name="User", role=role
            ))
            token, jti, expires = middleware.create_jwt(user_id, role)
            db.add(database.Session(token_jti=jti, user_id=user_id, expires_at=expires))
            tokens.append(token)
        for key, value in (settings or {}).items():
            db.add(database.SystemSetting(key=key, value=value))
        db.commit()
    engine.dispose()

    port = free_port()
    env = {
        **os.environ, "RAVEL_JWT_SECRET": middleware.JWT_SECRET, "RAVEL_DATA_DIR": str(backend / "data"),
        "OLLAMA_BASE_URL": model or f"http://127.0.0.1:{free_port()}",
    }
    for name in ("RAVEL_ADMIN_EMAIL", "RAVEL_ADMIN_PASSWORD", "RAVEL_MAX_BODY_BYTES"):
        env.pop(name, None)
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", *image_command(), "--host", "127.0.0.1", "--port", str(port)],
        cwd=backend, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        preexec_fn=None if open_files is None else lambda: limit_open_files(open_files),
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 120
        while True:
            try:
                if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if process.poll() is not None or time.monotonic() > deadline:
                pytest.fail("the server did not start")
            time.sleep(0.2)
        yield base, tokens, process
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


async def open_connections(base: str, count: int) -> list:
    """`count` connections to the server, opened 50 at a time, so that the system's queue of connections not yet
    accepted (128 on macOS) never overflows. Returns their (reader, writer) pairs."""
    host, port = base.removeprefix("http://").split(":")
    streams = []
    for _ in range(count):
        streams.append(await asyncio.open_connection(host, int(port)))
        if len(streams) % 50 == 0:
            await asyncio.sleep(0.05)
    return streams


def client_for(base: str, connections: int = 200) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base, timeout=60, limits=httpx.Limits(max_connections=connections))


def login(client, n: int, network: int, password: str = PASSWORD, address: int | None = None):
    """Log in account n from its own address (or from address number `address`), as a trusted proxy on this machine
    reports it."""
    body = {"email": f"user{n}@example.com", "password": password}
    host = n + 1 if address is None else address + 1
    return client.post("/api/auth/login", json=body, headers={"X-Forwarded-For": f"10.{network}.0.{host}"})
