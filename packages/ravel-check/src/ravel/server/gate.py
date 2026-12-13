"""What every HTTP request passes before the routes: a request id, the API key, the body limits, one log line, and a
JSON answer for any error the routes did not answer themselves.

The key is checked before any of the body is read. A check that would be refused anyway (the server is starting, or
the pool is full) is refused next, also before the body is read. Then the body is read here, before the routes see
it: a body over the limit is answered 413 (it is kept only up to the limit, and the rest is read and dropped, up to
DRAIN_BYTES), and a body that has not all arrived within RAVEL_BODY_TIMEOUT seconds is answered 408. Both close the
connection.

When the server stops, it calls `stop` (the pool's: the checks still queued are answered at once), through the
lifespan state that uvicorn hands each connection. A request it is still waiting for when RAVEL_SHUTDOWN_TIMEOUT ends
is answered 503 shutting_down, in JSON, and its connection closed."""

import asyncio
import hmac
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable

from . import logs
from .settings import Settings

Scope = dict
Message = dict
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
# (status, code, message, headers) for a request refused before its body is read, or None to read it
Refusal = tuple[int, str, str, dict[str, str]]
Precheck = Callable[[str], "Refusal | None"]
DRAIN_BYTES = 1_048_576  # read and dropped past the body limit, so a client still sending gets the 413
STOP_KEY = "ravel.stop"  # where the lifespan state holds the stop callable, for serving.HeaderDeadlineProtocol

OPEN_PATHS = frozenset({"/v1/health", "/openapi.json"})  # answered without the API key
KNOWN_PATHS = OPEN_PATHS | {"/v1/check", "/v1/check/batch", "/v1/version"}
REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
CLOSE = [(b"connection", b"close")]


def error_body(code: str, message: str, request_id: str, **extra: object) -> dict:
    return {"error": {"code": code, "message": message, "request_id": request_id, **extra}}


async def send_json(send: Send, status: int, body: dict, headers: list[tuple[bytes, bytes]] = ()) -> None:
    data = json.dumps(body, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode()),
                            *headers]})
    await send({"type": "http.response.body", "body": data})


def header(scope: Scope, name: bytes) -> bytes | None:
    for key, value in scope.get("headers", ()):
        if key.lower() == name:
            return value
    return None


class Gate:
    def __init__(self, app: Callable, settings: Settings, precheck: Precheck | None = None,
                 stop: Callable[[], None] | None = None):
        self.app = app
        self.settings = settings
        self.key = settings.api_key.encode()
        self.precheck = precheck or (lambda _path: None)
        self.stop = stop
        self.open_requests = 0  # HTTP requests not yet answered and logged

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            if self.stop is not None and isinstance(scope.get("state"), dict):
                scope["state"][STOP_KEY] = self.stop
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # a WebSocket: not served (uvicorn runs with ws="none", so none should arrive)
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        given = (header(scope, b"x-request-id") or b"").decode("latin-1")
        request_id = given if REQUEST_ID.fullmatch(given) else uuid.uuid4().hex
        scope.setdefault("state", {})
        scope["state"]["request_id"] = request_id
        scope["state"]["log"] = {}
        status = 0
        started = time.perf_counter()
        self.open_requests += 1

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [*message.get("headers", ()), (b"x-request-id", request_id.encode())]}
            await send(message)

        try:
            if not self.authorized(scope):
                await send_json(send_with_id, 401, error_body(
                    "unauthorized", "a valid API key is needed: send 'Authorization: Bearer <RAVEL_API_KEY>'",
                    request_id), [(b"www-authenticate", b"Bearer")])
                return
            media_type = (header(scope, b"content-type") or b"").split(b";")[0].strip().lower()
            if scope["method"] == "POST" and media_type != b"application/json":
                await send_json(send_with_id, 415, error_body(
                    "unsupported_media_type", "send the body as JSON, with 'Content-Type: application/json'",
                    request_id))
                return
            refusal = self.precheck(scope["path"]) if scope["method"] == "POST" else None
            if refusal is not None:
                status_code, code, message, headers = refusal
                await send_json(send_with_id, status_code, error_body(code, message, request_id),
                                [(k.encode(), v.encode()) for k, v in headers.items()])
                return
            replay = await self.read_body(scope, receive, send_with_id, request_id)
            if replay is not None:
                await self.app(scope, replay, send_with_id)
        except asyncio.CancelledError:  # the server is stopping, and has waited RAVEL_SHUTDOWN_TIMEOUT for this
            if status == 0:
                await send_json(send_with_id, 503, error_body(
                    "shutting_down", "the server is stopping; send the request again", request_id), CLOSE)
        except Exception as error:  # the routes answer every error they expect; this is the last resort
            if status == 0:
                await send_json(send_with_id, 500, error_body("internal", "the server failed to answer; the "
                                                              "log has the request id", request_id))
            logs.event("unhandled_error", logging.ERROR, request_id=request_id, error_type=type(error).__name__,
                       error_where=logs.where(error))
        finally:
            self.open_requests -= 1
            path = scope["path"] if scope["path"] in KNOWN_PATHS else "other"
            quiet = path == "/v1/health" and status == 200  # a health probe every few seconds: debug only
            logs.event("request", logging.DEBUG if quiet else logging.INFO, request_id=request_id,
                       method=scope["method"], path=path, status=status,
                       ms=round((time.perf_counter() - started) * 1000, 2), **scope["state"]["log"])

    async def answered(self, seconds: float) -> None:
        """Wait, up to `seconds`, until every request still open has been answered. At the end of a shutdown uvicorn
        has just cancelled them, and each is writing its 503: without the wait, the process could end first."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while self.open_requests and loop.time() < deadline:
            await asyncio.sleep(0.01)

    def authorized(self, scope: Scope) -> bool:
        if not self.key or scope["path"] in OPEN_PATHS:
            return True
        scheme, _, token = (header(scope, b"authorization") or b"").partition(b" ")
        # compare_digest takes the same time wherever the first difference is, so the key can't be found byte by byte
        return scheme.lower() == b"bearer" and hmac.compare_digest(token.strip(), self.key)

    async def read_body(self, scope: Scope, receive: Receive, send: Send, request_id: str) -> Receive | None:
        """The whole body, up to the limit, as a new receive for the app; None when no answer is to be given (one was
        sent already, or the client has gone).

        A body over the limit is read to its end and dropped, up to DRAIN_BYTES past the limit, before the 413: a
        client still sending when the connection is closed can lose the answer to a reset. A body declared longer
        than that, or one the client waits to be asked for (Expect: 100-continue), is answered before it is read."""
        limit, seconds = self.settings.max_body_bytes, self.settings.body_timeout
        too_large = error_body("body_too_large", f"the request body is over the limit of {limit} bytes",
                               request_id)
        declared = header(scope, b"content-length") or b""  # the HTTP server refuses one that is not a number
        expects = (header(scope, b"expect") or b"").strip().lower() == b"100-continue"
        if declared.isdigit() and int(declared) > limit and (expects or int(declared) > limit + DRAIN_BYTES):
            await send_json(send, 413, too_large, CLOSE)
            return None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        chunks: list[bytes] | None = []  # None once the body is over the limit: the rest is dropped
        size = 0
        while True:
            try:
                message = await asyncio.wait_for(receive(), max(deadline - loop.time(), 0))
            except TimeoutError:
                if chunks is None:  # over the limit already: that is the answer
                    break
                await send_json(send, 408, error_body(
                    "body_timeout", f"the request body did not all arrive within {seconds} s", request_id), CLOSE)
                return None
            if message["type"] == "http.disconnect":
                scope["state"]["log"]["disconnected"] = True
                return None
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > limit:
                chunks = None
            elif chunks is not None:
                chunks.append(chunk)
            if not message.get("more_body", False) or size > limit + DRAIN_BYTES:
                break
        if chunks is None:
            await send_json(send, 413, too_large, CLOSE)
            return None
        body = b"".join(chunks)
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()  # after the body: wait for the client to go away, as the server would

        return replay
