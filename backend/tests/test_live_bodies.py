"""
Bodies that never end, sent on many connections to a server run for real: the server reads a bounded number of
chunked ones at once, so its memory stays bounded, and /api/health keeps answering; and a body with a declared length
takes no database place while it is awaited, and is answered 408 once it is late.
"""

import asyncio
import subprocess
import sys

import httpx
import pytest
from app import BODY_READ_SECONDS
from live import allow_many_files, live_server, open_connections

import database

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
    head = (
        b"POST /api/auth/logout HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
        b"Transfer-Encoding: chunked\r\n\r\n"
    )
    chunk = f"{CHUNK:x}\r\n".encode() + b" " * CHUNK + b"\r\n"
    before = memory_mb(process)
    streams = await open_connections(base, CONNECTIONS)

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


UPLOADS = 110  # More than the requests that use the database at once (database.MAX_DB_REQUESTS)


async def unfinished_uploads(base, tokens):
    """UPLOADS memory imports from account 0, each with a declared length and only part of its body. Returns the
    statuses of account 1's requests made while they wait, and of the uploads once the server has answered them."""
    head = (
        f"POST /api/memories/import HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {tokens[0]}\r\n"
        "Content-Type: multipart/form-data; boundary=b\r\nContent-Length: 1000\r\n\r\n--b\r\n"
    ).encode()
    streams = await open_connections(base, UPLOADS)
    for _, writer in streams:
        writer.write(head)
    await asyncio.sleep(1)
    async with httpx.AsyncClient(base_url=base, timeout=10) as client:
        headers = {"Authorization": f"Bearer {tokens[1]}"}
        others = await asyncio.gather(
            *(client.get("/api/memories", headers=headers) for _ in range(database.MAX_DB_REQUESTS_PER_CALLER))
        )

    async def status(reader):
        line = await asyncio.wait_for(reader.readline(), BODY_READ_SECONDS + 5)
        return int(line.split()[1]) if line else None

    uploads = await asyncio.gather(*(status(reader) for reader, _ in streams))
    for _, writer in streams:
        writer.close()
    return [answer.status_code for answer in others], uploads


def test_uploads_whose_body_does_not_arrive_hold_no_database_place_and_are_answered_408(tmp_path):
    allow_many_files(4 * UPLOADS)
    with live_server(tmp_path, accounts=2) as (base, tokens, _):
        others, uploads = asyncio.run(unfinished_uploads(base, tokens))
    assert others == [200] * database.MAX_DB_REQUESTS_PER_CALLER
    assert uploads == [408] * UPLOADS
