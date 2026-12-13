"""
Requests that wait on a slow model, as many as the accounts may send, leave the server free for everyone else: on a
server run for real, logins and logged-in requests keep being answered 200 while the model is busy, and the prompts
past the model's places, or past the places one account may hold, are answered 503 with Retry-After.
"""

import asyncio

import pytest
from live import client_for, live_server, login, model_server

import middleware

SENDERS = 8  # Accounts, enough to fill every place with the model, that each send as many prompts as a minute allows
MODEL_DELAY = 3.0  # Seconds the model takes to answer each prompt


@pytest.fixture
def server(tmp_path):
    with model_server(MODEL_DELAY) as model, live_server(tmp_path, SENDERS + 2, model=model) as served:
        yield served


async def busy_model(base, tokens):
    async with client_for(base, connections=300) as client:
        prompts = [
            client.post(
                "/api/chat", json={"prompt": f"Question {n}", "conversation_id": f"conv_{account}_{n}"},
                headers={"Authorization": f"Bearer {tokens[account]}"},
            )
            for account in range(SENDERS) for n in range(middleware.MODEL_REQUEST_LIMIT)
        ]
        waiting = asyncio.ensure_future(asyncio.gather(*prompts))
        await asyncio.sleep(1.0)  # The prompts let in are now waiting on the model
        assert not waiting.done()
        headers = {"Authorization": f"Bearer {tokens[SENDERS]}"}
        others = await asyncio.gather(
            *(client.get("/api/conversations", headers=headers) for _ in range(40)),
            *(login(client, SENDERS + 1, 3, address=n) for n in range(5)),
        )
        assert not waiting.done(), "the model answered before the other requests were made"
        return await waiting, others


def test_the_server_keeps_answering_everyone_else_while_the_model_is_busy(server):
    base, tokens, _ = server
    prompts, others = asyncio.run(busy_model(base, tokens))
    assert [answer.status_code for answer in others] == [200] * 45
    answered = [answer for answer in prompts if answer.status_code == 200]
    busy = [answer for answer in prompts if answer.status_code == 503]
    assert len(answered) == middleware.MAX_MODEL_REQUESTS and len(answered) + len(busy) == len(prompts)
    assert {answer.headers["Retry-After"] for answer in busy} == {"5"}
    per_account = middleware.MODEL_REQUEST_LIMIT
    for account in range(SENDERS):
        sent = prompts[account * per_account:(account + 1) * per_account]
        assert sum(answer.status_code == 200 for answer in sent) <= middleware.MAX_MODEL_REQUESTS_PER_ACCOUNT
