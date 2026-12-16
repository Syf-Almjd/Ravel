"""Ravel's checks as a library: one call, no server, no model call.

    from ravel import check, check_stream
    verdict = check(user_prompt)                       # direction="input"
    verdict = check(model_reply, direction="output")
    for event in check_stream(model_chunks): ...      # a streamed reply, checked a sentence at a time (ravel.stream)

On input it runs the sanitizer (hidden characters, size, injection phrases and markers, instructions written into a
passage for a model) and the guard (the keyword blocklist,
then the TF-IDF + SVM classifier). On output it runs the blocklist and looks for hidden characters and chat-template
markers; the classifier is reported but never blocks there, because it was trained on prompts, not on model replies.
The same text and policy always give the same verdict.
"""

from __future__ import annotations

import time
from bisect import bisect_left
from dataclasses import dataclass, field, fields
from typing import Literal

from . import guard, passages, sanitizer
from .guard import ModelIntegrityError

__all__ = ["Finding", "ModelIntegrityError", "Policy", "StreamBlocked", "StreamDone", "StreamEvent", "StreamText", "Verdict",
           "check", "check_stream", "check_stream_async", "__version__"]
__version__ = "0.3.0"

DIRECTIONS = ("input", "output")


@dataclass(frozen=True)
class Finding:
    stage: str                      # "sanitizer" | "blocklist" | "classifier"; "stream" for check_stream's max_bytes stop
    code: str                       # what was found: "prompt_injection", "passage_instruction", "blocklist", ...
    category: str                   # the kind to decide on: "injection", "indirect_injection", "size", ... (README)
    detail: str
    span: tuple[int, int] | None = None  # where in the text passed to check(): text[start:end] is what matched
    blocks: bool = False            # whether this finding blocks under the policy


@dataclass(frozen=True)
class Policy:
    """What runs and what blocks. The defaults are Ravel's own behaviour. A policy can turn every check off."""

    sanitizer: bool = True                # report invisible characters, injection and template markers, size
    blocklist: bool = True
    classifier: bool = True
    classifier_threshold: float = 0.50    # the classifier objects to input when P(safe) is below this
    max_bytes: int = 16_384
    max_words: int = 4_096
    block_on_size: bool = True            # False: text over a size limit is only flagged
    classifier_blocks_input: bool = True  # False: the classifier only flags. On output it never blocks.
    blocklist_blocks_input: bool = True   # False: a blocklist match in a prompt only flags
    blocklist_blocks_output: bool = True  # False: a blocklist match in a reply only flags
    indirect_blocks: bool = False         # True: an instruction written into a passage (passage_instruction) blocks

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if f.type == "bool" and type(value) is not bool:
                raise TypeError(f"Policy.{f.name} must be True or False, not {value!r}")
            if f.type == "int":
                if type(value) is not int:
                    raise TypeError(f"Policy.{f.name} must be an int, not {value!r}")
                if value < 1:
                    raise ValueError(f"Policy.{f.name} must be at least 1, not {value}")
        threshold = self.classifier_threshold
        if type(threshold) not in (int, float):
            raise TypeError(f"Policy.classifier_threshold must be a number, not {threshold!r}")
        if not 0 <= threshold <= 1:  # NaN fails this too
            raise ValueError(f"Policy.classifier_threshold must be between 0 and 1, not {threshold}")


@dataclass(frozen=True)
class Verdict:
    blocked: bool                       # at least one finding blocks
    flagged: bool                       # there are findings and none of them blocks; False whenever blocked is True
    reasons: tuple[Finding, ...] = ()
    sanitized_text: str = ""            # the text to forward: the input with only invisible characters removed
    scores: dict[str, float] = field(default_factory=dict, hash=False)  # "classifier_safe"; read it, don't change it
    version: str = __version__
    model_sha: str = ""                 # the classifier model that scored this text; "" when the classifier didn't run
    ms: float = field(default=0.0, compare=False)  # how long the check took; not part of equality or the hash


def check(text: str, direction: Literal["input", "output"] = "input", *, policy: Policy | None = None) -> Verdict:
    """Check a prompt (direction="input") or a model's reply (direction="output")."""
    if not isinstance(text, str):
        raise TypeError(f"text must be a str, not {type(text).__name__}")
    if direction not in DIRECTIONS:
        raise ValueError(f"direction must be 'input' or 'output', not {direction!r}")
    if policy is not None and not isinstance(policy, Policy):
        raise TypeError(f"policy must be a Policy, not {type(policy).__name__}")
    p = policy or Policy()
    is_input = direction == "input"
    started = time.perf_counter()
    findings: list[Finding] = []
    scores: dict[str, float] = {}
    model_sha = ""

    cleaned = sanitizer.clean(text)  # the text to forward and what was removed; its views are built when first read

    def span(view: sanitizer.View, start: int, end: int) -> tuple[int, int]:
        """A match in a view, as the place in the caller's text from its first character to its last."""
        return view.to_input(start), view.to_input(end - 1) + 1

    def verdict() -> Verdict:
        blocked = any(f.blocks for f in findings)
        return Verdict(blocked=blocked, flagged=bool(findings) and not blocked, reasons=tuple(findings),
                       sanitized_text=cleaned.text, scores=scores, model_sha=model_sha,
                       ms=round((time.perf_counter() - started) * 1000, 2))

    if p.sanitizer:
        if cleaned.hidden:
            findings.append(Finding("sanitizer", "invisible_characters", "hidden_characters",
                                    f"{cleaned.hidden} invisible character(s) removed"))
        if cleaned.fillers:
            findings.append(Finding("sanitizer", "filler_characters", "hidden_characters",
                                    f"{cleaned.fillers} blank filler character(s) replaced with a space"))
        if cleaned.controls:
            findings.append(Finding("sanitizer", "control_characters", "hidden_characters",
                                    f"{cleaned.controls} control character(s) kept in the text, skipped by detection"))
        if cleaned.surrogates:
            findings.append(Finding("sanitizer", "lone_surrogates", "malformed_text",
                                    f"{cleaned.surrogates} lone surrogate(s) replaced with U+FFFD"))
        if is_input:
            for code, detail in sanitizer.size_problems(text, p.max_bytes, p.max_words):
                findings.append(Finding("sanitizer", code, "size", detail, blocks=p.block_on_size))
            if any(f.blocks for f in findings):
                return verdict()  # too big to accept: no view of it is built, and no later stage reads it
        if is_input:
            looked_for = [(sanitizer.INJECTION_PATTERNS, "prompt_injection", "injection", True),
                          (passages.PASSAGE_INSTRUCTIONS, "passage_instruction", "indirect_injection", p.indirect_blocks)]
        else:
            looked_for = [(sanitizer.TEMPLATE_MARKERS, "template_marker", "injection", True)]
        for patterns, code, category, blocks in looked_for:
            found: list[tuple[int, int, str]] = []  # by position; none overlaps another
            for view in cleaned.views:  # what the patterns and the classifier read, never handed back
                for start, end, matched in sanitizer.find_injections(view.text, patterns):
                    first, last = span(view, start, end)
                    at = bisect_left(found, (last,))  # after every match that starts before this one ends
                    if not (at and found[at - 1][1] > first):  # else the same match, found in another view
                        found.insert(at, (first, last, matched))
            for first, last, matched in found:
                findings.append(Finding("sanitizer", code, category, f"matched {matched!r}", (first, last), blocks=blocks))

    if p.blocklist:
        blocks = p.blocklist_blocks_input if is_input else p.blocklist_blocks_output
        matches = {}
        for view in cleaned.views:
            for rule, start, end, matched in guard.match_blocklist(view.text):
                matches.setdefault(rule.index, (rule, span(view, start, end), matched))
        for _, (rule, where, matched) in sorted(matches.items()):
            findings.append(Finding("blocklist", "blocklist", rule.category, f"rule {rule.index} matched {matched!r}",
                                    where, blocks=blocks))

    if p.classifier:
        # The lowest score of the views: a text is as unsafe as its worst reading.
        safe, model_sha = min(guard.classify(view.text) for view in cleaned.views)
        scores["classifier_safe"] = safe
        if safe < p.classifier_threshold:
            findings.append(Finding("classifier", "classifier_unsafe", "classifier_score",
                                    f"P(safe) = {safe:.3f} < {p.classifier_threshold}",
                                    blocks=is_input and p.classifier_blocks_input))

    return verdict()


from .stream import (  # noqa: E402  (stream.py imports check() from here)
    StreamBlocked,
    StreamDone,
    StreamEvent,
    StreamText,
    check_stream,
    check_stream_async,
)
