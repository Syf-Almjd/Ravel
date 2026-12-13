"""
Route handlers run in worker threads, so the login limits are used by many threads at once. Their stores stay whole,
and attempts that start together are counted as if they came one after another.
"""

import threading
import time

import pytest
from fastapi import HTTPException

import middleware

THREADS = 40
OWNER = "owner@example.com"


def together(work):
    """Run work(n) in 40 threads that start at the same moment. Returns what each returned, or the exception it raised."""
    start, results = threading.Barrier(THREADS), [None] * THREADS

    def run(n):
        start.wait()
        try:
            results[n] = work(n)
        except Exception as error:
            results[n] = error

    threads = [threading.Thread(target=run, args=(n,)) for n in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_the_stores_stay_whole_when_many_threads_use_them_past_their_key_mark():
    """Past RATE_LIMIT_KEYS keys, each use of a store looks for old keys to drop while the other threads add theirs."""
    now = time.time()
    for store in (middleware._rate_limit_store, middleware._failed_logins):
        store.update({f"recent-{n}": [now] for n in range(middleware.RATE_LIMIT_KEYS)})

    def work(n):
        for attempt in range(100):
            middleware.check_rate_limit(f"address-{n}-{attempt}")
            middleware.record_failed_login(OWNER, f"address-{n}")

    assert together(work) == [None] * THREADS
    assert len(middleware._rate_limit_store) == middleware.RATE_LIMIT_KEYS + THREADS * 100
    assert len(middleware._failed_logins[middleware._account_key(OWNER)]) == THREADS * 100


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(middleware.time, "time", lambda: now[0])
    return now


def attempt(n):
    """An attempt on the owner's account from address n whose password turns out wrong."""
    middleware.start_login_attempt(OWNER, f"10.0.0.{n}")
    return "checked"


def test_attempts_started_together_are_counted_as_if_they_came_one_after_another(clock):
    results = together(attempt)
    assert results.count("checked") == middleware.LOGIN_ATTACK_FAILURES
    assert all(isinstance(r, HTTPException) and r.status_code == 429 for r in results if r != "checked")


def test_after_the_wait_one_of_the_attempts_started_together_is_checked(clock):
    for n in range(middleware.LOGIN_ATTACK_FAILURES):
        middleware.record_failed_login(OWNER, f"192.0.2.{n}")
    clock[0] += middleware.LOGIN_MAX_WAIT + 1
    assert together(attempt).count("checked") == 1


def test_a_correct_password_takes_its_attempt_back(clock):
    for _ in range(4):
        middleware.record_failed_login(OWNER, "192.0.2.1")
    started = middleware.start_login_attempt(OWNER, "192.0.2.1")
    middleware.login_succeeded(OWNER, "192.0.2.1", started)
    middleware.check_login_wait(OWNER, "192.0.2.1")  # 4 failures: no wait
    middleware.start_login_attempt(OWNER, "192.0.2.2")
    middleware.login_succeeded(OWNER, "192.0.2.2", 1000.0)
    assert f"{middleware._account_key(OWNER)}|192.0.2.2" not in middleware._failed_logins
