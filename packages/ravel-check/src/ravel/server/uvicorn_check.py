"""The uvicorn the server builds on, checked before the server starts: its version, and the parts of it that are not
uvicorn's public API.

serving.HeaderDeadlineProtocol subclasses uvicorn's HTTP/1.1 protocol class: it gives each request's headers a
deadline, and stops the check pool as soon as uvicorn begins to stop. The class is internal to uvicorn, so a later
uvicorn could rename or drop what the subclass relies on, or change how it behaves: on 0.43 and 0.44 a request still
sending its body when the server stops is answered a plain-text 500, not the JSON 503 shutting_down. The server extra
requires the releases it works on (SUPPORTED), and `ravel-security serve` calls problem() first: rather than serve
without those guards, or fail on the first request, it stops with one line that names the uvicorn version installed
and what is wrong with it."""

import asyncio
import importlib
import inspect
import re

# the server extra's uvicorn requirement in pyproject.toml; a test keeps the two the same
SUPPORTED = ">=0.30.0,!=0.43.*,!=0.44.*,<1"
MODULE, CLASS = "uvicorn.protocols.http.h11_impl", "H11Protocol"
METHODS = ("connection_made", "connection_lost", "on_response_complete", "shutdown")  # overridden; each calls super()
ATTRIBUTES = ("app_state", "cycle", "loop", "transport")  # read by the subclass, and set by uvicorn's own code


def problem() -> str | None:
    """Why the installed uvicorn can't serve, in one line; None if it can."""
    import uvicorn

    from .. import __version__

    version = uvicorn.__version__
    if not supported(version):
        return (f"uvicorn {version} is outside the range ravel-security {__version__} supports. Install a supported "
                f'uvicorn: "uvicorn{SUPPORTED}".')
    if gone := missing():
        return (f"uvicorn {version} has no {', '.join(gone)}, which the server builds on. Install another supported "
                f'uvicorn: "uvicorn{SUPPORTED}", or a release of ravel-security that supports uvicorn {version}.')
    return None


def supported(version: str) -> bool:
    """Whether a uvicorn version is within SUPPORTED. Versions are compared on their release numbers, as PEP 440
    compares them, for the three kinds of specifier SUPPORTED uses: >=, < and != with a trailing .*."""
    release = _release(version)
    for specifier in SUPPORTED.split(","):
        operator, bound = re.fullmatch(r"(>=|<|!=)(.+)", specifier).groups()
        if operator == "!=":  # only the form X.Y.*
            prefix = _release(bound.removesuffix(".*"))
            if release[:len(prefix)] == prefix:
                return False
            continue
        width = max(len(release), len(_release(bound)))
        ours, theirs = (v + (0,) * (width - len(v)) for v in (release, _release(bound)))
        if not (ours >= theirs if operator == ">=" else ours < theirs):
            return False
    return True


def _release(version: str) -> tuple[int, ...]:
    """A version's release numbers: (0, 44, 0) for 0.44.0, 0.44.0rc1 or 0.44.0+local; () for no numbers."""
    found = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(int(n) for n in found.group().split(".")) if found else ()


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

