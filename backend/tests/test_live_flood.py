"""
Floods of logged-in requests, sent at one moment to a server run for real: past the number of requests that may use
the database at once, the server answers 503 with Retry-After, never 500, and /api/health keeps answering; and a flood
from one account, with a valid token or one that is no longer valid, leaves places for every other account.
"""

import asyncio
import time

import pytest
from live import allow_many_files, client_for, live_server, open_connections

import database

FLOOD = 3 * database.MAX_DB_REQUESTS
SENDERS = FLOOD // database.MAX_DB_REQUESTS_PER_CALLER  # Accounts the flood comes from, each sending its share
HEALTH_WAIT = 5.0  # The longest /api/health may take to answer during the flood, in seconds


@pytest.fixture
def server(tmp_path):
    """The server and this test each need a file handle per connection, more than some systems give by default."""
    allow_many_files(4 * FLOOD)
    with live_server(tmp_path, accounts=SENDERS) as served:
        yield served


async def answer(reader, writer) -> tuple[int, str | None]:
    """The status of the answer to a request already sent, and its Retry-After."""
    head = (await reader.read()).split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
    writer.close()
    headers = {name.lower(): value for name, value in (line.split(": ", 1) for line in head[1:])}
    return int(head[0].split()[1]), headers.get("retry-after")


def get(token: str) -> bytes:
    return (
        "GET /api/conversations HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        f"Authorization: Bearer {token}\r\nConnection: close\r\n\r\n"
    ).encode()


async def flood(base, tokens):
    """Open FLOOD connections, send a logged-in GET on each at one moment, from the accounts in turn, and ask
    /api/health over and over until they are all answered. Returns the answers and how long each health check took."""
    streams = await open_connections(base, FLOOD)
    for n, (_, writer) in enumerate(streams):
        writer.write(get(tokens[n % len(tokens)]))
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
    base, tokens, _ = server
    answers, waits = asyncio.run(flood(base, tokens))
    statuses = [status for status, _ in answers]
    assert set(statuses) == {200, 503}, sorted(set(statuses))
    assert statuses.count(200) >= database.MAX_DB_REQUESTS
    assert {retry for status, retry in answers if status == 503} == {"5"}
    assert waits and max(waits) < HEALTH_WAIT, f"/api/health took up to {max(waits):.2f} s"


async def one_account_floods(base, tokens):
    """FLOOD GETs from account 0 and FLOOD from account 1 after it has logged out, sent at one moment, beside
    MAX_DB_REQUESTS_PER_CALLER GETs from each of four other accounts. Returns the statuses of those."""
    async with client_for(base, connections=1) as client:
        assert (await client.post("/api/auth/logout", headers={"Authorization": f"Bearer {tokens[1]}"})).status_code == 200
    streams = await open_connections(base, 2 * FLOOD)
    for n, (_, writer) in enumerate(streams):
        writer.write(get(tokens[n % 2]))
    work = asyncio.ensure_future(asyncio.gather(*(answer(reader, writer) for reader, writer in streams)))
    async with client_for(base, connections=100) as client:
        others = await asyncio.gather(*(
            client.get("/api/conversations", headers={"Authorization": f"Bearer {tokens[account]}"})
            for account in range(2, 6) for _ in range(database.MAX_DB_REQUESTS_PER_CALLER)
        ))
    flooded = await work
    return [answer.status_code for answer in others], flooded


def test_a_flood_from_one_account_leaves_places_for_the_others(server):
    base, tokens, _ = server
    others, flooded = asyncio.run(one_account_floods(base, tokens))
    assert others == [200] * (4 * database.MAX_DB_REQUESTS_PER_CALLER)
    assert {status for status, _ in flooded[0::2]} <= {200, 503}
    assert {status for status, _ in flooded[1::2]} <= {401, 503}
