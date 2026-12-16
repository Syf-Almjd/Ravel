"""Check a model's reply while it streams, so the user still sees it arrive as it is written.

A check can't take back text that is already on screen, so no text is shown before it is checked. The reply is held
until a sentence ends, or until ``max_hold`` characters have arrived without one. That piece is checked on its own
and together with the last ``context`` visible characters already shown, so a phrase or marker cut in two between pieces is
still read whole. If both pass, the piece is shown. If either blocks, the stream stops there and the rest of the reply
is never shown. When the reply is complete it is checked once more as a whole, so a stream that ends in ``done`` got
the same verdict as ``check(reply, "output")``.

    for event in check_stream(model_chunks):
        if event.type == "text":
            send(event.text)                # checked: show it
        elif event.type == "blocked":
            take_down(event.shown)          # what had been shown; replace it with a notice
            break
        else:                               # "done": event.verdict is the whole reply's verdict
            log(event.verdict.blocked)

Text is shown a sentence at a time, not a word at a time. A reply blocked only by its whole-reply check (a match
spanning more than ``context`` visible characters) has been shown in full by then: the ``blocked`` event says so with ``shown``, and the app
takes the message down.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Literal

from . import Finding, Policy, Verdict, check, sanitizer

__all__ = ["StreamBlocked", "StreamDone", "StreamEvent", "StreamText", "check_stream", "check_stream_async"]

MAX_HOLD = 400   # the most characters held back waiting for a sentence to end
CONTEXT = 256    # how many visible characters of the text already shown are checked again with each new piece

# Where a sentence ends: a full stop, question or exclamation mark (and any closing quote or bracket) followed by
# whitespace, or a line break. "3.5 mg" and "e.g.," are not ends; "e.g. " is, which only makes a piece shorter.
# Chinese and Japanese full stops and marks end a sentence with no space after them.
SENTENCE_END = re.compile(r"[.!?\u2026][\"'\u201d\u2019\u00bb)\]]*\s+|[\u3002\uff01\uff1f][\u300d\u300f\uff09\"'\u201d\u2019)\]]*\s*|\n")

# The context is counted in what a reader sees, not in characters: detection reads past hidden characters, blank
# fillers, combining marks and runs of whitespace, so 400 zero-width spaces between the halves of a marker must not
# push its first half out of the context. Every other character is visible, private-use and unassigned ones included:
# detection reads them as they are, so they are never dropped.
KEPT = 7         # a run of characters that are not visible keeps at most this many of each kind
WORD_BACK = 64   # how far the context may move back to start at the beginning of a word


def _kind(c: str) -> str:
    """What detection reads ``c`` as: "space", "filler", "hidden", "mark", or "" for a visible character."""
    if c.isspace():
        return "space"
    if sanitizer.FILLERS.fullmatch(c):
        return "filler"
    if sanitizer.HIDDEN.fullmatch(c):
        return "hidden"
    if unicodedata.category(c) in ("Mn", "Me"):
        return "mark"
    return ""


def _visible(c: str) -> bool:
    return not _kind(c)


def _wordlike(c: str) -> bool:
    return c == "_" or (unicodedata.category(c)[0] in "LNM" and _kind(c) in ("", "mark"))


def _cut_run(run: list[str]) -> list[str]:
    """A run of characters that are not visible, with only the first ``KEPT`` of each kind kept, in order. Detection
    reads a run as spaces, as removed, or as a gap between spaced-out letters, where it counts up to six whitespace
    characters: up to six of a kind stay exact, and more stay more than six, so every reading is kept."""
    seen: dict[str, int] = {}
    kept: list[str] = []
    for c in run:
        k = _kind(c)
        seen[k] = seen.get(k, 0) + 1
        if seen[k] <= KEPT:
            kept.append(c)
    return kept


def _compact(text: str) -> str:
    """The text with each run of characters that are not visible cut short (``_cut_run``)."""
    out: list[str] = []
    run: list[str] = []
    for c in text:
        if _visible(c):
            out.extend(_cut_run(run))
            run = []
            out.append(c)
        else:
            run.append(c)
    out.extend(_cut_run(run))
    return "".join(out)


def _last_visible(text: str, n: int) -> int:
    """Where the last ``n`` visible characters of ``text`` start, moved back to the start of their word."""
    seen, at = 0, len(text)
    while at > 0 and seen < n:
        at -= 1
        seen += _visible(text[at])
    back = 0
    while at > 0 and back < WORD_BACK and _wordlike(text[at - 1]) and _wordlike(text[at]):
        at, back = at - 1, back + 1
    return at


@dataclass(frozen=True)
class StreamText:
    """Checked text to show now. The texts of a stream, joined, are what the user has seen."""

    text: str
    type: Literal["text"] = field(default="text", init=False)


@dataclass(frozen=True)
class StreamBlocked:
    """The stream stopped: no more text follows. ``shown`` is every text shown before, joined: take it down."""

    verdict: Verdict    # the verdict that blocked; its spans point into ``text``
    text: str           # what that verdict checked. It can hold what blocked, so don't log it or show it
    shown: str
    type: Literal["blocked"] = field(default="blocked", init=False)


@dataclass(frozen=True)
class StreamDone:
    """The reply is complete, every piece was shown, and the whole reply passed: ``verdict`` is its verdict."""

    verdict: Verdict
    type: Literal["done"] = field(default="done", init=False)


StreamEvent = StreamText | StreamBlocked | StreamDone


def check_stream(chunks: Iterable[str], *, policy: Policy | None = None, max_hold: int = MAX_HOLD,
                 context: int = CONTEXT, max_bytes: int | None = None) -> Iterator[StreamEvent]:
    """Check a reply that arrives in chunks, and yield the checked text piece by piece (module docstring).

    ``max_bytes``: stop with ``blocked`` (category ``size``) once the reply passes this many UTF-8 bytes, before any
    more of it is shown, instead of streaming it all and checking it whole at the end. None: no limit.

    ``chunks`` is closed (if it has a ``close()``) before a ``blocked`` event is yielded, so a model's stream that won't
    be read is cancelled at once. A reader that stops early itself should close this generator, for example with
    ``contextlib.closing``, which closes ``chunks`` too. An error from ``check()`` is raised, as ``check()`` raises it:
    then the reply has not been checked, so take down what was shown.
    """
    held = _Held(policy, max_hold, context, max_bytes)
    source = iter(chunks)

    def close() -> None:
        closer = getattr(source, "close", None)
        if callable(closer):
            closer()

    try:
        for chunk in source:
            for event in held.add(chunk):
                if event.type == "blocked":
                    close()
                yield event
                if event.type == "blocked":
                    return
        for event in held.end():
            yield event
            if event.type == "blocked":
                return
        yield held.whole()
    finally:
        close()


async def check_stream_async(chunks: AsyncIterable[str], *, policy: Policy | None = None, max_hold: int = MAX_HOLD,
                             context: int = CONTEXT, max_bytes: int | None = None) -> AsyncIterator[StreamEvent]:
    """``check_stream`` for a reply that arrives as an async iterable. ``chunks`` is closed with ``aclose()``.

    A reader that stops early should close this generator, for example with ``contextlib.aclosing``: Python closes
    an async generator that is left with ``break`` only later, when it is collected. The checks run in a worker
    thread (``asyncio.to_thread``), so the event loop goes on serving while a piece is checked. Load the classifier at
    start-up with one ``check("")``, or the first piece waits about a second for it.
    """
    held = _Held(policy, max_hold, context, max_bytes)
    source = aiter(chunks)

    async def close() -> None:
        closer = getattr(source, "aclose", None)
        if callable(closer):
            await closer()

    try:
        async for chunk in source:
            for event in await asyncio.to_thread(lambda c=chunk: list(held.add(c))):
                if event.type == "blocked":
                    await close()
                yield event
                if event.type == "blocked":
                    return
        for event in await asyncio.to_thread(lambda: list(held.end())):
            yield event
            if event.type == "blocked":
                return
        yield await asyncio.to_thread(held.whole)
    finally:
        await close()


class _Held:
    """The text not yet shown, and the text shown so far."""

    def __init__(self, policy: Policy | None, max_hold: int, context: int, max_bytes: int | None) -> None:
        if policy is not None and not isinstance(policy, Policy):
            raise TypeError(f"policy must be a Policy, not {type(policy).__name__}")
        if type(max_hold) is not int or max_hold < 1:
            raise ValueError(f"max_hold must be an int of at least 1, not {max_hold!r}")
        if type(context) is not int or context < 0:
            raise ValueError(f"context must be an int of at least 0, not {context!r}")
        if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 1):
            raise ValueError(f"max_bytes must be None or an int of at least 1, not {max_bytes!r}")
        self.policy, self.max_hold, self.context, self.max_bytes = policy, max_hold, context, max_bytes
        self.pending = ""      # arrived, not yet checked
        self.reply = ""        # checked and shown, as it arrived
        self.shown = ""        # checked and shown, as shown (sanitized)
        self.tail = ""         # the end of ``reply``, compacted: what each new piece is checked after
        self.bytes = 0

    def add(self, chunk: str) -> Iterator[StreamText | StreamBlocked]:
        """The events once ``chunk`` has arrived."""
        if not isinstance(chunk, str):
            raise TypeError(f"each chunk must be a str, not {type(chunk).__name__}")
        self.pending += chunk
        self.bytes += len(chunk.encode("utf-8", "surrogatepass"))
        if self.max_bytes is not None and self.bytes > self.max_bytes:
            yield self._too_long()
            return
        yield from self._events(final=False)

    def end(self) -> Iterator[StreamText | StreamBlocked]:
        """The events left when the reply is complete."""
        yield from self._events(final=True)

    def _events(self, final: bool) -> Iterator[StreamText | StreamBlocked]:
        while cut := self._cut(final):
            piece, self.pending = self.pending[:cut], self.pending[cut:]
            event = self._judge(piece)
            if event is not None:
                yield event
                if event.type == "blocked":
                    return

    def _cut(self, final: bool) -> int:
        """Where the next piece ends; 0 to wait for more text."""
        pending = self.pending
        if not pending:
            return 0
        head = pending[:self.max_hold]
        last = 0
        for m in SENTENCE_END.finditer(head):
            last = m.end()
        if last:
            return last
        if len(pending) < self.max_hold:
            return len(pending) if final else 0
        space = max(head.rfind(" "), head.rfind("\n"), head.rfind("\t"))
        return space + 1 if space > 0 else self.max_hold

    def _judge(self, piece: str) -> StreamText | StreamBlocked | None:
        """Check a piece on its own and after the end of the text shown; the text to show, a stop, or nothing."""
        alone = check(piece, "output", policy=self.policy)
        window = self.tail[_last_visible(self.tail, self.context):] + piece if self.context else piece
        joined = alone if window == piece else check(window, "output", policy=self.policy)
        if joined.blocked:
            return StreamBlocked(joined, window, self.shown)
        if alone.blocked:
            return StreamBlocked(alone, piece, self.shown)
        self.reply += piece
        self.shown += alone.sanitized_text
        if self.context:
            tail = _compact(self.tail + piece)
            self.tail = tail[_last_visible(tail, self.context + WORD_BACK):]
        return StreamText(alone.sanitized_text) if alone.sanitized_text else None

    def _too_long(self) -> StreamBlocked:
        finding = Finding("stream", "reply_too_large", "size", f"the reply passed {self.max_bytes} bytes", blocks=True)
        return StreamBlocked(Verdict(blocked=True, flagged=False, reasons=(finding,)), "", self.shown)

    def whole(self) -> StreamDone | StreamBlocked:
        """The whole reply's verdict, once every piece has been shown."""
        verdict = check(self.reply, "output", policy=self.policy)
        return StreamBlocked(verdict, self.reply, self.shown) if verdict.blocked else StreamDone(verdict)
