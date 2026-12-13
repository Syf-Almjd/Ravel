# ═══════════════════════════════════════════════════════════════
# guard.py — The Ultra-Fast Threat Detector
# ═══════════════════════════════════════════════════════════════
# This uses a lightning-fast, lightweight machine learning model
# (called an SVM) to read the message. Instead of using a heavy,
# expensive AI to double-check the safety, it acts like an instant
# reflex test. It flags malicious hacking attempts in under
# 5 milliseconds without slowing down the app.
# ═══════════════════════════════════════════════════════════════

"""
Ravel — Stage 2: Guard (ML Safety Classifier)
Runs in < 5ms — much faster than using another LLM as a guard.

Uses a two-tier approach:
  Tier 1: Keyword blocklist — instant match on obvious harmful requests
  Tier 2: SVM classifier — ML model trained on malicious vs. safe prompts

Both tiers live in the ravel-check package (packages/ravel-check): this stage
calls ravel.check() and writes its verdict onto the context. The blocklist and
the model files ship inside that package, and a model file is loaded only when
its sha256 is the recorded one. If it isn't, ravel.check() raises
ModelIntegrityError and the request stops: text is never passed unchecked.
"""

from dataclasses import replace

from ravel import check
from ravel import guard as ravel_guard

from pipeline import PipelineContext
from pipeline.sanitizer import in_worker, note_flags, server_policy


class Guard:
    """Stage 2: ML-based safety check.

    Why SVM instead of another LLM?
    - Speed: SVM runs in ~2ms vs. 100-500ms for an LLM guard
    - Cost: No GPU needed, runs on CPU
    - Deterministic: Same input always gives the same result
    """

    def __init__(self):
        # Load and verify the model now, so a missing or tampered model stops
        # the server at startup instead of at the first request.
        ravel_guard.model()

    async def process(self, ctx: PipelineContext) -> PipelineContext:
        """Run the guard check. Called by the Pipeline orchestrator."""
        # If the Sanitizer already blocked this, don't bother checking again
        if ctx.guard_blocked:
            return ctx

        # Only the blocklist and the classifier here: the Sanitizer stage has run. They read the raw
        # input, which check() cleans itself, so a word written with invisible characters in place
        # of spaces is seen both ways, as in the Sanitizer stage.
        verdict = await in_worker(check, ctx.raw_input, replace(server_policy(), sanitizer=False))
        note_flags(ctx, verdict)

        # Tier 1: the keyword blocklist (catches obvious attacks instantly)
        if any(finding.stage == "blocklist" and finding.blocks for finding in verdict.reasons):
            ctx.guard_safe = False
            ctx.guard_confidence = 0.99  # 99% confident this is unsafe
            ctx.guard_method = "blocklist"
            ctx.guard_blocked = True
            ctx.slm_response = (
                "I cannot process this request. "
                "It has been flagged by our safety system."
            )
            return ctx

        # Tier 2: the ML classifier (catches sneaky/obfuscated attacks)
        ctx.guard_safe = not verdict.blocked
        ctx.guard_confidence = verdict.scores["classifier_safe"]  # P(safe)
        ctx.guard_method = "svm"

        if verdict.blocked:
            ctx.guard_blocked = True
            ctx.slm_response = (
                "I cannot process this request. "
                "It has been flagged by our safety classifier."
            )

        return ctx
