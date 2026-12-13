"""
The limits hold when the requests they count are handled at the same time, on a server run for real (uvicorn, its
database in a file), where route handlers run in worker threads.
"""

import asyncio

import pytest
from live import client_for, live_server, login

import database

ROOM = 3  # The account limits the server is given, for conversations and for memories
SENT = database.MAX_DB_REQUESTS_PER_CALLER // 2  # Of each, so that together they are as many as one account may send


@pytest.fixture
def server(tmp_path):
    settings = {"max_conversations_per_user": str(ROOM), "max_memories_per_user": str(ROOM)}
    with live_server(tmp_path, accounts=1, settings=settings) as served:
        yield served


async def statuses(requests):
    return sorted(answer.status_code for answer in await asyncio.gather(*requests))


def test_wrong_passwords_sent_together_are_counted_as_if_sent_one_after_another(server):
    """One after another, 20 wrong passwords from 20 addresses are checked, and from the 21st every address waits."""
    base, _, _ = server

    async def burst():
        async with client_for(base) as client:
            return await statuses(login(client, 0, 1, "wrong-password", address=n) for n in range(40))

    assert asyncio.run(burst()) == [401] * 20 + [429] * 20


def test_the_account_limits_hold_for_requests_sent_together(server):
    base, (token,), _ = server
    headers = {"Authorization": f"Bearer {token}"}
    memory = {"memory_type": "fact", "content": "The user's favourite colour is green."}

    async def burst():
        async with client_for(base) as client:
            conversations = statuses(client.post("/api/conversations", json={}, headers=headers) for _ in range(SENT))
            memories = statuses(client.post("/api/memories", json=memory, headers=headers) for _ in range(SENT))
            answers = await asyncio.gather(conversations, memories)
            kept = [len((await client.get(path, headers=headers)).json()) for path in ("/api/conversations", "/api/memories")]
            return answers, kept

    answers, kept = asyncio.run(burst())
    assert answers == [[200] * ROOM + [403] * (SENT - ROOM)] * 2
    assert kept == [ROOM, ROOM]
