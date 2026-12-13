"""
Requests that would make the same row, sent together to a server run for real (uvicorn, its database in a file), are
answered as if they came one after another: never 500.
"""

import asyncio

import httpx
import pytest
from live import client_for, live_server, model_server

import middleware

TOGETHER = 6
CHATS = middleware.MAX_MODEL_REQUESTS_PER_ACCOUNT  # As many as one account may have waiting on the model


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """Account 0 is an admin, account 1 a user; registration is open; the model answers at once."""
    races = tmp_path_factory.mktemp("races")
    settings = {"registration_enabled": "true"}
    with model_server() as model, live_server(races, 2, settings=settings, admin=True, model=model) as served:
        yield served


def together(base, send, count=TOGETHER):
    """send(client, n) for n in range(count), all at once. Returns the answers."""

    async def run():
        async with client_for(base) as client:
            return await asyncio.gather(*(send(client, n) for n in range(count)))

    return asyncio.run(run())


def test_one_email_registered_from_several_addresses_at_once_makes_one_account(server):
    base, _, _ = server
    body = {"email": "new@example.com", "password": "a-long-passphrase", "display_name": "New"}
    answers = together(base, lambda client, n: client.post(
        "/api/auth/register", json=body, headers={"X-Forwarded-For": f"10.7.0.{n + 1}"}
    ))
    assert sorted(answer.status_code for answer in answers) == [200] + [409] * (TOGETHER - 1)


def test_the_first_save_of_a_setting_sent_together_is_answered_200_each_time(server):
    base, (admin, _), _ = server
    headers = {"Authorization": f"Bearer {admin}"}
    answers = together(base, lambda client, n: client.put(
        "/api/admin/settings", json={"max_conversations_per_user": 50 + n}, headers=headers
    ))
    assert [answer.status_code for answer in answers] == [200] * TOGETHER


def test_chats_that_start_one_new_conversation_together_are_all_answered_and_kept(server):
    base, (_, token), _ = server
    headers = {"Authorization": f"Bearer {token}"}
    answers = together(base, lambda client, n: client.post(
        "/api/chat", json={"prompt": f"Question {n}", "conversation_id": "conv_together"}, headers=headers
    ), CHATS)
    assert [answer.status_code for answer in answers] == [200] * CHATS
    conversations = httpx.get(f"{base}/api/conversations", headers=headers).json()
    assert [c["id"] for c in conversations] == ["conv_together"]
    messages = httpx.get(f"{base}/api/conversations/conv_together/messages", headers=headers).json()
    assert sorted(m["text"] for m in messages if m["sender"] == "user") == [f"Question {n}" for n in range(CHATS)]
