"""
Failed logins on an account make the next attempt wait, without letting failures from elsewhere keep the owner out.
"""

import pytest
from fastapi import HTTPException

import auth
import middleware

GOOD = "a-long-passphrase"
OWNER = "owner@example.com"
STRANGERS = [f"203.0.113.{n}" for n in range(1, 30)]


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
    """Sets the client address the next logins come from."""
    current = ["198.51.100.1"]
    monkeypatch.setattr(auth, "client_address", lambda request: current[0])
    return lambda address: current.__setitem__(0, address)


def login(client, email=OWNER, password="wrong-password"):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def fail_from(client, from_address, addresses, email=OWNER):
    for address in addresses:
        from_address(address)
        assert login(client, email).status_code == 401


def test_failed_logins_from_elsewhere_do_not_keep_the_owner_out(client, owner, from_address):
    from_address(STRANGERS[0])
    assert [login(client).status_code for _ in range(5)] == [401] * 5
    fail_from(client, from_address, STRANGERS[1:15])
    from_address("192.0.2.1")
    assert login(client, password=GOOD).status_code == 200


def test_after_five_failures_an_address_that_failed_waits_and_its_password_is_not_checked(
    client, owner, from_address, clock, monkeypatch
):
    fail_from(client, from_address, STRANGERS[:5])
    checked = []
    real = auth._verify_password
    monkeypatch.setattr(auth, "_verify_password", lambda password, hashed: checked.append(1) or real(password, hashed))
    from_address(STRANGERS[0])
    resp = login(client, password=GOOD)
    assert resp.status_code == 429
    assert resp.headers["Retry-After"] == "1"
    assert resp.json()["detail"] == "Too many failed logins on this account. Try again in 1 second."
    assert checked == []
    clock[0] += 1
    assert login(client, password=GOOD).status_code == 200


def test_four_failures_mean_no_wait(clock):
    for _ in range(4):
        middleware.record_failed_login(OWNER, STRANGERS[0])
    middleware.check_login_wait(OWNER, STRANGERS[0])


@pytest.mark.parametrize(("failures", "wait"), [(5, 1), (6, 2), (7, 4), (12, 128), (13, 256), (14, 300), (40, 300)])
def test_the_wait_doubles_with_each_failure_up_to_five_minutes(clock, failures, wait):
    for _ in range(failures):
        middleware.record_failed_login(OWNER, STRANGERS[0])
    clock[0] += wait - 0.5
    with pytest.raises(HTTPException) as refused:
        middleware.check_login_wait(OWNER, STRANGERS[0])
    assert refused.value.status_code == 429
    assert refused.value.headers == {"Retry-After": "1"}
    clock[0] += 0.5
    middleware.check_login_wait(OWNER, STRANGERS[0])


def test_under_a_high_volume_attack_every_address_waits(client, owner, from_address, clock):
    fail_from(client, from_address, STRANGERS[:19])
    from_address("192.0.2.1")
    assert login(client).status_code == 401  # the 20th failure, from an address that had not failed
    from_address("192.0.2.2")
    resp = login(client, password=GOOD)
    assert (resp.status_code, resp.headers["Retry-After"]) == (429, "300")
    clock[0] += 300
    assert login(client, password=GOOD).status_code == 200


def test_failed_logins_are_forgotten_after_fifteen_minutes(clock):
    for _ in range(14):
        middleware.record_failed_login(OWNER, STRANGERS[0])
    clock[0] += 899
    middleware.record_failed_login(OWNER, STRANGERS[0])
    with pytest.raises(HTTPException):
        middleware.check_login_wait(OWNER, STRANGERS[0])
    clock[0] += 1  # the first 14 are now 15 minutes old: one failure is left, which means no wait
    middleware.check_login_wait(OWNER, STRANGERS[0])


def test_an_address_whose_failure_is_fifteen_minutes_old_does_not_wait(clock):
    middleware.record_failed_login(OWNER, STRANGERS[0])
    clock[0] += 900
    for address in STRANGERS[1:6]:
        middleware.record_failed_login(OWNER, address)
    middleware.check_login_wait(OWNER, STRANGERS[0])
    with pytest.raises(HTTPException):
        middleware.check_login_wait(OWNER, STRANGERS[1])


def test_an_unknown_email_is_answered_like_a_known_one(client, owner, from_address):
    answers = []
    for email in (OWNER, "nobody@example.com"):
        fail_from(client, from_address, STRANGERS[:5], email)
        from_address(STRANGERS[0])
        resp = login(client, email)
        answers.append((resp.status_code, resp.json(), resp.headers.get("Retry-After")))
    assert answers[0] == answers[1]
    assert answers[0][0] == 429


def test_the_failures_of_accounts_not_tried_for_fifteen_minutes_are_dropped(clock, monkeypatch):
    monkeypatch.setattr(middleware, "RATE_LIMIT_KEYS", 10)
    for n in range(5):
        middleware.record_failed_login(f"old{n}@example.com", "x")
    clock[0] += 450
    middleware.record_failed_login("recent@example.com", "x")
    assert len(middleware._failed_logins) == 12
    clock[0] += 450
    middleware.record_failed_login("new@example.com", "y")
    new, recent = middleware._account_key("new@example.com"), middleware._account_key("recent@example.com")
    assert sorted(middleware._failed_logins) == sorted([new, f"{new}|y", recent, f"{recent}|x"])


def long_email(length):
    return "a" * (length - len("@example.com")) + "@example.com"


@pytest.mark.parametrize("path", ["/api/auth/login", "/api/auth/register"])
def test_an_email_over_254_characters_is_refused_before_anything_else(client, path):
    body = {"email": long_email(255), "password": GOOD, "display_name": "New User"}
    resp = client.post(path, json=body)
    assert resp.status_code == 422
    assert middleware._rate_limit_store == {} and middleware._failed_logins == {}
    assert client.post(path, json=body | {"email": long_email(254)}).status_code != 422


def test_the_failure_store_keeps_a_hash_of_the_email_never_the_email(client, from_address):
    email = long_email(254)
    from_address(STRANGERS[0])
    assert login(client, email).status_code == 401
    keys = list(middleware._failed_logins)
    assert len(keys) == 2 and not any(email in key or "aaaa" in key for key in keys)
    assert {len(key.split("|")[0]) for key in keys} == {len("account:") + 64}


def test_every_spelling_of_an_email_counts_on_the_same_account(client, owner, from_address):
    spellings = ["Owner@Example.com", " owner@example.com", "OWNER@EXAMPLE.COM ", "owner@example.com", "\towner@Example.Com\n"]
    for address, email in zip(STRANGERS[:5], spellings, strict=True):
        from_address(address)
        assert login(client, email).status_code == 401
    from_address(STRANGERS[0])
    assert login(client, " OWNER@example.com ", GOOD).status_code == 429


def test_the_wait_check_and_the_failure_record_read_the_email_the_same_way(clock):
    for address in STRANGERS[:5]:
        middleware.record_failed_login("  Owner@Example.COM ", address)
    with pytest.raises(HTTPException):
        middleware.check_login_wait("owner@example.com", STRANGERS[0])
    with pytest.raises(HTTPException):
        middleware.check_login_wait(" OWNER@example.com\t", STRANGERS[0])


def change_password(client, headers, current):
    body = {"current_password": current, "new_password": "another-passphrase"}
    return client.put("/api/auth/me", json=body, headers=headers)


@pytest.fixture
def account(client):
    body = {"email": "new@example.com", "password": GOOD, "display_name": "New User"}
    return {"Authorization": f"Bearer {client.post('/api/auth/register', json=body).json()['token']}"}


def test_the_current_password_can_be_tried_five_times_a_minute_from_one_address(client, account, from_address):
    from_address(STRANGERS[0])
    assert [change_password(client, account, "wrong-password").status_code for _ in range(5)] == [400] * 5
    resp = change_password(client, account, GOOD)
    assert (resp.status_code, resp.json()["detail"]) == (429, middleware.LOGIN_LIMITED)


def test_failed_current_password_checks_make_the_account_wait_like_failed_logins(client, account, from_address, clock):
    for address in STRANGERS[:5]:
        from_address(address)
        assert change_password(client, account, "wrong-password").status_code == 400
    from_address(STRANGERS[0])
    resp = change_password(client, account, GOOD)
    assert (resp.status_code, resp.headers["Retry-After"]) == (429, "1")
    assert login(client, "new@example.com", GOOD).status_code == 429
    clock[0] += 1
    assert change_password(client, account, GOOD).status_code == 200
