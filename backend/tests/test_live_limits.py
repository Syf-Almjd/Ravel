"""
The limits hold when the requests they count are handled at the same time, on a server run for real (uvicorn, its
database in a file), where route handlers run in worker threads.
"""

import asyncio

import pytest
from live import client_for, live_server, login


@pytest.fixture
def server(tmp_path):
    with live_server(tmp_path, accounts=1) as served:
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

