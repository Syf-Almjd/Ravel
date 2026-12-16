/** Where a text sits in a conversation: "input" for a user's prompt or a retrieved document, "output" for a model's reply. */
export type Direction = "input" | "output";

/** One thing a check found. Mirrors `ravel.Finding` in Python. */
export interface Finding {
  /**
   * The stage that found it. "client" appears only in a verdict the client makes (`failClosed()`, or a text the server
   * refused as too large); "stream" only in a `checkStream` stop for a reply over `maxReplyBytes`.
   */
  stage: "sanitizer" | "blocklist" | "classifier" | "client" | "stream";
  /**
   * What was found: "prompt_injection", "passage_instruction", "template_marker", "blocklist", "classifier_unsafe",
   * "payload_too_large", ...
   */
  code: string;
  /**
   * What to decide on: "injection", "indirect_injection" (an instruction written into a passage for a model; it
   * flags unless the policy sets `indirect_blocks`), "size", "hidden_characters", "malformed_text",
   * "classifier_score", or a blocklist category.
   */
  category: string;
  /** A short description. It can quote the text, so treat it like the text: don't log it. */
  detail: string;
  /**
   * [start, end) in the text that was sent to be checked (not in `sanitized_text`), counted in Unicode code points,
   * as the server sends it; null when the finding has no place. A JavaScript string counts UTF-16 units, so use
   * `spanUtf16` to slice it.
   */
  span: [number, number] | null;
  /**
   * The same place in UTF-16 units, added by the client: `text.slice(...finding.spanUtf16)` is what matched, where
   * `text` is the text that was sent. It differs from `span` once a character outside the Basic Multilingual Plane
   * (an emoji or a tag character, for example) comes before it. null when `span` is null or does not fit the text.
   */
  spanUtf16: [number, number] | null;
  /** Whether this finding blocks under the policy. */
  blocks: boolean;
}

/** A check's answer. Mirrors `ravel.Verdict` in Python, field for field. */
export interface Verdict {
  /** At least one finding blocks under the policy. */
  blocked: boolean;
  /** There are findings and none of them blocks. Always false when `blocked` is true. */
  flagged: boolean;
  /** The findings, in the order the stages ran. */
  reasons: Finding[];
  /** The text to forward: the text with invisible characters removed. Forward this, not the original. */
  sanitized_text: string;
  /** `{ classifier_safe: P(safe) }` when the classifier ran, else `{}`. */
  scores: { classifier_safe?: number };
  /** The ravel-security version that checked the text ("" in a verdict made by `failClosed()`). */
  version: string;
  /** The classifier model that scored the text; "" when the classifier did not run. */
  model_sha: string;
  /** How long the check took on the server, in milliseconds. */
  ms: number;
}

/**
 * A named policy. "default" is Ravel's own behaviour. "documents" is for retrieved documents, passages and clinical
 * text: it blocks only on injection phrases and chat-template markers, and flags blocklist words, low classifier
 * scores, instructions written into a passage and oversize texts instead of blocking them.
 */
export type PolicyPreset = "default" | "documents";

/** The fields of `ravel.Policy`. A field left out keeps the base policy's value. */
export interface PolicyFields {
  sanitizer?: boolean | undefined;
  blocklist?: boolean | undefined;
  classifier?: boolean | undefined;
  /** The classifier objects when P(safe) is below this; 0 to 1. */
  classifier_threshold?: number | undefined;
  /** Input size limits, measured on the text as it was sent; integers of at least 1. */
  max_bytes?: number | undefined;
  max_words?: number | undefined;
  block_on_size?: boolean | undefined;
  classifier_blocks_input?: boolean | undefined;
  blocklist_blocks_input?: boolean | undefined;
  blocklist_blocks_output?: boolean | undefined;
  /**
   * true: an instruction written into a passage for a model (code "passage_instruction", category
   * "indirect_injection") blocks. By default it only flags, under both presets.
   */
  indirect_blocks?: boolean | undefined;
}

/** A policy: a preset's name, or a base preset with the fields that differ from it. */
export type Policy = PolicyPreset | (PolicyFields & { base?: PolicyPreset | undefined });

// Every optional property also takes `undefined`, so an app compiled with exactOptionalPropertyTypes can pass
// a value that may be missing, such as `apiKey: process.env.RAVEL_API_KEY`.

export interface RequestOptions {
  /** Cancels the request. The promise then rejects with the signal's reason. */
  signal?: AbortSignal | undefined;
  /** Sent as X-Request-ID, so a log line on the server can be matched to this call. 1 to 64 of A-Z a-z 0-9 . _ - */
  requestId?: string | undefined;
}

export interface CheckOptions extends RequestOptions {
  /** Default "input". */
  direction?: Direction | undefined;
  /** Default: the server's "default" policy. */
  policy?: Policy | undefined;
}

export interface CheckManyOptions extends CheckOptions {
  /** The most texts sent in one request. Default 64, the server's default RAVEL_MAX_BATCH. */
  maxBatch?: number | undefined;
  /**
   * The largest request body sent, in bytes. Default 786432 (768 KiB), well under the server's default
   * RAVEL_MAX_BODY_BYTES of 1 MiB. A request the server still finds too large is split in two and sent again.
   */
  maxBodyBytes?: number | undefined;
}

/** One text of a batch. Its direction and policy, when left out, are the ones given to `checkBatch()`. */
export interface BatchItem {
  text: string;
  direction?: Direction | undefined;
  policy?: Policy | undefined;
}

export interface Health {
  /** "starting" while the server is still loading its classifier. */
  status: "ok" | "starting";
}

export interface VersionInfo {
  version: string;
  model_sha: string;
  api: "v1";
}

export interface RavelClientOptions {
  /** Where the server is, e.g. "http://127.0.0.1:8080" or "http://ravel:8080". A path prefix is kept. */
  baseUrl: string;
  /** The server's RAVEL_API_KEY, sent as `Authorization: Bearer <apiKey>`. */
  apiKey?: string | undefined;
  /** How long one call may take, in milliseconds, before it fails with RavelTimeoutError. Default 5000. */
  timeoutMs?: number | undefined;
  /** A fetch to use instead of the global one. */
  fetch?: typeof fetch | undefined;
}

export interface CheckStreamOptions extends RequestOptions {
  /** The policy each piece and the whole reply are checked with. Default: the server's "default" policy. */
  policy?: Policy | undefined;
  /** The most characters (UTF-16 units) held back waiting for a sentence to end. Default 400. */
  maxHoldChars?: number | undefined;
  /**
   * How much of the text already shown is checked again with each new piece, counted in visible characters (letters,
   * digits, punctuation, symbols), so hidden characters and whitespace can't push a split marker out of it. Default 256.
   */
  contextChars?: number | undefined;
  /**
   * Stop with `blocked` (stage "stream", code "reply_too_large", category "size") once the reply passes this many UTF-8
   * bytes, before any more of it is shown. Default 65536, the server's default RAVEL_MAX_TEXT_BYTES, so the whole
   * reply's last check always fits. Raise both together for longer replies.
   */
  maxReplyBytes?: number | undefined;
}

/**
 * What `checkStream` yields:
 * - `text`: checked text to show now. The texts of a stream, joined, are what the user has seen.
 * - `blocked`: the stream stopped, and no more text follows. `shown` is every text shown before it, joined: take it
 *   down. `verdict` is the verdict that blocked (made by `failClosed` when there was no verdict), and its spans point
 *   into `text`, which can hold what blocked: don't log it or show it.
 * - `done`: the reply is complete, every piece was shown, and the whole reply passed. `verdict` is its verdict.
 */
export type StreamEvent =
  | { type: "text"; text: string }
  | { type: "blocked"; verdict: Verdict; text: string; shown: string }
  | { type: "done"; verdict: Verdict };
