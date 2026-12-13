"""The parts of uvicorn the server builds on that are not uvicorn's public API, checked before the server starts.

serving.HeaderDeadlineProtocol subclasses uvicorn's HTTP/1.1 protocol class: it gives each request's headers a
deadline, and stops the check pool as soon as uvicorn begins to stop. The class is internal to uvicorn, so a later
uvicorn could rename or drop what the subclass relies on. The server extra requires a uvicorn below 1 (SUPPORTED),
and `ravel-security serve` calls missing() first: rather than serve without those guards, or fail on the first
request, it stops with a message that names each missing part and the uvicorn version installed."""

import asyncio
import importlib
import inspect
import re

SUPPORTED = ">=0.30.0,<1"  # the server extra's uvicorn requirement in pyproject.toml; a test keeps the two the same
MODULE, CLASS = "uvicorn.protocols.http.h11_impl", "H11Protocol"
METHODS = ("connection_made", "connection_lost", "on_response_complete", "shutdown")  # overridden; each calls super()
ATTRIBUTES = ("app_state", "cycle", "loop", "transport")  # read by the subclass, and set by uvicorn's own code


def missing() -> list[str]:
    """The parts of uvicorn's protocol class that the subclass uses and the installed uvicorn lacks; [] if none."""
    where = f"{MODULE}.{CLASS}"
    try:
        protocol = getattr(importlib.import_module(MODULE), CLASS)
    except (ImportError, AttributeError):
        return [where]
    own = [cls for cls in protocol.__mro__ if cls not in asyncio.Protocol.__mro__]  # uvicorn's, not asyncio's
    gone = [f"{where}.{name}()" for name in METHODS if not any(name in vars(cls) for cls in own)]
    try:
        source = "".join(inspect.getsource(cls) for cls in own)
    except (OSError, TypeError):  # no source installed: the attributes can't be looked for
        return gone
    return gone + [f"{where}.{name}" for name in ATTRIBUTES if not re.search(rf"\bself\.{name}\s*(?::|=(?!=))", source)]


def message(gone: list[str]) -> str:
    import uvicorn

    from .. import __version__

    return (f"uvicorn {uvicorn.__version__} has no {', '.join(gone)}, which the server builds on. Install an earlier "
            f'uvicorn (ravel-security {__version__} needs "uvicorn{SUPPORTED}"), or a release of ravel-security that '
            f"supports uvicorn {uvicorn.__version__}.")
