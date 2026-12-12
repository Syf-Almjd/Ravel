"""
The server keeps answering under load. Run for real (uvicorn, its database in a file), it serves 40 logged-in
requests and 40 logins at the same time, answers /api/health while it does, and stops soon after SIGTERM.
"""

import asyncio
import signal
import sys
import time

import pytest
from live import client_for, live_server, login

ACCOUNTS = 40
# Generous, for a busy test machine: a server that does its database or bcrypt work on the event loop takes far longer
HEALTH_WAIT = 5.0  # The longest /api/health may take to answer while the server is busy, in seconds
STOP_WAIT = 20.0  # The longest the server may take to stop after SIGTERM, with 40 logins to finish, in seconds


@pytest.fixture
def server(tmp_path):
    """A copy of the backend served by uvicorn, with 40 accounts that each have a session."""
    with live_server(tmp_path, ACCOUNTS) as served:
        yield served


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
