"""
A flood of logged-in requests, sent at one moment to a server run for real: past the number of requests that may use
the database at once, the server answers 503 with Retry-After, never 500, and /api/health keeps answering.
"""

import asyncio
import sys
import time
from urllib.parse import urlsplit

import pytest
from live import client_for, live_server

import database

FLOOD = 3 * database.MAX_DB_REQUESTS
HEALTH_WAIT = 5.0  # The longest /api/health may take to answer during the flood, in seconds


@pytest.fixture
def server(tmp_path):
    """The server and this test each need a file handle per connection, more than some systems give by default."""
    if sys.platform != "win32":
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        wanted = 4 * FLOOD if hard == resource.RLIM_INFINITY else min(4 * FLOOD, hard)
        if soft < wanted:
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
    with live_server(tmp_path, accounts=1) as served:
        yield served


async def answer(reader, writer) -> tuple[int, str | None]:
    """The status of the answer to a request already sent, and its Retry-After."""
    head = (await reader.read()).split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
    writer.close()
    headers = {name.lower(): value for name, value in (line.split(": ", 1) for line in head[1:])}
    return int(head[0].split()[1]), headers.get("retry-after")


async def flood(base, token):
    """Open FLOOD connections, send a logged-in GET on each at one moment, and ask /api/health over and over until
    they are all answered. Returns the answers and how long each health check took."""
    url = urlsplit(base)
    request = (
        "GET /api/conversations HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        f"Authorization: Bearer {token}\r\nConnection: close\r\n\r\n"
    ).encode()
    streams = [await asyncio.open_connection(url.hostname, url.port) for _ in range(FLOOD)]
    for _, writer in streams:
        writer.write(request)
    work = asyncio.ensure_future(asyncio.gather(*(answer(reader, writer) for reader, writer in streams)))
    waits = []
    async with client_for(base, connections=1) as client:
        while not work.done():
            start = time.monotonic()
            assert (await client.get("/api/health")).status_code == 200
            waits.append(time.monotonic() - start)
            await asyncio.sleep(0.05)
    return await work, waits


def test_a_flood_is_answered_503_with_retry_after_past_the_limit_and_never_500(server):
    base, (token,), _ = server
    answers, waits = asyncio.run(flood(base, token))
    statuses = [status for status, _ in answers]
    assert set(statuses) == {200, 503}, sorted(set(statuses))
    assert statuses.count(200) >= database.MAX_DB_REQUESTS
    assert {retry for status, retry in answers if status == 503} == {"5"}
    assert waits and max(waits) < HEALTH_WAIT, f"/api/health took up to {max(waits):.2f} s"
