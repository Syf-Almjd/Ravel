"""
Unit tests for Authentication, JWT, and User management.
"""

from middleware import decode_jwt


def test_register_returns_a_user_and_a_valid_token(client):
    payload = {
        "email": "first@example.com",
        "password": "Password123!",
        "display_name": "First User",
    }
    resp = client.post("/api/auth/register", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["user"]["email"] == "first@example.com"
    assert "token" in data

    # Verify JWT validity
    decoded = decode_jwt(data["token"])
    assert decoded["sub"] == data["user"]["id"]


def test_register_second_user_is_regular(client, admin_user):
    # admin_user already exists, and opens registration
    _, headers = admin_user
    assert client.put("/api/admin/settings", json={"registration_enabled": True}, headers=headers).status_code == 200
    payload = {
        "email": "second@example.com",
        "password": "Password123!",
        "display_name": "Second User",
    }
    resp = client.post("/api/auth/register", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["user"]["role"] == "user"


def test_register_duplicate_email_rejected(client, regular_user):
    user, _ = regular_user
    payload = {
        "email": user.email,
        "password": "Password123!",
        "display_name": "Duplicate",
    }
    resp = client.post("/api/auth/register", json=payload)
    assert resp.status_code == 409


def test_login_invalid_password(client, regular_user):
    user, _ = regular_user
    resp = client.post("/api/auth/login", json={"email": user.email, "password": "WrongPassword"})
    assert resp.status_code == 401


def test_login_nonexistent_email(client):
    resp = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "Password123!"})
    assert resp.status_code == 401


def test_get_current_user_profile(client, regular_user):
    user, headers = regular_user
    resp = client.get("/api/auth/me", headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == user.id
    assert data["email"] == user.email


def test_logout_revokes_token(client, regular_user):
    _, headers = regular_user
    resp_logout = client.post("/api/auth/logout", headers=headers)
    assert resp_logout.status_code == 200

    # Once revoked, /api/auth/me should reject with 401
    resp_me = client.get("/api/auth/me", headers=headers)
    assert resp_me.status_code == 401


def test_logout_answers_a_failure_when_the_session_could_not_be_ended(client, regular_user, db_session, monkeypatch):
    from sqlalchemy.exc import OperationalError

    _, headers = regular_user

    def fail():
        raise OperationalError("UPDATE sessions", {}, Exception("database is locked"))

    with monkeypatch.context() as patch:
        patch.setattr(db_session, "commit", fail)
        resp = client.post("/api/auth/logout", headers=headers)
    assert resp.status_code == 500
    assert resp.json()["detail"] == "Logging out failed: the session could not be ended. Try again."
    assert "locked" not in resp.text


def test_logout_answers_a_failure_when_no_session_was_ended(client, regular_user, monkeypatch):
    import sqlalchemy.orm

    _, headers = regular_user
    monkeypatch.setattr(sqlalchemy.orm.Query, "update", lambda self, values, **kw: 0)
    assert client.post("/api/auth/logout", headers=headers).status_code == 500


def test_logout_ends_only_the_session_it_is_made_in(client):
    body = {"email": "two@example.com", "password": "a-long-passphrase", "display_name": "Two"}
    first = {"Authorization": f"Bearer {client.post('/api/auth/register', json=body).json()['token']}"}
    login = {"email": "two@example.com", "password": "a-long-passphrase"}
    second = {"Authorization": f"Bearer {client.post('/api/auth/login', json=login).json()['token']}"}
    assert client.post("/api/auth/logout", headers=first).status_code == 200
    assert client.get("/api/auth/me", headers=first).status_code == 401
    assert client.get("/api/auth/me", headers=second).status_code == 200
