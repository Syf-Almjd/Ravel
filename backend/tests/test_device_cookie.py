"""
A browser that has logged in to an account before has a signed device cookie for it. When the account has had so many
failed logins that every address waits, that browser waits only from a higher count, or when its own address has failed
on the account; the limits on its address still apply. Logging out clears the cookie, and a new password ends it.
"""

import hashlib
import hmac
import sys

import pytest
from fastapi.testclient import TestClient

import auth
import database
import middleware

GOOD = "a-long-passphrase"
NEW = "another-passphrase"
OWNER = "owner@example.com"
STRANGERS = [f"203.0.113.{n}" for n in range(1, 30)]
YEAR = 365 * 24 * 3600


@pytest.fixture(autouse=True)
def quick_password_check(monkeypatch):
    """bcrypt is slow on purpose; these tests try many passwords, and what they check comes before or after it."""
    monkeypatch.setattr(auth, "_verify_password", lambda password, hashed: password in (GOOD, NEW))


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(middleware.time, "time", lambda: now[0])
    return now


@pytest.fixture
def owner(db_session):
    auth.ensure_admin(db_session, OWNER, GOOD)


@pytest.fixture
def from_address(monkeypatch):
    current = ["198.51.100.1"]
    monkeypatch.setattr(auth, "client_address", lambda request: current[0])
    return lambda address: current.__setitem__(0, address)


def login(client, password="wrong-password", email=OWNER, cookie=None):
    """A login from a browser with the given device cookie, or with none."""
    client.cookies.clear()
    headers = {"Cookie": f"{middleware.DEVICE_COOKIE}={cookie}".encode("latin-1")} if cookie else {}
    return client.post("/api/auth/login", json={"email": email, "password": password}, headers=headers)


def device_cookie(resp):
    return resp.cookies[middleware.DEVICE_COOKIE]


def attack(client, from_address, count=20):
    for address in STRANGERS[:count]:
        from_address(address)
        assert login(client).status_code == 401


def test_a_login_gives_an_httponly_samesite_strict_cookie_sent_only_to_the_auth_routes(client, owner):
    resp = login(client, GOOD)
    header = resp.headers["set-cookie"].lower()
    for part in ("httponly", "samesite=strict", "path=/api/auth", f"max-age={YEAR}"):
        assert part in header.split("; "), header
    assert "secure" not in header.split("; ")
    https = TestClient(sys.modules["app"].app, base_url="https://testserver")
    assert "secure" in login(https, GOOD).headers["set-cookie"].lower().split("; ")


def test_registering_gives_the_cookie_too(client):
    body = {"email": "new@example.com", "password": GOOD, "display_name": "New User"}
    assert middleware.DEVICE_COOKIE in client.post("/api/auth/register", json=body).cookies


def test_under_attack_a_browser_that_logged_in_before_gets_in(client, owner, from_address):
    from_address("192.0.2.9")
    cookie = device_cookie(login(client, GOOD))
    attack(client, from_address)
    from_address("192.0.2.2")
    assert login(client, GOOD).status_code == 429
    assert login(client, GOOD, cookie=cookie).status_code == 200


def test_the_cookie_of_another_account_does_not_count(client, db_session, owner, from_address):
    db_session.add(database.SystemSetting(key="registration_enabled", value="true"))  # The admin has opened it
    db_session.commit()
    body = {"email": "other@example.com", "password": GOOD, "display_name": "Other"}
    from_address("192.0.2.8")
    cookie = device_cookie(client.post("/api/auth/register", json=body))
    attack(client, from_address)
    from_address("192.0.2.2")
    assert login(client, GOOD, cookie=cookie).status_code == 429


def tampered(cookie):
    user_id, issued, mac = cookie.split(".")
    yield f"{user_id}.{int(issued) - 1}.{mac}"
    yield f"{user_id}.{int(issued) + 1}.{mac}"
    yield f"{user_id}.0{issued}.{mac}"
    yield f"{user_id}.{issued}.{mac[:-1]}{'0' if mac[-1] != '0' else '1'}"
    yield f"{user_id}.{issued}.{mac.upper()}"
    yield f"{user_id}.{issued}.{mac[:-1]}é"
    yield f"{user_id}.{issued}"
    yield f"{user_id}.{issued}.{mac}.x"
    yield f"{user_id}.{'9' * 5000}.{mac}"
    yield f"{user_id}.²{issued}.{mac}"
    yield ""


def test_a_cookie_that_was_changed_counts_as_no_cookie(client, owner, from_address):
    from_address("192.0.2.9")
    cookie = device_cookie(login(client, GOOD))
    attack(client, from_address)
    for n, changed in enumerate(tampered(cookie)):
        from_address(f"198.51.100.{n + 10}")  # Each from its own address, which has tried nothing yet
        assert login(client, GOOD, cookie=changed).status_code == 429, changed
    from_address("198.51.100.200")
    assert login(client, GOOD, cookie=cookie).status_code == 200


def test_the_cookie_is_the_account_id_when_it_was_given_and_an_hmac_made_with_the_server_secret(
    client, owner, db_session, clock
):
    """The HMAC is of the account id, when the cookie was given and the account's password hash."""
    cookie = device_cookie(login(client, GOOD))
    user = db_session.query(auth.User).filter_by(email=OWNER).one()
    message = f"ravel-device:{user.id}:1000:{user.password_hash}".encode()
    assert cookie == f"{user.id}.1000.{hmac.new(middleware.JWT_SECRET.encode(), message, hashlib.sha256).hexdigest()}"


def test_a_cookie_a_year_old_does_not_count(client, owner, from_address, clock):
    from_address("192.0.2.9")
    cookie = device_cookie(login(client, GOOD))
    clock[0] += YEAR
    attack(client, from_address)
    from_address("192.0.2.2")
    assert login(client, GOOD, cookie=cookie).status_code == 429
    clock[0] -= 1  # the same cookie, a second younger, counts
    assert login(client, GOOD, cookie=cookie).status_code == 200


def test_with_the_cookie_an_address_that_failed_on_the_account_still_waits(client, owner, from_address):
    from_address("192.0.2.9")
    cookie = device_cookie(login(client, GOOD))
    attack(client, from_address)
    from_address(STRANGERS[0])
    resp = login(client, GOOD, cookie=cookie)
    assert (resp.status_code, resp.headers["Retry-After"]) == (429, "300")


def test_with_the_cookie_an_address_still_has_five_attempts_a_minute(client, owner, from_address):
    from_address("192.0.2.9")
    cookie = device_cookie(login(client, GOOD))
    assert [login(client, cookie=cookie).status_code for _ in range(4)] == [401] * 4
    assert login(client, GOOD, cookie=cookie).status_code == 429


def test_under_attack_the_password_can_be_changed_from_a_browser_that_logged_in_before(client, owner, from_address):
    from_address("192.0.2.9")
    resp = login(client, GOOD)
    cookie, headers = device_cookie(resp), {"Authorization": f"Bearer {resp.json()['token']}"}
    attack(client, from_address)
    from_address("192.0.2.2")
    change = {"current_password": GOOD, "new_password": "another-passphrase"}
    client.cookies.clear()
    assert client.put("/api/auth/me", json=change, headers=headers).status_code == 429
    client.cookies.set(middleware.DEVICE_COOKIE, cookie)
    assert client.put("/api/auth/me", json=change, headers=headers).status_code == 200


def test_a_new_password_ends_the_cookies_given_before_it_and_the_browser_that_set_it_gets_a_new_one(
    client, owner, from_address
):
    from_address("192.0.2.7")
    other_browser = device_cookie(login(client, GOOD))
    from_address("192.0.2.9")
    resp = login(client, GOOD)
    cookie, headers = device_cookie(resp), {"Authorization": f"Bearer {resp.json()['token']}"}
    client.cookies.clear()
    client.cookies.set(middleware.DEVICE_COOKIE, cookie)
    changed = client.put("/api/auth/me", json={"current_password": GOOD, "new_password": NEW}, headers=headers)
    assert changed.status_code == 200
    new_cookie = device_cookie(changed)
    attack(client, from_address)
    for n, old in enumerate((cookie, other_browser)):
        from_address(f"198.51.100.{n + 10}")
        assert login(client, NEW, cookie=old).status_code == 429
    from_address("198.51.100.20")
    assert login(client, NEW, cookie=new_cookie).status_code == 200


def test_a_browser_with_the_cookie_waits_too_from_a_hundred_failed_logins(client, owner, from_address):
    assert middleware.LOGIN_DEVICE_ATTACK_FAILURES == 100
    from_address("192.0.2.9")
    cookie = device_cookie(login(client, GOOD))
    for n in range(middleware.LOGIN_DEVICE_ATTACK_FAILURES - 1):
        middleware.record_failed_login(OWNER, f"10.1.{n // 250}.{n % 250}")
    from_address("198.51.100.10")
    assert login(client, GOOD, cookie=cookie).status_code == 200
    middleware.record_failed_login(OWNER, "10.2.0.1")
    from_address("198.51.100.11")
    assert login(client, GOOD, cookie=cookie).status_code == 429


def test_logging_out_clears_the_cookie(client, owner):
    resp = login(client, GOOD)
    headers = {"Authorization": f"Bearer {resp.json()['token']}"}
    out = client.post("/api/auth/logout", headers=headers)
    assert out.status_code == 200
    header = out.headers["set-cookie"].lower().split("; ")
    assert header[0] == f'{middleware.DEVICE_COOKIE}=""' and "max-age=0" in header and "path=/api/auth" in header
    assert middleware.DEVICE_COOKIE not in client.cookies


def test_changing_only_the_name_gives_no_new_cookie(client, owner):
    resp = login(client, GOOD)
    headers = {"Authorization": f"Bearer {resp.json()['token']}"}
    changed = client.put("/api/auth/me", json={"display_name": "New Name"}, headers=headers)
    assert changed.status_code == 200 and "set-cookie" not in changed.headers
