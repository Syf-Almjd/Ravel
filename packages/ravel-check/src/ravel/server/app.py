"""The engine's HTTP server: ravel.check() behind four routes. Start it with `ravel-security serve`.

create_app() returns the ASGI app: the Gate (request id, API key, body limit, log line) around the FastAPI routes.
The classifier is loaded and verified at start-up, before the server takes a request, with no time limit; until then
health answers 503 "starting", and so does every check."""

import functools
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from .. import ModelIntegrityError, Verdict, __version__, check
from . import logs
from . import settings as settings_module
from .gate import OPEN_PATHS, Gate, error_body
from .pool import CheckPool, CheckTimeout, Overloaded, ShuttingDown
from .schemas import (
    PRESETS,
    BatchIn,
    BatchOut,
    CheckIn,
    ErrorOut,
    HealthOut,
    VerdictOut,
    VersionOut,
    field_name,
    to_policy,
    verdict_json,
)
from .settings import Settings

DESCRIPTION = """Ravel's input and output checks over HTTP. A check answers the same verdict as `ravel.check()` in Python.

When the server has an API key (RAVEL_API_KEY), every route but `/v1/health` and `/openapi.json` needs
`Authorization: Bearer <key>`. Every error is JSON: `{"error": {"code", "message", "request_id"}}`. Each answer
carries an `X-Request-ID` header, the one the request sent when it is 1 to 64 of `A-Z a-z 0-9 . _ -`."""
ERRORS = {
    400: {"model": ErrorOut, "description": "the body can't be read as JSON"},
    401: {"model": ErrorOut, "description": "no API key, or the wrong one"},
    408: {"model": ErrorOut, "description": "the body did not all arrive within RAVEL_BODY_TIMEOUT; the connection "
                                            "is closed"},
    413: {"model": ErrorOut, "description": "the body, a text or the batch is over its limit"},
    415: {"model": ErrorOut, "description": "the body is not sent as application/json"},
    422: {"model": ErrorOut, "description": "the request is not valid; `details` names each field"},
    500: {"model": ErrorOut, "description": "the server failed; the log line with the request id says where"},
    503: {"model": ErrorOut, "description": "starting (the classifier is loading) or overloaded, see Retry-After; or "
                                            "shutting_down, and the connection is closed"},
    504: {"model": ErrorOut, "description": "the check did not finish within the time limit"},
}
CHECK_PATHS = frozenset({"/v1/check", "/v1/check/batch"})
STARTING = (503, "starting", "the classifier is still loading; try again in a moment", {"retry-after": "1"})
OVERLOADED = (503, "overloaded", "every check thread is busy and the queue is full; try again shortly",
              {"retry-after": "1"})
SHUTTING_DOWN = (503, "shutting_down", "the server is stopping; send the request again", {"connection": "close"})


def detail(error: dict) -> dict[str, str]:
    """One entry of a 422's details: the field, as the client wrote it, and what is wrong with it."""
    if error["type"] == "json_invalid":  # its place is ("body", a position in the body), not a field
        # json's own words, without what some of them quote from the body after a colon ("Invalid \\escape: 'x'")
        reason = str(error.get("ctx", {}).get("error", "decode error")).split(":")[0].removesuffix(" at")
        return {"field": "body", "message": f"not valid JSON: {reason} at character {error['loc'][-1]}"}
    return {"field": field_name(error["loc"][1:]), "message": error["msg"]}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers


def create_app(settings: Settings, *, check_fn: Callable[..., Verdict] = check) -> Gate:
    """The server's ASGI app. check_fn is ravel.check; tests pass another to make a check slow."""
    pool = CheckPool(settings.threads, settings.max_queue, settings.timeout)
    state = {"ready": False, "model_sha": ""}

    def precheck(path: str) -> tuple | None:
        """A check that would be refused once its body was read is refused before: reading it would be wasted."""
        if path not in CHECK_PATHS:
            return None
        if pool.stopping:
            return SHUTTING_DOWN
        if not state["ready"]:
            return STARTING
        return OVERLOADED if pool.full else None

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        started = time.perf_counter()
        try:
            verdict = await pool.warm(functools.partial(check_fn, "warm-up", "input", policy=PRESETS["default"]))
        except ModelIntegrityError as e:  # its message names the file and the hashes, never a text
            logs.event("model_refused", logging.CRITICAL, reason=str(e))
            raise
        state.update(ready=True, model_sha=verdict.model_sha)
        logs.event("ready", version=__version__, model_sha=verdict.model_sha,
                   warm_ms=round((time.perf_counter() - started) * 1000, 1))
        try:
            yield
        finally:
            pool.shutdown()
            await gate.answered(1)  # the requests uvicorn has just ended are still writing their 503s

    api = FastAPI(title="Ravel check engine", version=__version__, description=DESCRIPTION, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url="/openapi.json")

    def ready() -> None:
        if not state["ready"]:
            raise ApiError(*STARTING)

    def limit_text(text: str, item: str = "") -> None:
        size = len(text.encode("utf-8", "surrogatepass"))  # a lone surrogate is checked too, so count it
        if size > settings.max_text_bytes:
            raise ApiError(413, "text_too_large", f"{item}text is {size} bytes as UTF-8, over the server's limit of "
                                                  f"{settings.max_text_bytes}; split it and check the parts")

    async def run(fn: Callable[[], object]) -> object:
        try:
            return await pool.run(fn)
        except Overloaded:  # it filled up while the body was read
            raise ApiError(*OVERLOADED) from None
        except ShuttingDown:  # the server began to stop while the body was read, or while the check was queued
            raise ApiError(*SHUTTING_DOWN) from None
        except CheckTimeout:
            raise ApiError(504, "timeout", f"the check did not finish within {settings.timeout} s") from None

    def summary(items: list[CheckIn], verdicts: list[Verdict]) -> dict:
        """What the log line says about the texts: hashes, sizes and the verdicts' categories, never the text."""
        return {
            "direction": sorted({item.direction for item in items}),
            "text_sha": [logs.text_hash(settings.log_hash_key, item.text) for item in items],
            "chars": sum(len(item.text) for item in items),
            "blocked": sum(v.blocked for v in verdicts),
            "flagged": sum(v.flagged for v in verdicts),
            "categories": sorted({f.category for v in verdicts for f in v.reasons}),
        }

    @api.post("/v1/check", response_model=VerdictOut, responses=ERRORS, summary="Check one text")
    async def check_one(body: CheckIn, request: Request) -> JSONResponse:
        ready()
        limit_text(body.text)
        policy = to_policy(body.policy)
        verdict = await run(functools.partial(check_fn, body.text, body.direction, policy=policy))
        request.state.log.update(summary([body], [verdict]))
        return JSONResponse(verdict_json(verdict))

    @api.post("/v1/check/batch", response_model=BatchOut, responses=ERRORS, summary="Check several texts, in order")
    async def check_batch(body: BatchIn, request: Request) -> JSONResponse:
        ready()
        if len(body.items) > settings.max_batch:
            raise ApiError(413, "batch_too_large", f"{len(body.items)} items, over the server's limit of "
                                                   f"{settings.max_batch}; send them in smaller batches")
        for i, item in enumerate(body.items):
            limit_text(item.text, f"items[{i}]: ")
        jobs = [(item.text, item.direction, to_policy(item.policy)) for item in body.items]
        verdicts = await run(lambda: [check_fn(text, direction, policy=policy) for text, direction, policy in jobs])
        request.state.log.update(summary(body.items, verdicts))
        return JSONResponse({"results": [verdict_json(v) for v in verdicts]})

    @api.get("/v1/health", response_model=HealthOut, responses={500: ERRORS[500], 503: {"model": HealthOut}},
             summary="Ready to check?")
    async def health() -> JSONResponse:
        if state["ready"]:
            return JSONResponse({"status": "ok"})
        return JSONResponse({"status": "starting"}, 503, headers={"retry-after": "1"})

    @api.get("/v1/version", response_model=VersionOut, responses={k: ERRORS[k] for k in (401, 500, 503)},
             summary="The package version and the classifier model")
    async def version() -> dict:
        ready()
        return {"version": __version__, "model_sha": state["model_sha"], "api": "v1"}

    def reply(request: Request, status: int, code: str, message: str, headers=None, **extra) -> JSONResponse:
        return JSONResponse(error_body(code, message, request.state.request_id, **extra), status, headers=headers)

    @api.exception_handler(ApiError)
    async def api_error(request: Request, e: ApiError) -> JSONResponse:
        return reply(request, e.status, e.code, e.message, e.headers)

    @api.exception_handler(RequestValidationError)
    async def invalid(request: Request, e: RequestValidationError) -> JSONResponse:
        # the message only: pydantic's error also holds the input, which can be the text
        details = [detail(error) for error in e.errors()[:20]]
        message = "the request is not valid: " + "; ".join(f"{d['field']}: {d['message']}" for d in details[:3])
        return reply(request, 422, "invalid_request", message, details=details)

    @api.exception_handler(HTTPException)
    async def http_error(request: Request, e: HTTPException) -> JSONResponse:
        code, message = {400: ("invalid_request", "the body can't be read as JSON (nested too deep?)"),
                         404: ("not_found", "no such route; see /openapi.json"),
                         405: ("method_not_allowed", "this route does not take that method")}.get(
            e.status_code, ("http_error", str(e.detail)))
        return reply(request, e.status_code, code, message, getattr(e, "headers", None))

    @api.exception_handler(Exception)
    async def internal(request: Request, _: Exception) -> JSONResponse:  # the Gate logs it
        return reply(request, 500, "internal", "the server failed to answer; the log has the request id")

    def openapi() -> dict:
        if api.openapi_schema is None:
            schema = get_openapi(title=api.title, version=api.version, description=api.description, routes=api.routes)
            schema["components"]["securitySchemes"] = {
                "apiKey": {"type": "http", "scheme": "bearer", "description": "RAVEL_API_KEY, when the server has one"}}
            for path, operations in schema["paths"].items():
                for operation in operations.values():
                    if path not in OPEN_PATHS:
                        operation["security"] = [{"apiKey": []}]
            api.openapi_schema = schema
        return api.openapi_schema

    api.openapi = openapi  # type: ignore[method-assign]
    gate = Gate(api, settings, precheck, stop=pool.stop)
    return gate


def create_app_from_env() -> Gate:
    """The app with its settings from RAVEL_* variables: what each worker process of `ravel-security serve` runs."""
    return create_app(settings_module.load())
