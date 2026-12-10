"""
The key that signs login tokens: where it comes from, who can read it, and what a token must carry.
"""

import os
import stat
from datetime import UTC, datetime, timedelta

import jwt
import pytest

import database
import middleware


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_a_new_key_file_is_readable_by_its_owner_only(tmp_path):
    path = tmp_path / "data" / ".secret_key"
    old = os.umask(0)
    try:
        secret = middleware.load_or_create_secret(str(path), {})
    finally:
        os.umask(old)
    assert mode(path) == 0o600
    assert path.read_text() == secret
    assert len(secret) == 64


def test_an_existing_key_file_is_kept_and_closed_to_other_users(tmp_path):
    path = tmp_path / ".secret_key"
    path.write_text("k" * 40 + "\n")
    path.chmod(0o644)
    assert middleware.load_or_create_secret(str(path), {}) == "k" * 40
    assert mode(path) == 0o600


def test_the_key_can_be_given_by_the_environment_and_then_no_file_is_written(tmp_path):
    path = tmp_path / ".secret_key"
    assert middleware.load_or_create_secret(str(path), {"RAVEL_JWT_SECRET": "e" * 32}) == "e" * 32
    assert not path.exists()


@pytest.mark.parametrize("content", ["", "\n", "short", "s" * 31])
def test_a_key_file_that_is_empty_or_short_stops_the_server(tmp_path, content):
    path = tmp_path / ".secret_key"
    path.write_text(content)
    with pytest.raises(ValueError, match="at least 32 characters"):
        middleware.load_or_create_secret(str(path), {})


@pytest.mark.parametrize("value", ["", "short", "s" * 31])
def test_a_key_from_the_environment_that_is_empty_or_short_stops_the_server(tmp_path, value):
    with pytest.raises(ValueError, match="at least 32 characters"):
        middleware.load_or_create_secret(str(tmp_path / ".secret_key"), {"RAVEL_JWT_SECRET": value})
    assert not (tmp_path / ".secret_key").exists()


def test_the_error_about_a_short_key_does_not_show_the_key(tmp_path):
    with pytest.raises(ValueError) as error:
        middleware.load_or_create_secret(str(tmp_path / "k"), {"RAVEL_JWT_SECRET": "too-short-value"})
    assert "too-short-value" not in str(error.value)


def signed(claims, key=None, algorithm="HS256"):
    now = datetime.now(UTC)
    full = {"sub": "test-user-id", "jti": "forged", "iat": now, "exp": now + timedelta(hours=1)} | claims
    full = {name: value for name, value in full.items() if value is not None}
    return {"Authorization": "Bearer " + jwt.encode(full, key or middleware.JWT_SECRET, algorithm=algorithm)}


def with_session(db_session, jti="forged", user_id="test-user-id", revoked=False):
    db_session.add(database.Session(token_jti=jti, user_id=user_id, revoked=revoked))
    db_session.commit()


def test_a_token_with_its_session_is_accepted(client, regular_user, db_session):
    with_session(db_session)
    assert client.get("/api/auth/me", headers=signed({})).status_code == 200


def test_a_token_whose_session_is_not_recorded_is_refused(client, regular_user):
    assert client.get("/api/auth/me", headers=signed({})).status_code == 401


def test_a_token_whose_session_belongs_to_another_user_is_refused(client, regular_user, admin_user, db_session):
    with_session(db_session, user_id="test-admin-id")
    assert client.get("/api/auth/me", headers=signed({})).status_code == 401


def test_a_token_whose_session_is_revoked_is_refused(client, regular_user, db_session):
    with_session(db_session, revoked=True)
    assert client.get("/api/auth/me", headers=signed({})).status_code == 401


@pytest.mark.parametrize("missing", ["exp", "jti", "sub"])
def test_a_token_without_an_expiry_an_id_or_a_user_is_refused(client, regular_user, db_session, missing):
    with_session(db_session)
    assert client.get("/api/auth/me", headers=signed({missing: None})).status_code == 401


def test_an_expired_token_is_refused(client, regular_user, db_session):
    with_session(db_session)
    past = datetime.now(UTC) - timedelta(seconds=5)
    assert client.get("/api/auth/me", headers=signed({"exp": past})).status_code == 401


def test_a_token_signed_with_another_key_or_another_algorithm_is_refused(client, regular_user, db_session):
    with_session(db_session)
    assert client.get("/api/auth/me", headers=signed({}, key="another-key-of-enough-length-000000")).status_code == 401
    assert client.get("/api/auth/me", headers=signed({}, algorithm="HS512")).status_code == 401
    unsigned = jwt.encode({"sub": "test-user-id", "jti": "forged"}, None, algorithm="none")
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer " + unsigned}).status_code == 401


def test_the_role_comes_from_the_account_not_from_the_token(client, regular_user, db_session):
    with_session(db_session)
    assert client.get("/api/admin/stats", headers=signed({"role": "admin"})).status_code == 403


def test_a_token_lasts_as_long_as_the_configuration_says(monkeypatch):
    import config

    monkeypatch.setattr(config, "JWT_EXPIRY_HOURS", 2)
    before = datetime.now(UTC)
    _, _, expires = middleware.create_jwt("test-user-id", "user")
    assert timedelta(hours=2) <= expires - before < timedelta(hours=2, seconds=5)
