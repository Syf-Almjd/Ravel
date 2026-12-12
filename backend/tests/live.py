"""
A copy of the backend served for real by uvicorn, its database in a file, for the tests that need requests to be
handled at the same time.
"""

import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager

import bcrypt
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session as DBSession

import database
import middleware

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PASSWORD = "a-long-passphrase"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def live_server(tmp_path, accounts: int = 40, settings: dict[str, str] | None = None):
    """Serve a copy of the backend with `accounts` accounts (user{n}@example.com, PASSWORD), each with a session,
    and the given admin settings stored. Yields its address, the accounts' tokens and the server process."""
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
            user_id = f"user-{n}"
            db.add(database.User(id=user_id, email=f"user{n}@example.com", password_hash=hashed, display_name="User"))
            token, jti, expires = middleware.create_jwt(user_id, "user")
            db.add(database.Session(token_jti=jti, user_id=user_id, expires_at=expires))
            tokens.append(token)
        for key, value in (settings or {}).items():
            db.add(database.SystemSetting(key=key, value=value))
        db.commit()
    engine.dispose()

    port = free_port()
    env = {**os.environ, "RAVEL_JWT_SECRET": middleware.JWT_SECRET, "OLLAMA_BASE_URL": f"http://127.0.0.1:{free_port()}"}
    for name in ("RAVEL_ADMIN_EMAIL", "RAVEL_ADMIN_PASSWORD", "RAVEL_MAX_BODY_BYTES"):
        env.pop(name, None)
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=backend, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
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


def client_for(base: str, connections: int = 200) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base, timeout=60, limits=httpx.Limits(max_connections=connections))


def login(client, n: int, network: int, password: str = PASSWORD, address: int | None = None):
    """Log in account n from its own address (or from address number `address`), as a trusted proxy on this machine
    reports it."""
    body = {"email": f"user{n}@example.com", "password": password}
    host = n + 1 if address is None else address + 1
    return client.post("/api/auth/login", json=body, headers={"X-Forwarded-For": f"10.{network}.0.{host}"})
