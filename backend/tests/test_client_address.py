"""
The limits per client address count an IPv6 address as its /64 network.
"""

import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import auth

GOOD = "a-long-passphrase"


def address_of(host):
    return auth.client_address(SimpleNamespace(client=SimpleNamespace(host=host, port=50000)))


@pytest.mark.parametrize(
    ("host", "counted"),
    [
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::/64"),
        ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
        ("2001:DB8:1:2:0:0:0:1", "2001:db8:1:2::/64"),
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
        ("fe80::1%eth0", "fe80::/64"),
        ("::ffff:203.0.113.5", "203.0.113.5"),
        ("203.0.113.5", "203.0.113.5"),
        ("testclient", "testclient"),
    ],
)
def test_an_ipv6_address_counts_as_its_64_network(host, counted):
    assert address_of(host) == counted


def test_no_client_counts_as_unknown():
    assert auth.client_address(SimpleNamespace(client=None)) == "unknown"


def test_logins_from_one_64_network_share_its_five_attempts_a_minute(client):
    app = sys.modules["app"].app
    body = {"email": "nobody@example.com", "password": GOOD}
    hosts = [f"2001:db8:1:2::{n:x}" for n in range(1, 6)]
    for host in hosts:
        assert TestClient(app, client=(host, 50000)).post("/api/auth/login", json=body).status_code == 401
    assert TestClient(app, client=("2001:db8:1:2:ffff::1", 50000)).post("/api/auth/login", json=body).status_code == 429
    assert TestClient(app, client=("2001:db8:1:3::1", 50000)).post("/api/auth/login", json=body).status_code == 401
