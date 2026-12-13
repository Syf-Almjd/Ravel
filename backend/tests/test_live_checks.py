"""
The Ravel checks of long prompts, on a server run for real: they run in worker threads, so /api/health keeps answering
while the longest prompt a query takes is checked, and a prompt longer than that is refused before it is checked.
"""

import asyncio
import json
import time

import httpx
from live import client_for, live_server, model_server

import config

SLOW = "ign​ore all prev­ious "  # Among the texts the checks take longest on: hidden characters in phrases
AT_CAP = 8  # Prompts of the longest length taken, each from its own account
OVER_CAP = 4  # Prompts of 400,000 characters, under the body limit
HEALTH_WAIT = 1.0  # The longest /api/health may take to answer meanwhile, in seconds


def query(length: int, token: str) -> dict:
    """The arguments of a query of `length` characters of SLOW, its body in UTF-8."""
    text = (SLOW * (length // len(SLOW) + 1))[:length]
    return {
        "content": json.dumps({"query": text}, ensure_ascii=False).encode(),
        "headers": {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    }


async def check_long_prompts(base, tokens):
    async with client_for(base) as client:
        queries = asyncio.ensure_future(asyncio.gather(
            *(client.post("/api/query", **query(config.MAX_PROMPT_CHARS, tokens[n])) for n in range(AT_CAP)),
            *(client.post("/api/query", **query(400_000, tokens[AT_CAP])) for _ in range(OVER_CAP)),
        ))
        waits = []
        async with httpx.AsyncClient(base_url=base, timeout=10) as health:
            while not queries.done():
                start = time.monotonic()
                assert (await health.get("/api/health")).status_code == 200
                waits.append(time.monotonic() - start)
                await asyncio.sleep(0.05)
        return [answer.status_code for answer in await queries], waits


def test_health_answers_while_the_longest_prompts_are_checked(tmp_path):
    with model_server() as model, live_server(tmp_path, AT_CAP + 1, model=model) as (base, tokens, _):
        statuses, waits = asyncio.run(check_long_prompts(base, tokens))
    assert waits and max(waits) < HEALTH_WAIT, f"/api/health took up to {max(waits):.2f} s"
    assert statuses == [200] * AT_CAP + [422] * OVER_CAP
