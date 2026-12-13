"""
Pytest configuration and shared fixtures for Ravel LLM Security.
"""

import asyncio
import os
import sys
import tempfile

# Ensure backend directory is in sys.path
BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

# The files the server writes (its database, signing key and policy) go to a directory of the tests' own
os.environ["RAVEL_DATA_DIR"] = tempfile.mkdtemp(prefix="ravel-tests-")

import config

# The tests' data directory stands in for backend/data too, so that files a developer's own server left there don't
# stop the tests' server from starting (config.check_data_dir has tests of its own)
config.DEFAULT_DATA_DIR = config.DATA_DIR

import bcrypt
import httpx
import pytest
from app import app
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
import memory
from database import Base, User, get_db
from middleware import create_jwt

# Use an in-memory SQLite database for isolated fast tests
TEST_DATABASE_URL = "sqlite:///:memory:"

engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(scope="session", autouse=True)
def setup_test_db():
    """Create tables once for the test session."""
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def fresh_rate_limit():
    """Each test starts with no login attempts counted."""
    import middleware

    middleware._rate_limit_store.clear()
    middleware._failed_logins.clear()


@pytest.fixture(autouse=True)
def nothing_blocking_on_the_event_loop(monkeypatch):
    """Fails a test in which a database query or a bcrypt hash ran on the event loop. Route handlers and their
    dependencies do that work in worker threads, so that the server keeps answering while it is done."""
    seen = []

    def check(what):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # A worker thread, or a test's own code: no event loop runs here
        seen.append(what)

    def on_query(connection, cursor, statement, *args):
        check(statement)

    engines = (engine, database.engine)
    for each in engines:
        event.listen(each, "before_cursor_execute", on_query)
    for name in ("checkpw", "hashpw"):
        real = getattr(bcrypt, name)

        def watched(*args, _real=real, _name=name):
            check(f"bcrypt.{_name}")
            return _real(*args)

        monkeypatch.setattr(bcrypt, name, watched)
    yield
    for each in engines:
        event.remove(each, "before_cursor_execute", on_query)
    assert not seen, f"done on the event loop: {seen[:3]}"


STAND_IN_ANSWER = "A reply from the stand-in model."


@pytest.fixture(autouse=True)
def model_stand_in(monkeypatch):
    """No test reaches a real model server: the pipeline's prompts are answered by a stand-in, which knows no other
    path (so the health check finds no model server), and memory extraction finds nothing. A test that needs other
    answers sets its own."""

    def answer(request):
        if request.url.path == "/api/generate":
            return httpx.Response(200, json={"response": STAND_IN_ANSWER})
        return httpx.Response(404)

    monkeypatch.setattr(sys.modules["app"].slm, "client", httpx.AsyncClient(transport=httpx.MockTransport(answer)))

    async def nothing_to_remember(*args, **kwargs):
        return []

    monkeypatch.setattr(memory, "extract_memories", nothing_to_remember)


@pytest.fixture(autouse=True)
def fresh_history(monkeypatch):
    """Each test starts with no requests in the history or the telemetry, which the server keeps in memory."""
    monkeypatch.setattr(sys.modules["app"], "request_history", [])
    monkeypatch.setattr(sys.modules["app"], "telemetry_data", [])


@pytest.fixture(autouse=True)
def fresh_health_check():
    """Each test starts with the model server's status not yet asked."""
    sys.modules["app"]._health.update(checked=float("-inf"), ok=False)


@pytest.fixture
def db_session():
    """Yield a fresh transactional database session for each test."""
    connection = engine.connect()
    transaction = connection.begin()
    session = TestingSessionLocal(bind=connection)

    yield session

    session.close()
    transaction.rollback()
    connection.close()


class KeptSession:
    """The test's session, left open when the code that uses it closes it."""

    def __init__(self, session):
        self.session = session

    def __getattr__(self, name):
        return (lambda: None) if name == "close" else getattr(self.session, name)


@pytest.fixture
def client(db_session, monkeypatch):
    """FastAPI TestClient whose requests use the test's database session: through get_db, and, once the server has
    started, through database.in_session."""
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        monkeypatch.setattr(database, "SessionLocal", lambda: KeptSession(db_session))
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def admin_user(db_session):
    """Create an admin user and return (user, auth_headers)."""
    user = User(
        id="test-admin-id",
        email="admin@example.com",
        password_hash="$2b$12$e80y9m8L88Q4e7lqD6097e3gH.55vBfX2kC0eC5jQ6k8yE5yZq8yG",
        display_name="Admin User",
        role="admin",
        avatar_initials="AU",
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()

    token, jti, exp = create_jwt(user.id, user.role)
    session = database.Session(token_jti=jti, user_id=user.id, expires_at=exp)
    db_session.add(session)
    db_session.commit()

    headers = {"Authorization": f"Bearer {token}"}
    return user, headers


@pytest.fixture
def regular_user(db_session):
    """Create a regular user and return (user, auth_headers)."""
    user = User(
        id="test-user-id",
        email="user@example.com",
        password_hash="$2b$12$e80y9m8L88Q4e7lqD6097e3gH.55vBfX2kC0eC5jQ6k8yE5yZq8yG",
        display_name="Standard User",
        role="user",
        avatar_initials="SU",
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()

    token, jti, exp = create_jwt(user.id, user.role)
    session = database.Session(token_jti=jti, user_id=user.id, expires_at=exp)
    db_session.add(session)
    db_session.commit()

    headers = {"Authorization": f"Bearer {token}"}
    return user, headers
