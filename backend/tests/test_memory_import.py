"""
A memory's importance is a number from 0 to 1. An import file line whose [importance: ...] isn't one
is refused with 400, naming the line, and nothing from that file is saved.
"""

import pytest

import database


def upload(client, headers, content):
    return client.post("/api/memories/import", files={"file": ("m.md", content, "text/markdown")}, headers=headers)


def stored(db_session, user):
    rows = db_session.query(database.Memory).filter_by(user_id=user.id).order_by(database.Memory.content).all()
    return [(m.content, m.importance) for m in rows]


@pytest.mark.parametrize("value", ["1.2.3", ".", "", " ", "high", "1.5", "2", "-0.5", "nan", "inf", "1e3", "0x1", "1_0", "0.5x"])
def test_an_importance_that_is_not_a_number_from_0_to_1_is_refused(client, db_session, regular_user, value):
    user, headers = regular_user
    resp = upload(client, headers, f"### Facts\n- Kept out because the next line is bad\n- Bad line [importance:{value}]\n")
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Line 3: the importance has to be a number from 0 to 1, as in [importance: 0.8]"
    assert stored(db_session, user) == []


@pytest.mark.parametrize(("value", "importance"), [("0", 0.0), ("1", 1.0), ("1.0", 1.0), (" 0.8", 0.8), (" .25 ", 0.25)])
def test_an_importance_from_0_to_1_is_imported(client, db_session, regular_user, value, importance):
    user, headers = regular_user
    resp = upload(client, headers, f"### Facts\n- Rated [importance:{value}]\n- Not rated\n")
    assert resp.status_code == 200
    assert stored(db_session, user) == [("Not rated", 0.5), ("Rated", importance)]


@pytest.mark.parametrize("importance", [-0.1, 1.01, 5, True, False])
def test_the_api_takes_an_importance_from_0_to_1_only(client, db_session, regular_user, importance):
    user, headers = regular_user
    add = {"memory_type": "fact", "content": "Likes tea"}
    assert client.post("/api/memories", json=add | {"importance": importance}, headers=headers).status_code == 422
    made = client.post("/api/memories", json=add | {"importance": 1}, headers=headers)
    assert made.status_code == 200
    edit = f"/api/memories/{made.json()['id']}"
    assert client.put(edit, json={"importance": importance}, headers=headers).status_code == 422
    assert client.put(edit, json={"importance": 0}, headers=headers).status_code == 200
    assert stored(db_session, user) == [("Likes tea", 0.0)]


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_an_importance_that_is_not_a_finite_number_is_answered_422(client, db_session, regular_user, value):
    user, headers = regular_user
    headers = {**headers, "Content-Type": "application/json"}
    body = '{"memory_type": "fact", "content": "Likes tea", "importance": ' + value + "}"
    resp = client.post("/api/memories", content=body, headers=headers)
    assert resp.status_code == 422
    assert [error["loc"] for error in resp.json()["detail"]] == [["body", "importance"]]
    made = client.post("/api/memories", json={"memory_type": "fact", "content": "Likes tea"}, headers=headers)
    edit = client.put(f"/api/memories/{made.json()['id']}", content='{"importance": ' + value + "}", headers=headers)
    assert edit.status_code == 422
    assert stored(db_session, user) == [("Likes tea", 0.5)]
