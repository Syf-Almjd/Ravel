"""The HTTP API's bodies. A request is strict: an unknown field, or a value of the wrong JSON type, is refused (422),
so a misspelt policy field is never ignored without a word."""

import dataclasses
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Discriminator, Field, StrictBool, StrictInt, StrictStr, Tag

from .. import Policy, Verdict

# The policies a request can name. "documents" is the package README's policy for documents, retrieved passages and
# clinical text: it blocks on injection phrases and chat-template markers and only flags everything else. Neither
# blocks on an instruction written into a passage for a model (passage_instruction) unless indirect_blocks is set.
PRESETS = {
    "default": Policy(),
    "documents": Policy(classifier_blocks_input=False, blocklist_blocks_input=False, blocklist_blocks_output=False,
                        block_on_size=False),
}
Preset = Literal["default", "documents"]
Direction = Literal["input", "output"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# A field left out takes the base policy's value. The defaults are None so that a field that was not sent can be told
# apart; null itself is not a valid value for any of them.
class PolicyIn(_Strict):
    """A policy: a base (a preset) and the fields that differ from it. The fields are ravel.Policy's."""

    base: Preset = "default"
    sanitizer: StrictBool = Field(None, description="report hidden characters, size, injection phrases and template "
                                                    "markers, and instructions written into a passage for a model")
    blocklist: StrictBool = Field(None, description="run the keyword blocklist")
    classifier: StrictBool = Field(None, description="run the TF-IDF + SVM classifier")
    classifier_threshold: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False, strict=True)] = Field(
        None, description="the classifier objects when P(safe) is below this")
    max_bytes: Annotated[StrictInt, Field(ge=1)] = Field(None, description="input size limit, UTF-8 bytes")
    max_words: Annotated[StrictInt, Field(ge=1)] = Field(None, description="input size limit, words")
    block_on_size: StrictBool = Field(None, description="false: an oversize input is only flagged")
    classifier_blocks_input: StrictBool = Field(None, description="false: the classifier only flags a prompt")
    blocklist_blocks_input: StrictBool = Field(None, description="false: a blocklist match in a prompt only flags")
    blocklist_blocks_output: StrictBool = Field(None, description="false: a blocklist match in a reply only flags")
    indirect_blocks: StrictBool = Field(None, description="true: an instruction written into a passage for a model "
                                                          "(passage_instruction) blocks; by default it only flags")

    def to_policy(self) -> Policy:
        changes = {name: getattr(self, name) for name in self.model_fields_set if name != "base"}
        return dataclasses.replace(PRESETS[self.base], **changes)


def _policy_form(value: object) -> str | None:
    return "preset" if isinstance(value, str) else "object" if isinstance(value, (dict, PolicyIn)) else None


# A policy is read in the one form its JSON type says, so an error names that form's field only.
POLICY_FORMS = ("preset", "object")
PolicyField = Annotated[
    Annotated[Preset, Tag("preset")] | Annotated[PolicyIn, Tag("object")],
    Discriminator(_policy_form, custom_error_type="policy_type",
                  custom_error_message="a preset's name (default, documents) or a policy object"),
]


def field_name(loc: tuple) -> str:
    """A field's path as a client wrote it, e.g. items.0.policy.max_words: without the tag pydantic adds to say which
    form of the policy it read."""
    parts = [str(part) for i, part in enumerate(loc) if not (i and loc[i - 1] == "policy" and part in POLICY_FORMS)]
    return ".".join(parts) or "body"


def to_policy(policy: "Preset | PolicyIn | None") -> Policy:
    if policy is None:
        return PRESETS["default"]
    if isinstance(policy, str):
        return PRESETS[policy]
    return policy.to_policy()


class CheckIn(_Strict):
    text: StrictStr = Field(description="the text to check; at most RAVEL_MAX_TEXT_BYTES as UTF-8")
    direction: Direction = Field("input", description="input: a prompt or a document; output: a model's reply")
    policy: PolicyField | None = Field(None, description="a preset's name, or a policy object; default: default")


class BatchIn(_Strict):
    items: list[CheckIn] = Field(min_length=1, description="at most RAVEL_MAX_BATCH checks, answered in order")


class FindingOut(BaseModel):
    stage: str = Field(description="sanitizer | blocklist | classifier")
    code: str = Field(description="prompt_injection, passage_instruction, template_marker, blocklist, "
                                  "classifier_unsafe, ...")
    category: str = Field(description="what to decide on: injection, indirect_injection, size, hidden_characters, a "
                                      "blocklist category, ...")
    detail: str
    span: tuple[int, int] | None = Field(description="[start, end) in the text that was sent, counted in Unicode code "
                                                     "points (not UTF-16 units), when there is one: text[start:end] is "
                                                     "what matched")
    blocks: bool


class _Out(BaseModel):
    model_config = ConfigDict(protected_namespaces=())  # model_sha is a field, not pydantic's


class VerdictOut(_Out):
    blocked: bool = Field(description="at least one finding blocks under the policy")
    flagged: bool = Field(description="there are findings and none of them blocks; false whenever blocked is true")
    reasons: list[FindingOut]
    sanitized_text: str = Field(description="the text to forward, not the original")
    scores: dict[str, float] = Field(description='{"classifier_safe": P(safe)} when the classifier ran, else {}')
    version: str = Field(description="the ravel-security version that checked the text")
    model_sha: str = Field(description='the classifier model that scored the text; "" when the classifier did not run')
    ms: float = Field(description="how long the check took, in milliseconds")


class BatchOut(BaseModel):
    results: list[VerdictOut] = Field(description="one verdict per item, in the order of the items")


class HealthOut(BaseModel):
    status: Literal["ok", "starting"]


class VersionOut(_Out):
    version: str
    model_sha: str
    api: Literal["v1"] = "v1"


class ErrorBody(BaseModel):
    code: str = Field(description="unauthorized, invalid_request, unsupported_media_type, body_too_large, "
                                  "text_too_large, batch_too_large, body_timeout, not_found, method_not_allowed, "
                                  "starting, overloaded, shutting_down, timeout, internal")
    message: str
    request_id: str
    details: list[dict[str, str]] | None = Field(None, description="for invalid_request: each field and what is wrong")


class ErrorOut(BaseModel):
    error: ErrorBody


def verdict_json(v: Verdict) -> dict:
    return {
        "blocked": v.blocked,
        "flagged": v.flagged,
        "reasons": [{"stage": f.stage, "code": f.code, "category": f.category, "detail": f.detail,
                     "span": list(f.span) if f.span is not None else None, "blocks": f.blocks} for f in v.reasons],
        "sanitized_text": v.sanitized_text,
        "scores": dict(v.scores),
        "version": v.version,
        "model_sha": v.model_sha,
        "ms": v.ms,
    }
