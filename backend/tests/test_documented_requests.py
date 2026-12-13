"""
The requests the docs page's quick start shows work as written against the app.
"""

import json
import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[2] / "frontend" / "app" / "pages" / "docs.vue"


def documented_requests():
    """Each curl request in the quick start, as (path, JSON body), in order."""
    quickstart = DOCS.read_text().split("<!-- QUICKSTART -->")[1].split("<!-- API ENDPOINTS -->")[0]
    commands = re.findall(r"curl[^\n]*?http://localhost:8000(/\S+)(.*?)-d '(\{.*?\})'", quickstart, re.S)
    return [(path, json.loads(body)) for path, _, body in commands]


def test_the_quick_start_requests_work_as_written(client):
    (login_path, credentials), (chat_path, chat) = documented_requests()
    body = {**credentials, "display_name": "You"}
    assert client.post("/api/auth/register", json=body).status_code == 200
    token = client.post(login_path, json=credentials).json()["token"]
    resp = client.post(chat_path, json=chat, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["response"]
