"""The server's settings, from command-line flags and RAVEL_* environment variables (a flag wins over the variable).

Everything here is plain Python, so the command line can read and check the settings before it imports the web
framework. A setting that is not valid is refused at start-up with a message naming it, never replaced by a default."""

import ipaddress
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, fields

MIN_KEY_CHARS = 32
LOOPBACK = "127.0.0.1"


class SettingsError(ValueError):
    """A setting is not valid; the message names it."""


@dataclass(frozen=True)
class Settings:
    host: str = LOOPBACK            # another address needs an API key, or allow_no_key
    port: int = 8080
    workers: int = 1                # processes, each with its own copy of the classifier
    threads: int = 1                # checks one process runs at the same time
    max_queue: int = 64             # checks one process holds waiting for a thread; more are answered 503
    timeout: float = 10.0           # seconds a request may wait for its check, queue included; then 504
    max_body_bytes: int = 1_048_576
    max_text_bytes: int = 65_536    # one text, as UTF-8 bytes; 4 times the library's input limit
    max_batch: int = 64
    body_timeout: float = 10.0      # seconds a request has to send its whole body; then 408
    header_timeout: float = 10.0    # seconds a connection has to send a request's headers; then it is closed
    max_connections: int = 256      # open connections one process serves; past it, 503
    shutdown_timeout: float = 5.0   # seconds a stopping server waits for requests still open, then ends them
    api_key: str = ""
    allow_no_key: bool = False      # serve on an address other than loopback without an API key
    log_level: str = "info"
    log_hash_key: bytes = b""       # the key of the hashes that stand for texts in the log

ENV = {
    "host": "RAVEL_HOST", "port": "RAVEL_PORT", "workers": "RAVEL_WORKERS", "threads": "RAVEL_THREADS",
    "max_queue": "RAVEL_MAX_QUEUE", "timeout": "RAVEL_CHECK_TIMEOUT", "max_body_bytes": "RAVEL_MAX_BODY_BYTES",
    "max_text_bytes": "RAVEL_MAX_TEXT_BYTES", "max_batch": "RAVEL_MAX_BATCH", "body_timeout": "RAVEL_BODY_TIMEOUT",
    "header_timeout": "RAVEL_HEADER_TIMEOUT", "max_connections": "RAVEL_MAX_CONNECTIONS",
    "shutdown_timeout": "RAVEL_SHUTDOWN_TIMEOUT", "api_key": "RAVEL_API_KEY", "allow_no_key": "RAVEL_ALLOW_NO_KEY",
    "log_level": "RAVEL_LOG_LEVEL", "log_hash_key": "RAVEL_LOG_HASH_KEY",
}
# (lowest, highest) for each number
RANGES = {
    "port": (1, 65_535), "workers": (1, 64), "threads": (1, 64), "max_queue": (0, 100_000), "timeout": (0.001, 3_600),
    "max_body_bytes": (1_024, 64 * 1_048_576), "max_text_bytes": (1, 64 * 1_048_576), "max_batch": (1, 10_000),
    "body_timeout": (0.05, 3_600), "header_timeout": (0.05, 3_600), "max_connections": (1, 100_000),
    "shutdown_timeout": (0, 3_600),
}
LOG_LEVELS = ("debug", "info", "warning", "error")


def _parse(name: str, raw: object) -> object:
    kind = {f.name: f.type for f in fields(Settings)}[name]
    if not isinstance(raw, str):  # a flag already parsed by argparse
        return raw
    raw = raw.strip()
    try:
        if kind is int:
            return int(raw)
        if kind is float:
            return float(raw)
    except ValueError:
        raise SettingsError(f"{ENV[name]} must be a number, not {raw!r}") from None
    if kind is bool:
        if raw.lower() not in ("true", "false", "1", "0", "yes", "no"):
            raise SettingsError(f"{ENV[name]} must be true or false, not {raw!r}")
        return raw.lower() in ("true", "1", "yes")
    if kind is bytes:
        return raw.encode()
    return raw


def load(env: Mapping[str, str] = os.environ, **flags: object) -> Settings:
    """The settings from the flags that were given (not None) and else from the environment, checked."""
    values: dict[str, object] = {}
    for name, var in ENV.items():
        raw = flags.get(name)
        if raw is None and env.get(var, "") != "":
            raw = env[var]
        if raw is not None:
            values[name] = _parse(name, raw)
    if not values.get("log_hash_key"):
        values["log_hash_key"] = secrets.token_hex(32).encode()
    settings = Settings(**values)  # type: ignore[arg-type]
    check(settings)
    return settings


def check(s: Settings) -> None:
    for name, (low, high) in RANGES.items():
        value = getattr(s, name)
        if not low <= value <= high:
            raise SettingsError(f"{ENV[name]} must be from {low} to {high}, not {value}")
    if s.max_text_bytes > s.max_body_bytes:
        raise SettingsError(f"RAVEL_MAX_TEXT_BYTES ({s.max_text_bytes}) can't be more than RAVEL_MAX_BODY_BYTES "
                            f"({s.max_body_bytes}): a text that size could never arrive")
    if s.log_level.lower() not in LOG_LEVELS:
        raise SettingsError(f"RAVEL_LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}, not {s.log_level!r}")
    key = s.api_key
    if key and (len(key) < MIN_KEY_CHARS or not key.isascii() or not key.isprintable() or " " in key):
        raise SettingsError(f"RAVEL_API_KEY must be at least {MIN_KEY_CHARS} printable ASCII characters with no "
                            "space; make one with: openssl rand -hex 32")
    if not key and not s.allow_no_key and not is_loopback(s.host):
        raise SettingsError(f"refusing to listen on {s.host} without an API key: anyone who can reach it could "
                            "use it. Set RAVEL_API_KEY, or set RAVEL_ALLOW_NO_KEY=true when a network you control "
                            "keeps everyone else out")


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def to_env(s: Settings) -> dict[str, str]:
    """The settings as environment variables, for the worker processes the server starts."""
    out = {}
    for name, var in ENV.items():
        value = getattr(s, name)
        out[var] = value.decode() if isinstance(value, bytes) else str(value).lower() if isinstance(value, bool) else str(value)
    return out
