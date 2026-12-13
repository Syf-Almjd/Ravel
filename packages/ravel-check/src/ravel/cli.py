"""The `ravel-security` command.

    ravel-security serve      serve the engine over HTTP (needs: pip install "ravel-security[server]")
    ravel-security health     exit 0 when the server on this machine is ready, else 1 (the Docker health check)
    ravel-security verify     load the packaged classifier, verified by its recorded hashes, and print its model_sha
    ravel-security openapi    print the server's OpenAPI schema

`serve` takes each setting as a flag or as a RAVEL_* environment variable (docs/engine.md lists them); the flag wins.
The API key is read from RAVEL_API_KEY only, so it never shows in the process list."""

import argparse
import json
import os
import sys
import urllib.request

from . import ModelIntegrityError, __version__, guard

SERVER_EXTRA = 'the server needs its extra libraries: pip install "ravel-security[server]"'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ravel-security", description="Ravel's input and output checks.")
    parser.add_argument("--version", action="version", version=f"ravel-security {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="serve the engine over HTTP")
    for flag, kind, what in (
        ("--host", str, "address to listen on (RAVEL_HOST; default 127.0.0.1; another needs an API key)"),
        ("--port", int, "port (RAVEL_PORT; default 8080)"),
        ("--workers", int, "processes, each with its own classifier (RAVEL_WORKERS; default 1)"),
        ("--threads", int, "checks one process runs at once (RAVEL_THREADS; default 1)"),
        ("--max-queue", int, "checks one process holds waiting before it answers 503 (RAVEL_MAX_QUEUE; default 64)"),
        ("--timeout", float, "seconds a check may take, waiting included, before 504 (RAVEL_CHECK_TIMEOUT; default 10)"),
        ("--max-body-bytes", int, "largest request body (RAVEL_MAX_BODY_BYTES; default 1048576)"),
        ("--max-text-bytes", int, "largest text, UTF-8 bytes (RAVEL_MAX_TEXT_BYTES; default 65536)"),
        ("--max-batch", int, "most texts in one batch (RAVEL_MAX_BATCH; default 64)"),
        ("--body-timeout", float, "seconds to send a request's body, then 408 (RAVEL_BODY_TIMEOUT; default 10)"),
        ("--header-timeout", float, "seconds to send a request's headers, then the connection is closed "
                                    "(RAVEL_HEADER_TIMEOUT; default 10)"),
        ("--max-connections", int, "open connections one process serves (RAVEL_MAX_CONNECTIONS; default 256)"),
        ("--shutdown-timeout", float, "seconds a stopping server waits for open requests (RAVEL_SHUTDOWN_TIMEOUT; "
                                      "default 5)"),
        ("--log-level", str, "debug, info, warning or error (RAVEL_LOG_LEVEL; default info)"),
    ):
        serve.add_argument(flag, type=kind, help=what)
    serve.add_argument("--allow-no-key", action="store_true", default=None,
                       help="serve on an address other than loopback without an API key (RAVEL_ALLOW_NO_KEY)")

    health = commands.add_parser("health", help="exit 0 when the server on this machine answers /v1/health with 200")
    health.add_argument("--url", help="default: http://127.0.0.1:$RAVEL_PORT/v1/health")
    health.add_argument("--timeout", type=float, default=3.0)
    commands.add_parser("verify", help="load and verify the packaged classifier, and print its model_sha")
    commands.add_parser("openapi", help="print the server's OpenAPI schema as JSON")

    args = parser.parse_args(argv)
    return {"serve": _serve, "health": _health, "verify": _verify, "openapi": _openapi}[args.command](args)


def _serve(args: argparse.Namespace) -> int:
    from .server import settings as settings_module

    flags = {name: getattr(args, name) for name in settings_module.ENV if hasattr(args, name)}
    try:
        settings = settings_module.load(os.environ, **flags)
    except settings_module.SettingsError as e:
        print(f"ravel-security serve: {e}", file=sys.stderr)
        return 2
    try:
        import fastapi  # noqa: F401
        import uvicorn
    except ImportError:
        print(f"ravel-security serve: {SERVER_EXTRA}", file=sys.stderr)
        return 2
    from .server import uvicorn_check

    if gone := uvicorn_check.missing():  # before anything is configured or loaded
        print(f"ravel-security serve: {uvicorn_check.message(gone)}", file=sys.stderr)
        return 2
    import logging.config

    from .server import logs, serving

    log_config = logs.uvicorn_config(settings.log_level)
    logging.config.dictConfig(log_config)
    logging.captureWarnings(True)  # a warning is a JSON line too, not loose text in the log
    try:  # a model that can't be verified stops the server here, before it listens
        guard.model()
    except ModelIntegrityError as e:
        logs.event("model_refused", logging.CRITICAL, reason=str(e))
        return 1
    host = settings.host
    if not settings.api_key:
        note = "RAVEL_API_KEY is not set, so every request is accepted: " + (
            "listening on this machine only" if settings_module.is_loopback(host) else
            f"listening on {host} because RAVEL_ALLOW_NO_KEY is set")
        logs.event("no_api_key", logging.WARNING, host=host, note=note)
    os.environ.update(settings_module.to_env(settings))  # the worker processes read their settings from here
    uvicorn.run("ravel.server.app:create_app_from_env", factory=True, host=host, port=settings.port,
                workers=settings.workers, log_config=log_config, **serving.uvicorn_options(settings))
    return 0


def _health(args: argparse.Namespace) -> int:
    url = args.url
    if not url:
        host = os.environ.get("RAVEL_HOST", "")
        host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else f"[{host}]" if ":" in host else host
        url = f"http://{host}:{os.environ.get('RAVEL_PORT') or 8080}/v1/health"
    try:
        with urllib.request.urlopen(url, timeout=args.timeout) as response:
            ok = response.status == 200
    except (OSError, ValueError):  # refused, timed out, 503 (HTTPError is an OSError), or a URL that isn't one
        ok = False
    print("ok" if ok else "not ready")
    return 0 if ok else 1


def _verify(_: argparse.Namespace) -> int:
    try:
        _, _, model_sha = guard.model()
    except ModelIntegrityError as e:
        print(f"ravel-security verify: {e}", file=sys.stderr)
        return 1
    print(json.dumps({"version": __version__, "model_sha": model_sha, "files": guard.SHA256}, indent=2))
    return 0


def _openapi(_: argparse.Namespace) -> int:
    try:
        from .server.app import create_app
    except ImportError:
        print(f"ravel-security openapi: {SERVER_EXTRA}", file=sys.stderr)
        return 2
    from .server.settings import Settings

    print(json.dumps(create_app(Settings()).app.openapi(), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
