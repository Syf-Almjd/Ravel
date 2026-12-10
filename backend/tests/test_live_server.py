"""
The server keeps answering under load. Run for real (uvicorn, its database in a file), it serves 40 logged-in
requests and 40 logins at the same time, answers /api/health while it does, and stops soon after SIGTERM.
"""

import asyncio
import os
import shutil
import signal
import socket
import subprocess
import sys
import time

import bcrypt
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session as DBSession

import database
import middleware

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PASSWORD = "a-long-passphrase"
ACCOUNTS = 40
# Generous, for a busy test machine: a server that does its database or bcrypt work on the event loop takes far longer
HEALTH_WAIT = 5.0  # The longest /api/health may take to answer while the server is busy, in seconds
STOP_WAIT = 20.0  # The longest the server may take to stop after SIGTERM, with 40 logins to finish, in seconds


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    """A copy of the backend served by uvicorn, with 40 accounts that each have a session.
    Yields its address, the accounts' tokens and the server process."""
    backend = tmp_path / "backend"
    shutil.copytree(
        BACKEND, backend, ignore=shutil.ignore_patterns("tests", "__pycache__", "*.db", "chroma_db", ".secret_key")
    )
    engine = create_engine(f"sqlite:///{backend / 'data' / 'ravel.db'}")
    database.Base.metadata.create_all(engine)
    hashed = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(12)).decode()
    tokens = []
    with DBSession(engine) as db:
        for n in range(ACCOUNTS):
            user_id = f"user-{n}"
            db.add(database.User(id=user_id, email=f"user{n}@example.com", password_hash=hashed, display_name="User"))
            token, jti, expires = middleware.create_jwt(user_id, "user")
            db.add(database.Session(token_jti=jti, user_id=user_id, expires_at=expires))
            tokens.append(token)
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


def login(client, n, network):
    """Log in account n from its own address, as a trusted proxy on this machine reports it."""
    body = {"email": f"user{n}@example.com", "password": PASSWORD}
    return client.post("/api/auth/login", json=body, headers={"X-Forwarded-For": f"10.{network}.0.{n + 1}"})


def client_for(base):
    return httpx.AsyncClient(base_url=base, timeout=60, limits=httpx.Limits(max_connections=200))


async def busy_server(base, tokens):
    """40 logged-in GETs and 40 logins at once; /api/health is asked over and over until they are all answered.
    Returns their answers and how long each health check took."""
    async with client_for(base) as client:
        gets = [client.get("/api/conversations", headers={"Authorization": f"Bearer {token}"}) for token in tokens]
        work = asyncio.ensure_future(asyncio.gather(*gets, *(login(client, n, 1) for n in range(ACCOUNTS))))
        waits = []
        while not work.done():
            start = time.monotonic()
            health = await client.get("/api/health")
            waits.append(time.monotonic() - start)
            assert health.status_code == 200
            await asyncio.sleep(0.05)
        return await work, waits


async def stop_while_busy(base, process):
    """40 logins, then SIGTERM while they are answered. Returns how long the server took to stop."""
    async with client_for(base) as client:
        logins = [asyncio.ensure_future(login(client, n, 2)) for n in range(ACCOUNTS)]
        await asyncio.sleep(0.3)
        process.send_signal(signal.SIGTERM)
        start = time.monotonic()
        await asyncio.gather(*logins, return_exceptions=True)
        while process.poll() is None and time.monotonic() - start < 60:
            await asyncio.sleep(0.05)
        return time.monotonic() - start


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM is a POSIX signal")
def test_the_server_keeps_answering_under_load_and_stops_on_sigterm(server):
    base, tokens, process = server
    answers, waits = asyncio.run(busy_server(base, tokens))
    assert [answer.status_code for answer in answers] == [200] * (2 * ACCOUNTS)
    assert waits and max(waits) < HEALTH_WAIT, f"/api/health took up to {max(waits):.2f} s"
    stopped = asyncio.run(stop_while_busy(base, process))
    assert process.poll() is not None and stopped < STOP_WAIT, f"the server took {stopped:.2f} s to stop"
