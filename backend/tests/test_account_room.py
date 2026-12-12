"""
An account's limits on conversations and memories hold on every path that adds one, when worker threads add them at
the same time: a chat that starts a conversation, an import, and the memories taken from a chat. Each account has a
lock of its own, so one account's work does not hold up another's.
"""

import sys
import threading

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import database

ROOM = 5
THREADS = 15
USER = "room-user"


@pytest.fixture
def app_module():
    return sys.modules["app"]


@pytest.fixture
def file_db(tmp_path, monkeypatch):
    """A database in a file, which several threads can write to, with the account's limits both set to 5."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'ravel.db'}", connect_args={"check_same_thread": False}, pool_size=THREADS + 5
    )
    database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    with sessions() as db:
        db.add(database.User(id=USER, email="room@example.com", password_hash="x", display_name="Room"))
        for key in ("max_conversations_per_user", "max_memories_per_user"):
            db.add(database.SystemSetting(key=key, value=str(ROOM)))
        db.commit()
    yield sessions
    engine.dispose()


@pytest.fixture(autouse=True)
def quick_thread_switches():
    """Threads take turns far more often than usual, so that work done together interleaves."""
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(interval)


def together(work):
    """Run work(n) in THREADS threads that start at the same moment. Returns what each returned or raised."""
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


def count(sessions, table):
    with sessions() as db:
        return db.query(table).filter_by(user_id=USER).count()


def test_chats_that_each_start_a_conversation_together_start_no_more_than_the_limit(app_module, file_db):
    with file_db() as db:
        user = db.get(database.User, USER)

    def chat(n):
        request = app_module.ChatRequest(prompt="Hello", conversation_id=f"conv_room_{n}")
        return app_module.with_session(app_module.start_chat_turn, request, user)

    results = together(chat)
    refused = [r for r in results if isinstance(r, HTTPException)]
    assert len(refused) == THREADS - ROOM and {r.status_code for r in refused} == {403}
    assert count(file_db, database.Conversation) == ROOM


def test_imports_made_together_keep_no_more_than_the_limit(app_module, file_db):
    def import_three(n):
        markdown = "### Facts\n" + "".join(f"- Fact {n}-{k}\n" for k in range(3))
        return app_module.with_session(app_module.import_memories_file, USER, markdown)

    results = together(import_three)
    assert sum(results) == ROOM
    assert count(file_db, database.Memory) == ROOM


def test_memories_taken_from_chats_together_keep_no_more_than_the_limit(app_module, file_db):
    def save_three(n):
        extracted = [{"type": "fact", "content": f"Works on project {n}-{k}"} for k in range(3)]
        app_module.with_session(app_module.save_memories_from_chat, USER, extracted, None, None)

    assert together(save_three) == [None] * THREADS
    assert count(file_db, database.Memory) == ROOM


def test_each_account_has_a_lock_of_its_own(app_module):
    entered = {}

    def enter(account):
        with app_module.account_room(account):
            entered[account] = True

    with app_module.account_room("account-a"):
        other = threading.Thread(target=enter, args=("account-b",))
        same = threading.Thread(target=enter, args=("account-a",))
        other.start()
        same.start()
        other.join(timeout=5)
        same.join(timeout=0.2)
        assert entered == {"account-b": True}  # Another account goes ahead; the same account waits
    same.join(timeout=5)
    assert entered == {"account-b": True, "account-a": True}
    assert app_module._room_locks == {}
