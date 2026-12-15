"""Check a model's reply while it streams, so the user still sees it arrive as it is written.

A check can't take back text that is already on screen, so no text is shown before it is checked. The reply is held
until a sentence ends, or until ``max_hold`` characters have arrived without one. That piece is checked on its own
and together with the last ``context`` characters already shown, so a phrase or marker cut in two between pieces is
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
longer than ``context``) has been shown in full by then: the ``blocked`` event says so with ``shown``, and the app
takes the message down.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Literal

from . import Policy, Verdict, check

__all__ = ["StreamBlocked", "StreamDone", "StreamEvent", "StreamText", "check_stream", "check_stream_async"]

MAX_HOLD = 400   # the most characters held back waiting for a sentence to end
CONTEXT = 256    # how much of the text already shown is checked again with each new piece

# Where a sentence ends: a full stop, question or exclamation mark (and any closing quote or bracket) followed by
# whitespace, or a line break. "3.5 mg" and "e.g.," are not ends; "e.g. " is, which only makes a piece shorter.
SENTENCE_END = re.compile(r"[.!?…。！？][\"'”’»)\]]*\s+|\n")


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
                 context: int = CONTEXT) -> Iterator[StreamEvent]:
    """Check a reply that arrives in chunks, and yield the checked text piece by piece (module docstring).

    Stopping early (``break``, or closing this generator) closes ``chunks`` if it has a ``close()``, so a model's
    stream that is no longer read is cancelled. An error from ``check()`` is raised, as ``check()`` raises it: then
    the reply has not been checked, so take down what was shown.
    """
    held = _Held(policy, max_hold, context)
    source = iter(chunks)
    try:
        for chunk in source:
            for piece in held.add(chunk):
                event = held.judge(piece)
                if event is not None:
                    yield event
                    if event.type == "blocked":
                        return
        for piece in held.end():
            event = held.judge(piece)
            if event is not None:
                yield event
                if event.type == "blocked":
                    return
        yield held.whole()
    finally:
        close = getattr(source, "close", None)
        if callable(close):
            close()


async def check_stream_async(chunks: AsyncIterable[str], *, policy: Policy | None = None, max_hold: int = MAX_HOLD,
                             context: int = CONTEXT) -> AsyncIterator[StreamEvent]:
    """``check_stream`` for a reply that arrives as an async iterable. Stopping early closes ``chunks`` with ``aclose()``.

    The checks run in the event loop's thread. A check of a piece takes milliseconds once the classifier is loaded;
    load it before serving (one ``check("")`` at start-up), or the first piece waits about a second for it.
    """
    held = _Held(policy, max_hold, context)
    source = aiter(chunks)
    try:
        async for chunk in source:
            for piece in held.add(chunk):
                event = held.judge(piece)
                if event is not None:
                    yield event
                    if event.type == "blocked":
                        return
        for piece in held.end():
            event = held.judge(piece)
            if event is not None:
                yield event
                if event.type == "blocked":
                    return
        yield held.whole()
    finally:
        close = getattr(source, "aclose", None)
        if callable(close):
            await close()


class _Held:
    """The text not yet shown, and the text shown so far."""

    def __init__(self, policy: Policy | None, max_hold: int, context: int) -> None:
        if policy is not None and not isinstance(policy, Policy):
            raise TypeError(f"policy must be a Policy, not {type(policy).__name__}")
        if type(max_hold) is not int or max_hold < 1:
            raise ValueError(f"max_hold must be an int of at least 1, not {max_hold!r}")
        if type(context) is not int or context < 0:
            raise ValueError(f"context must be an int of at least 0, not {context!r}")
        self.policy, self.max_hold, self.context = policy, max_hold, context
        self.pending = ""      # arrived, not yet checked
        self.reply = ""        # checked and shown, as it arrived
        self.shown = ""        # checked and shown, as shown (sanitized)

    def add(self, chunk: str) -> Iterator[str]:
        """The pieces ready to check once ``chunk`` has arrived."""
        if not isinstance(chunk, str):
            raise TypeError(f"each chunk must be a str, not {type(chunk).__name__}")
        self.pending += chunk
        yield from self._pieces(final=False)

    def end(self) -> Iterator[str]:
        """The pieces left when the reply is complete."""
        yield from self._pieces(final=True)

    def _pieces(self, final: bool) -> Iterator[str]:
        while cut := self._cut(final):
            piece, self.pending = self.pending[:cut], self.pending[cut:]
            yield piece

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

    def judge(self, piece: str) -> StreamText | StreamBlocked | None:
        """Check a piece on its own and after the end of the text shown; the text to show, a stop, or nothing."""
        alone = check(piece, "output", policy=self.policy)
        window = self.reply[-self.context:] + piece if self.context else piece
        joined = alone if window == piece else check(window, "output", policy=self.policy)
        if joined.blocked:
            return StreamBlocked(joined, window, self.shown)
        if alone.blocked:
            return StreamBlocked(alone, piece, self.shown)
        self.reply += piece
        self.shown += alone.sanitized_text
        return StreamText(alone.sanitized_text) if alone.sanitized_text else None

    def whole(self) -> StreamDone | StreamBlocked:
        """The whole reply's verdict, once every piece has been shown."""
        verdict = check(self.reply, "output", policy=self.policy)
        return StreamBlocked(verdict, self.reply, self.shown) if verdict.blocked else StreamDone(verdict)
