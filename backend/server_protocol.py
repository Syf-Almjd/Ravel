"""
Ravel — the HTTP protocol the server is run with (`uvicorn app:app --http server_protocol:Protocol`).

uvicorn's own protocol, which also:
- closes a connection that has not sent a whole request's headers within HEADER_SECONDS of opening, or of its last
  answer, so that a connection that sends nothing, or its headers a little at a time, holds no file handle for long;
- keeps at most MAX_CONNECTIONS connections open, below the process's open-files limit, so that the server always has
  handles left to accept a connection and for its own files: at the cap, a new connection closes the oldest one on
  which no request is being answered, or, when a request is being answered on every one, is itself closed.

It uses uvicorn's internals (`cycle`, `cycle.response_complete`, `on_response_complete`, `loop`, `transport`), which
is why requirements.txt keeps uvicorn below its next major release; tests/test_server_protocol.py fails if they change.
"""

from uvicorn.protocols.http.auto import AutoHTTPProtocol

HEADER_SECONDS = 10
FILES_KEPT = 512  # Handles kept for the server's own files and its connections to the database and the model


def connection_cap() -> int | None:
    """The most connections kept open: the open-files limit less FILES_KEPT, or half the limit when that is more.
    None when the process has no limit."""
    try:
        import resource
    except ImportError:  # Windows
        return None
    soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY:
        return None
    return max(soft - FILES_KEPT, soft // 2)


MAX_CONNECTIONS = connection_cap()
_open: dict = {}  # The open connections, oldest first; only the event loop changes it


class ClosesIdleConnections:
    """What Protocol adds to a uvicorn HTTP protocol class."""

    def connection_made(self, transport):
        super().connection_made(transport)
        if MAX_CONNECTIONS is not None and len(_open) >= MAX_CONNECTIONS:
            oldest = next((connection for connection in _open if connection._waiting()), None)
            if oldest is None:
                transport.close()
                return
            oldest._close()
        _open[self] = None
        self._close_without_request()

    def connection_lost(self, exc):
        _open.pop(self, None)
        super().connection_lost(exc)

    def on_response_complete(self):
        super().on_response_complete()
        self._close_without_request()

    def _waiting(self) -> bool:
        """Whether no request is being answered on the connection: none has come, or the last one is answered."""
        return self.cycle is None or self.cycle.response_complete

    def _close(self):
        _open.pop(self, None)
        self.transport.close()

    def _close_without_request(self):
        """In HEADER_SECONDS, close the connection unless a request has come in on it by then."""
        before = self.cycle

        def close():
            if self.cycle is before and self._waiting() and not self.transport.is_closing():
                self._close()

        self.loop.call_later(HEADER_SECONDS, close)


class Protocol(ClosesIdleConnections, AutoHTTPProtocol):
    pass
