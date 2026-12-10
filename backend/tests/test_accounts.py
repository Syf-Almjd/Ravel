"""
Accounts: who becomes an admin, what a password must be, and how often a login may be tried.
"""

import sys

import pytest
from fastapi import HTTPException

import auth
import database
import middleware
from database import User

GOOD = "a-long-passphrase"


def register(client, email="new@example.com", password=GOOD):
    return client.post("/api/auth/register", json={"email": email, "password": password, "display_name": "New User"})


def test_registering_never_makes_an_admin_not_even_for_the_first_account(client):
    resp = register(client)
    assert resp.status_code == 200
    assert resp.json()["user"]["role"] == "user"
    assert middleware.decode_jwt(resp.json()["token"])["role"] == "user"


def test_the_admin_account_is_made_from_the_deployment_settings(db_session):
    assert auth.ensure_admin(db_session, "Owner@Example.com ", GOOD) is True
    admin = db_session.query(User).filter_by(email="owner@example.com").one()
    assert admin.role == "admin"
    assert admin.is_active
    assert auth._verify_password(GOOD, admin.password_hash)


def test_the_admin_can_log_in_with_the_deployment_password(client, db_session):
    auth.ensure_admin(db_session, "owner@example.com", GOOD)
    resp = client.post("/api/auth/login", json={"email": "owner@example.com", "password": GOOD})
    assert resp.status_code == 200
    assert resp.json()["user"]["role"] == "admin"


def warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]


def test_an_existing_account_that_is_not_an_admin_is_left_as_it_is_with_a_warning(db_session, regular_user, admin_user, caplog):
    user, _ = regular_user
    before = user.password_hash
    assert auth.ensure_admin(db_session, user.email, GOOD) is False
    db_session.refresh(user)
    assert (user.role, user.password_hash) == ("user", before)
    assert any("RAVEL_ADMIN_EMAIL names an existing account that is not an admin" in w for w in warnings(caplog))


def test_an_existing_admin_account_is_left_as_it_is_without_a_warning(db_session, admin_user, caplog):
    admin, _ = admin_user
    assert auth.ensure_admin(db_session, admin.email, GOOD) is False
    assert warnings(caplog) == []


def test_an_admin_email_taken_by_an_account_that_is_not_an_admin_stops_the_server_when_there_is_no_admin(db_session, regular_user):
    user, _ = regular_user
    with pytest.raises(ValueError, match="RAVEL_ADMIN_EMAIL names an account that is not an admin, and there is no admin"):
        auth.ensure_admin(db_session, user.email, GOOD)
    db_session.refresh(user)
    assert user.role == "user"


@pytest.mark.parametrize(("email", "password"), [(None, None), ("", "")])
def test_without_the_admin_settings_no_admin_is_made(db_session, email, password):
    assert auth.ensure_admin(db_session, email, password) is False
    assert db_session.query(User).count() == 0


@pytest.mark.parametrize(
    ("email", "password", "missing"),
    [("owner@example.com", None, "RAVEL_ADMIN_PASSWORD"), ("owner@example.com", "", "RAVEL_ADMIN_PASSWORD"),
     (None, GOOD, "RAVEL_ADMIN_EMAIL"), ("", GOOD, "RAVEL_ADMIN_EMAIL")],
)
def test_one_admin_setting_without_the_other_stops_the_server(db_session, email, password, missing):
    with pytest.raises(ValueError, match=f"{missing} is not set"):
        auth.ensure_admin(db_session, email, password)
    assert db_session.query(User).count() == 0


@pytest.mark.parametrize(("email", "password"), [("owner@example.com", "short"), ("not-an-email", GOOD)])
def test_an_admin_setting_that_would_not_pass_registration_stops_the_server(db_session, email, password):
    with pytest.raises(ValueError, match="RAVEL_ADMIN"):
        auth.ensure_admin(db_session, email, password)
    assert db_session.query(User).count() == 0


def start(db_session, monkeypatch, **settings):
    """Start the server, with the test's database session and these admin settings."""
    from fastapi.testclient import TestClient

    class Kept:
        """The test's session, left open when the startup code closes it."""
        def __getattr__(self, name):
            return (lambda: None) if name == "close" else getattr(db_session, name)

    monkeypatch.setattr(database, "SessionLocal", Kept)
    monkeypatch.setattr(database, "init_db", lambda: None)
    for name in ("RAVEL_ADMIN_EMAIL", "RAVEL_ADMIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with TestClient(sys.modules["app"].app):
        pass


def test_the_server_makes_the_admin_when_it_starts(db_session, monkeypatch):
    start(db_session, monkeypatch, RAVEL_ADMIN_EMAIL="owner@example.com", RAVEL_ADMIN_PASSWORD=GOOD)
    assert db_session.query(User).filter_by(email="owner@example.com").one().role == "admin"


def test_the_server_warns_when_it_starts_without_the_admin_settings(db_session, monkeypatch, caplog):
    start(db_session, monkeypatch)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("RAVEL_ADMIN_EMAIL and RAVEL_ADMIN_PASSWORD are not set" in w for w in warnings), warnings
    assert db_session.query(User).count() == 0


@pytest.mark.parametrize(("name", "missing"), [("RAVEL_ADMIN_EMAIL", "RAVEL_ADMIN_PASSWORD"), ("RAVEL_ADMIN_PASSWORD", "RAVEL_ADMIN_EMAIL")])
def test_the_server_does_not_start_with_one_admin_setting(db_session, monkeypatch, name, missing):
    value = "owner@example.com" if name == "RAVEL_ADMIN_EMAIL" else GOOD
    with pytest.raises(ValueError, match=f"{missing} is not set"):
        start(db_session, monkeypatch, **{name: value})
    assert db_session.query(User).count() == 0


def test_the_server_does_not_start_when_someone_else_registered_the_admin_email_first(db_session, regular_user, monkeypatch):
    user, _ = regular_user
    with pytest.raises(ValueError, match="RAVEL_ADMIN_EMAIL"):
        start(db_session, monkeypatch, RAVEL_ADMIN_EMAIL=user.email, RAVEL_ADMIN_PASSWORD=GOOD)
    assert db_session.query(User).filter_by(role="admin").count() == 0


@pytest.mark.parametrize("password", ["", "1234567", "é" * 37, "p" * 73])
def test_a_password_under_8_characters_or_over_72_bytes_is_refused(client, password):
    assert register(client, password=password).status_code == 400
    assert auth._validate_password(password)[0] is False


@pytest.mark.parametrize("password", ["12345678", "p" * 72, "é" * 36])
def test_a_password_of_8_characters_to_72_bytes_is_accepted(client, password):
    assert register(client, password=password).status_code == 200


def test_a_new_password_must_meet_the_same_rule(client, db_session):
    token = register(client).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    change = {"current_password": GOOD, "new_password": "1234567"}
    assert client.put("/api/auth/me", json=change, headers=headers).status_code == 400
    change["new_password"] = "another-passphrase"
    assert client.put("/api/auth/me", json=change, headers=headers).status_code == 200


@pytest.mark.parametrize("password", ["p" * 73, "é" * 37, GOOD + "x" * 72])
def test_a_login_with_a_password_over_72_bytes_is_refused_like_a_wrong_one(client, password):
    register(client)
    for email in ("new@example.com", "nobody@example.com"):
        resp = client.post("/api/auth/login", json={"email": email, "password": password})
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Invalid email or password"


def test_a_current_password_over_72_bytes_is_refused_like_a_wrong_one(client):
    headers = {"Authorization": f"Bearer {register(client).json()['token']}"}
    change = {"current_password": GOOD + "x" * 72, "new_password": "another-passphrase"}
    resp = client.put("/api/auth/me", json=change, headers=headers)
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Current password is incorrect"


def test_a_password_over_72_bytes_never_matches_and_never_raises():
    hashed = auth._hash_password("p" * 72)
    assert auth._verify_password("p" * 72, hashed) is True
    assert auth._verify_password("p" * 73, hashed) is False


def test_an_unknown_email_costs_one_password_check_like_a_known_one(client, regular_user, monkeypatch):
    checks = []
    real = auth._verify_password

    def counted(password, hashed):
        checks.append(hashed)
        return real(password, hashed)

    monkeypatch.setattr(auth, "_verify_password", counted)
    assert client.post("/api/auth/login", json={"email": "nobody@example.com", "password": GOOD}).status_code == 401
    assert len(checks) == 1
    assert client.post("/api/auth/login", json={"email": "user@example.com", "password": GOOD}).status_code == 401
    assert len(checks) == 2


def login(client, email, password="wrong-password"):
    return client.post("/api/auth/login", json={"email": email, "password": password}).status_code


def test_one_address_can_try_five_logins_a_minute_across_accounts(client):
    assert [login(client, f"user{n}@example.com") for n in range(5)] == [401] * 5
    assert login(client, "user5@example.com") == 429


def test_the_limit_lifts_when_the_minute_has_passed(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(middleware.time, "time", lambda: now[0])
    for _ in range(5):
        middleware.check_rate_limit("key")
    with pytest.raises(HTTPException) as refused:
        middleware.check_rate_limit("key")
    assert refused.value.status_code == 429
    now[0] += 59.9
    with pytest.raises(HTTPException):
        middleware.check_rate_limit("key")
    now[0] += 0.2
    middleware.check_rate_limit("key")


def test_the_limiter_forgets_keys_whose_minute_has_passed(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(middleware.time, "time", lambda: now[0])
    monkeypatch.setattr(middleware, "RATE_LIMIT_KEYS", 100)
    for n in range(100):
        middleware.check_rate_limit(f"old-{n}")
    now[0] += 30
    middleware.check_rate_limit("recent")
    assert len(middleware._rate_limit_store) == 101
    now[0] += 31
    middleware.check_rate_limit("new")
    assert sorted(middleware._rate_limit_store) == ["new", "recent"]


def test_a_password_change_ends_every_other_session_of_the_account_and_keeps_this_one(client, regular_user):
    _, other_account = regular_user
    this = {"Authorization": f"Bearer {register(client).json()['token']}"}
    others = [
        {"Authorization": f"Bearer {client.post('/api/auth/login', json={'email': 'new@example.com', 'password': GOOD}).json()['token']}"}
        for _ in range(2)
    ]
    change = {"current_password": GOOD, "new_password": "another-passphrase"}
    assert client.put("/api/auth/me", json=change, headers=this).status_code == 200
    assert client.get("/api/auth/me", headers=this).status_code == 200
    assert [client.get("/api/auth/me", headers=h).status_code for h in others] == [401, 401]
    assert client.get("/api/auth/me", headers=other_account).status_code == 200
    login = {"email": "new@example.com", "password": "another-passphrase"}
    assert client.post("/api/auth/login", json=login).status_code == 200


def test_a_profile_change_without_a_new_password_keeps_every_session(client):
    this = {"Authorization": f"Bearer {register(client).json()['token']}"}
    login = {"email": "new@example.com", "password": GOOD}
    other = {"Authorization": f"Bearer {client.post('/api/auth/login', json=login).json()['token']}"}
    assert client.put("/api/auth/me", json={"display_name": "Renamed"}, headers=this).status_code == 200
    assert client.get("/api/auth/me", headers=other).status_code == 200


def test_registering_counts_toward_the_same_five_attempts_a_minute_as_logging_in(client, regular_user):
    """As the README says beside the answer for an email that already has an account (409)."""
    assert [login(client, f"user{n}@example.com") for n in range(3)] == [401] * 3
    assert [register(client, email=e).status_code for e in ("user@example.com", "new@example.com")] == [409, 200]
    assert register(client, email="third@example.com").status_code == 429
