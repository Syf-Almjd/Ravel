"""
A request whose answer takes longer than the header timeout, on a server run as the image runs it: the connection is
not closed while it is being answered, and the answer arrives.
"""

import httpx
import server_protocol
from live import live_server, model_server


def test_a_request_answered_after_the_header_timeout_gets_its_answer(tmp_path):
    with model_server(server_protocol.HEADER_SECONDS + 2) as model, live_server(tmp_path, 1, model=model) as served:
        base, tokens, _ = served
        with httpx.Client(base_url=base, timeout=60) as client:
            headers = {"Authorization": f"Bearer {tokens[0]}"}
            assert client.get("/api/auth/me", headers=headers).status_code == 200  # The connection has been used
            answer = client.post("/api/query", json={"query": "What is binary search?"}, headers=headers)
    assert answer.status_code == 200
    assert answer.json()["response"] == "A stand-in answer."
