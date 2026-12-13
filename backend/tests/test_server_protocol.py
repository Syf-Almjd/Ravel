"""
The server's HTTP protocol (server_protocol.py) on each of uvicorn's HTTP implementations, driven through a transport
of the test's own: it relies on uvicorn's internals, so a uvicorn release that changes them fails here, naming them.
"""

import asyncio

import pytest
import server_protocol
import uvicorn
from uvicorn.config import Config
from uvicorn.protocols.http.h11_impl import H11Protocol
from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol
from uvicorn.server import ServerState

IMPLEMENTATIONS = [H11Protocol, HttpToolsProtocol]
REQUEST = b"GET / HTTP/1.1\r\nHost: test\r\n\r\n"
SECONDS = 0.2  # HEADER_SECONDS in these tests


class Transport(asyncio.Transport):
    def __init__(self):
        super().__init__()
        self.written = b""
        self.closed = False

    def get_extra_info(self, name, default=None):
        return {"sockname": ("127.0.0.1", 8000), "peername": ("127.0.0.1", 50000)}.get(name, default)

    def write(self, data):
        self.written += data

    def is_closing(self):
        return self.closed

    def close(self):
        self.closed = True

    def pause_reading(self):
        pass

    def resume_reading(self):
        pass

    def set_protocol(self, protocol):
        pass


def answering_after(seconds: float):
    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        await asyncio.sleep(seconds)
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
        await send({"type": "http.response.body", "body": b"ok"})

    return app


def connect(implementation, app):
    """A connection to the server's protocol on this implementation. Returns the protocol and its transport."""
    config = Config(app=app, log_level="warning", lifespan="off")
    config.load()
    protocol = type("Protocol", (server_protocol.ClosesIdleConnections, implementation), {})(
        config=config, server_state=ServerState(), app_state={}
    )
    transport = Transport()
    protocol.connection_made(transport)
    return protocol, transport


@pytest.fixture(autouse=True)
def short_header_timeout(monkeypatch):
    monkeypatch.setattr(server_protocol, "HEADER_SECONDS", SECONDS)
    monkeypatch.setattr(server_protocol, "_open", {})


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_uvicorn_still_has_what_the_protocol_relies_on(implementation):
    async def run():
        protocol, _ = connect(implementation, answering_after(0))
        missing = [name for name in ("cycle", "loop", "transport", "on_response_complete") if not hasattr(protocol, name)]
        assert not missing, f"uvicorn {uvicorn.__version__} {implementation.__name__} has no {', '.join(missing)}"
        protocol.data_received(REQUEST)
        await asyncio.sleep(0.05)
        assert hasattr(protocol.cycle, "response_complete"), (
            f"uvicorn {uvicorn.__version__} {implementation.__name__}: a request's cycle has no response_complete"
        )
        assert protocol.cycle.response_complete is True

    asyncio.run(run())


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_a_connection_that_sends_no_request_is_closed(implementation):
    async def run():
        _, transport = connect(implementation, answering_after(0))
        await asyncio.sleep(SECONDS / 2)
        assert not transport.closed
        await asyncio.sleep(SECONDS)
        assert transport.closed

    asyncio.run(run())


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_a_request_answered_after_the_header_timeout_is_answered(implementation):
    async def run():
        protocol, transport = connect(implementation, answering_after(3 * SECONDS))
        protocol.data_received(REQUEST)
        await asyncio.sleep(2 * SECONDS)
        assert not transport.closed
        await asyncio.sleep(2 * SECONDS)
        assert transport.written.startswith(b"HTTP/1.1 200 OK") and transport.written.endswith(b"ok")

    asyncio.run(run())


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_a_connection_waiting_after_an_answer_is_closed(implementation):
    async def run():
        protocol, transport = connect(implementation, answering_after(0))
        await asyncio.sleep(SECONDS / 2)
        protocol.data_received(REQUEST)
        await asyncio.sleep(SECONDS * 0.75)  # The first timer has passed, the request answered since
        assert transport.written.endswith(b"ok") and not transport.closed
        protocol.data_received(b"GET / HTTP/1.1\r\n")  # Part of another request's headers, then nothing more
        await asyncio.sleep(SECONDS)
        assert transport.closed

    asyncio.run(run())


def test_the_cap_keeps_handles_below_the_open_files_limit(monkeypatch):
    import resource

    for soft, cap in ((65536, 65024), (1024, 512), (256, 128)):
        monkeypatch.setattr(resource, "getrlimit", lambda _, soft=soft: (soft, resource.RLIM_INFINITY))
        assert server_protocol.connection_cap() == cap
    monkeypatch.setattr(resource, "getrlimit", lambda _: (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    assert server_protocol.connection_cap() is None


@pytest.mark.parametrize("implementation", IMPLEMENTATIONS)
def test_at_the_cap_a_new_connection_closes_the_oldest_on_which_no_request_is_being_answered(
    implementation, monkeypatch
):
    monkeypatch.setattr(server_protocol, "MAX_CONNECTIONS", 3)

    async def run():
        app = answering_after(1)
        busy, busy_transport = connect(implementation, app)
        busy.data_received(REQUEST)  # Being answered
        _, idle_transport = connect(implementation, app)
        _, newer_transport = connect(implementation, app)
        _, newest_transport = connect(implementation, app)
        assert (busy_transport.closed, idle_transport.closed, newer_transport.closed) == (False, True, False)
        assert not newest_transport.closed
        newer, _ = list(server_protocol._open)[1:]  # The busy connection, then the two newest
        newer.data_received(REQUEST)
        list(server_protocol._open)[2].data_received(REQUEST)
        _, refused_transport = connect(implementation, app)  # Every open connection has a request being answered
        assert refused_transport.closed
        assert len(server_protocol._open) == 3

    asyncio.run(run())
