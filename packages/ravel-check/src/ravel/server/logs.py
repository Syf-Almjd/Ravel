"""One JSON object per log line, and the hash that stands for a text in the log.

No text that was sent to be checked is ever written to the log, nor anything taken from it: a finding's detail and
span quote the text, so the log carries only categories, counts and a keyed hash. An exception is logged by its type
and where it was raised, without its message, because a message can quote the value that caused it."""

import hashlib
import hmac
import json
import logging
import time
import traceback

LOGGER = "ravel.server"


def text_hash(key: bytes, text: str) -> str:
    """A keyed hash of a text, to tell repeated texts apart in the log. Keyed, so a short common text can't be found
    by hashing guesses. With RAVEL_LOG_HASH_KEY unset the key is new each run, so hashes match within one run only."""
    return hmac.new(key, text.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()[:16]


def where(error: BaseException) -> str:
    """The file, line and function where an exception was raised, without its message."""
    frames = traceback.extract_tb(error.__traceback__)
    if not frames:
        return ""
    last = frames[-1]
    return f"{last.filename.rsplit('/', 1)[-1]}:{last.lineno} in {last.name}"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": record.getMessage(),
        }
        line.update(getattr(record, "fields", {}))
        if record.exc_info and record.exc_info[1] is not None:
            line["error_type"] = type(record.exc_info[1]).__name__
            line["error_where"] = where(record.exc_info[1])
        return json.dumps(line, ensure_ascii=False, default=str)


def event(name: str, level: int = logging.INFO, **fields: object) -> None:
    logging.getLogger(LOGGER).log(level, name, extra={"fields": fields})


def uvicorn_config(level: str) -> dict:
    """The server's logging, uvicorn's and Python's warnings included, as JSON lines on stderr. uvicorn's access log is
    off: the server writes its own line per request."""
    level = level.upper()
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"json": {"()": "ravel.server.logs.JsonFormatter"}},
        "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "json", "stream": "ext://sys.stderr"}},
        "loggers": {
            "uvicorn": {"handlers": ["stderr"], "level": level, "propagate": False},
            "uvicorn.error": {"level": level},
            "uvicorn.access": {"handlers": [], "level": "CRITICAL", "propagate": False},
            "ravel": {"handlers": ["stderr"], "level": level, "propagate": False},
            "py.warnings": {"handlers": ["stderr"], "level": "WARNING", "propagate": False},
        },
    }
