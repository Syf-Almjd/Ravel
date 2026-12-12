"""
Chunked bodies that never end, sent on many connections to a server run for real: the server reads a bounded number
of them at once, so its memory stays bounded, and /api/health keeps answering.
"""

import asyncio
import subprocess
import sys
from urllib.parse import urlsplit

import httpx
import pytest
from live import allow_many_files, live_server

CONNECTIONS = 300
CHUNK = 250_000  # Four of them: just under the 1 MiB body limit
GROWTH = 200  # The most the server's memory may grow while they are held, in MB (300 bodies would take 300)


@pytest.fixture
def server(tmp_path):
    allow_many_files(4 * CONNECTIONS)
    with live_server(tmp_path, accounts=1) as served:
        yield served


def memory_mb(process) -> float:
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(process.pid)])) / 1024


async def hold_bodies(base, process):
    """Open CONNECTIONS connections that each send most of a chunked body and never its end. Returns the server's
    memory before and while they are held, and the status of a health check made meanwhile."""
    url = urlsplit(base)
    head = (
        b"POST /api/auth/logout HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
        b"Transfer-Encoding: chunked\r\n\r\n"
    )
    chunk = f"{CHUNK:x}\r\n".encode() + b" " * CHUNK + b"\r\n"
    before = memory_mb(process)
    streams = [await asyncio.open_connection(url.hostname, url.port) for _ in range(CONNECTIONS)]

    async def send(writer):
        try:
            writer.write(head)
            for _ in range(4):
                writer.write(chunk)
                await asyncio.wait_for(writer.drain(), 10)
        except (TimeoutError, OSError):
            pass  # The server has stopped reading this one

    await asyncio.gather(*(send(writer) for _, writer in streams))
    await asyncio.sleep(1)
    during = memory_mb(process)
    async with httpx.AsyncClient(base_url=base, timeout=10) as client:
        health = (await client.get("/api/health")).status_code
    for _, writer in streams:
        writer.close()
    return before, during, health


@pytest.mark.skipif(sys.platform == "win32", reason="reads the server's memory with ps")
def test_unfinished_chunked_bodies_on_many_connections_keep_the_servers_memory_bounded(server):
    base, _, process = server
    before, during, health = asyncio.run(hold_bodies(base, process))
    assert health == 200
    assert during - before < GROWTH, f"the server's memory grew from {before:.0f} MB to {during:.0f} MB"
