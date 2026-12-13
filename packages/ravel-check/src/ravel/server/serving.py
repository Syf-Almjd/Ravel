"""How uvicorn serves the app: the time limits and the bounds on connections that the app itself can't set.

- A connection has RAVEL_HEADER_TIMEOUT seconds to send a request's headers, from when it opens and again from the end
  of each answer; then it is closed. uvicorn has no such limit of its own, and the app only sees a request once its
  headers are complete. (The body has its own limit, RAVEL_BODY_TIMEOUT, kept by the Gate.)
- An idle connection between requests is closed after KEEP_ALIVE seconds.
- One process serves at most RAVEL_MAX_CONNECTIONS open connections; a request on a connection past that is answered
  503 by uvicorn, in plain text.
- A request's headers may be at most MAX_HEADER_BYTES.
- A stopping server (SIGTERM, `docker stop`) answers the checks still queued at once (the Gate's stop), waits
  RAVEL_SHUTDOWN_TIMEOUT seconds for requests still open, then ends them and exits.
- WebSocket upgrades are not served."""

import functools

from uvicorn.protocols.http.h11_impl import H11Protocol

from .gate import STOP_KEY
from .settings import Settings

KEEP_ALIVE = 5
MAX_HEADER_BYTES = 16_384


class HeaderDeadlineProtocol(H11Protocol):
    """uvicorn's HTTP/1.1 protocol, with a deadline for each request's headers."""

    def __init__(self, *args, header_timeout: float, **kwargs):
        super().__init__(*args, **kwargs)
        self.header_timeout = header_timeout
        self._header_timer = None
        self._waiting_after = None  # the request the next one's headers are awaited after (None: the first)

    def connection_made(self, transport) -> None:
        super().connection_made(transport)
        self._arm()

    def on_response_complete(self) -> None:
        self._arm()  # before uvicorn reads a request already waiting on this connection
        super().on_response_complete()

    def shutdown(self) -> None:
        """uvicorn calls this on each open connection as it begins to stop, before it waits for the requests."""
        stop = self.app_state.get(STOP_KEY)  # put there by the Gate at start-up
        if stop is not None:
            stop()
        super().shutdown()

    def connection_lost(self, exc) -> None:
        if self._header_timer is not None:
            self._header_timer.cancel()
            self._header_timer = None
        super().connection_lost(exc)

    def _arm(self) -> None:
        if self._header_timer is not None:
            self._header_timer.cancel()
        self._waiting_after = self.cycle
        self._header_timer = self.loop.call_later(self.header_timeout, self._headers_too_late)

    def _headers_too_late(self) -> None:
        self._header_timer = None
        if self.cycle is self._waiting_after and not self.transport.is_closing():  # else a request has begun since
            self.transport.close()


def uvicorn_options(settings: Settings) -> dict:
    """The keyword arguments for uvicorn.run or uvicorn.Config that carry the settings above."""
    return {
        "http": functools.partial(HeaderDeadlineProtocol, header_timeout=settings.header_timeout),
        "ws": "none",
        "timeout_keep_alive": KEEP_ALIVE,
        # uvicorn refuses a request when the open connections, this one included, reach the limit
        "limit_concurrency": settings.max_connections + 1,
        "h11_max_incomplete_event_size": MAX_HEADER_BYTES,
        "timeout_graceful_shutdown": settings.shutdown_timeout,
        "server_header": False,
        "access_log": False,  # the Gate writes one line per request
    }
