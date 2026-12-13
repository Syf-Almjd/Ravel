"""
Ravel — the HTTP protocol the server is run with (`uvicorn app:app --http server_protocol:Protocol`).

uvicorn's own protocol, which also closes a connection that has not sent a whole request's headers within
HEADER_SECONDS of opening, or of its last answer. A connection that sends nothing, or its headers a little at a time,
then holds no file handle for long.

It uses uvicorn's internals (`cycle`, `cycle.response_complete`, `on_response_complete`, `loop`, `transport`), which
is why requirements.txt keeps uvicorn below its next major release; tests/test_server_protocol.py fails if they change.
"""

from uvicorn.protocols.http.auto import AutoHTTPProtocol

HEADER_SECONDS = 10


class ClosesIdleConnections:
    """What Protocol adds to a uvicorn HTTP protocol class."""

    def connection_made(self, transport):
        super().connection_made(transport)
        self._close_without_request()

    def on_response_complete(self):
        super().on_response_complete()
        self._close_without_request()

    def _close_without_request(self):
        """In HEADER_SECONDS, close the connection unless a request has come in on it by then."""
        before = self.cycle

        def close():
            waiting = self.cycle is before and (self.cycle is None or self.cycle.response_complete)
            if waiting and not self.transport.is_closing():
                self.transport.close()

        self.loop.call_later(HEADER_SECONDS, close)


class Protocol(ClosesIdleConnections, AutoHTTPProtocol):
    pass
