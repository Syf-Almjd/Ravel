"""
Connections that send nothing, or a request's headers too slowly, on a server run as the image runs it: /api/health
keeps answering while they are open, also when there are more than the server has file handles for, and the server
closes them once they have taken longer than the header timeout, or, past its handles, the oldest first.
"""

import asyncio
import sys
import time

import httpx
import pytest
import server_protocol
from live import allow_many_files, live_server, open_connections

IDLE = 600  # Connections that send nothing
SLOW = 50  # Connections that send part of a request's headers, then nothing more


@pytest.fixture
def server(tmp_path):
    allow_many_files(4 * (IDLE + SLOW))
    with live_server(tmp_path, accounts=1) as served:
        yield served


async def closed_by_server(reader) -> bool:
    try:
        return await asyncio.wait_for(reader.read(1024), 1) == b""
    except (TimeoutError, ConnectionError):
        return False


async def idle_connections(base):
    """Open the connections, check /api/health while they are open, then wait out the header timeout. Returns the
    health checks' statuses and how many connections the server closed."""
    streams = await open_connections(base, IDLE + SLOW)
    opened = time.monotonic()
    for _, writer in streams[IDLE:]:
        writer.write(b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\n")
    await asyncio.sleep(0.5)
    async with httpx.AsyncClient(base_url=base, timeout=5) as client:
        health = [(await client.get("/api/health")).status_code for _ in range(5)]
    await asyncio.sleep(max(0.0, opened + server_protocol.HEADER_SECONDS + 1 - time.monotonic()))
    closed = await asyncio.gather(*(closed_by_server(reader) for reader, _ in streams))
    for _, writer in streams:
        writer.close()
    return health, sum(closed)


def test_idle_and_slow_connections_do_not_stop_the_server_answering_and_are_closed(server):
    base, _, _ = server
    health, closed = asyncio.run(idle_connections(base))
    assert health == [200] * 5
    assert closed == IDLE + SLOW


FILES = 1024  # The server's open-files limit in the next test: it keeps at most 512 connections open
MANY = 1100  # Idle connections, more than the server has handles for


async def connections_past_the_files_limit(base):
    """Open MANY connections that send nothing, then check /api/health. Returns its statuses, and which of the
    first and of the last 100 connections the server closed."""
    streams = await open_connections(base, MANY)
    await asyncio.sleep(0.5)
    async with httpx.AsyncClient(base_url=base, timeout=5) as client:
        health = [(await client.get("/api/health")).status_code for _ in range(5)]
    first = await asyncio.gather(*(closed_by_server(reader) for reader, _ in streams[:100]))
    last = await asyncio.gather(*(closed_by_server(reader) for reader, _ in streams[-100:]))
    for _, writer in streams:
        writer.close()
    return health, sum(first), sum(last)


@pytest.mark.skipif(sys.platform == "win32", reason="sets the server's open-files limit")
def test_past_the_connections_the_server_has_handles_for_the_oldest_idle_ones_are_closed(tmp_path):
    allow_many_files(4 * MANY)
    with live_server(tmp_path, accounts=1, open_files=FILES) as (base, _, _):
        health, first, last = asyncio.run(connections_past_the_files_limit(base))
    assert health == [200] * 5
    assert (first, last) == (100, 0)
