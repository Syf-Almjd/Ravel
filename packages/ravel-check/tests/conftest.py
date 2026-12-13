import pytest
from live_server import KEY, Live

# The limits of the shared server are small, so a test can reach each one with little data.
LIMITS = {"RAVEL_MAX_BODY_BYTES": "100000", "RAVEL_MAX_TEXT_BYTES": "20000", "RAVEL_MAX_BATCH": "4"}
HASH_KEY = "test-log-hash-key"


@pytest.fixture(scope="session")
def server():
    """`ravel-security serve` with an API key, on 127.0.0.1, shared by the tests that don't change its settings."""
    live = Live(RAVEL_API_KEY=KEY, RAVEL_HOST="127.0.0.1", RAVEL_LOG_HASH_KEY=HASH_KEY, **LIMITS)
    yield live
    live.stop()
