// Checking a streamed reply piece by piece: RavelClient.checkStream. The same steps as Python's ravel.check_stream.
import { failClosed } from "./fail.js";
import type { CheckOptions, CheckStreamOptions, StreamEvent, Verdict } from "./types.js";

const MAX_HOLD = 400;
const CONTEXT = 256;

// Where a sentence ends: a full stop, question or exclamation mark (and any closing quote or bracket) followed by
// whitespace, or a line break. "3.5 mg" is not an end. Chinese and Japanese marks end a sentence with no space after.
const SENTENCE_END = /[.!?\u2026]["'\u201d\u2019\u00bb)\]]*\s+|[\u3002\uff01\uff1f][\u300d\u300f\uff09"'\u201d\u2019)\]]*\s*|\n/g;

// The context is counted in what a reader sees, as in Python's ravel.stream: letters, digits, punctuation and
// symbols, except the blank fillers. Detection reads past hidden characters and whitespace runs, so padding made of
// them must not push the first half of a marker out of the context.
const VISIBLE = /^[\p{L}\p{N}\p{P}\p{S}]$/u;
const WORDLIKE = /^[\p{L}\p{N}\p{M}]$/u;
const FILLERS = new Set(["\u115f", "\u1160", "\u3164", "\uffa0", "\u2800"]);
const RUN_KEPT = 4; // a run of other characters longer than twice this keeps its first and last RUN_KEPT
const WORD_BACK = 64; // how far the context may move back to start at the beginning of a word
const MAX_REPLY_BYTES = 65_536; // the server's default RAVEL_MAX_TEXT_BYTES: the whole reply's check must fit

const visible = (c: string) => VISIBLE.test(c) && !FILLERS.has(c);
const wordlike = (c: string) => WORDLIKE.test(c) && !FILLERS.has(c);

/** The two calls checkStream needs, so this module does not import the client. */
export interface Checker {
  checkBatch(items: string[], options: CheckOptions): Promise<Verdict[]>;
  checkMany(items: string[], options: CheckOptions): Promise<Verdict[]>;
}

export async function* checkStream(
  ravel: Checker,
  chunks: AsyncIterable<string> | Iterable<string>,
  options: CheckStreamOptions,
): AsyncGenerator<StreamEvent, void, undefined> {
  const maxHold = options.maxHoldChars ?? MAX_HOLD;
  const context = options.contextChars ?? CONTEXT;
  const maxBytes = options.maxReplyBytes ?? MAX_REPLY_BYTES;
  if (!Number.isInteger(maxHold) || maxHold < 2) throw new TypeError(`maxHoldChars must be an integer of at least 2`);
  if (!Number.isInteger(context) || context < 0) throw new TypeError(`contextChars must be an integer of at least 0`);
  if (!Number.isInteger(maxBytes) || maxBytes < 1) throw new TypeError(`maxReplyBytes must be an integer of at least 1`);
  if (chunks === null || typeof chunks !== "object" || !(Symbol.asyncIterator in chunks || Symbol.iterator in chunks)) {
    throw new TypeError("chunks must be an iterable or an async iterable of strings");
  }
  const sent: CheckOptions = {
    direction: "output",
    policy: options.policy,
    signal: options.signal,
    requestId: options.requestId,
  };
  const encoder = new TextEncoder();
  let pending = ""; // arrived, not yet checked
  let reply = ""; // checked and shown, as it arrived
  let shown = ""; // checked and shown, as shown (sanitized)
  let recent = ""; // the end of `reply`, compacted: what each new piece is checked after
  let bytes = 0;

  /** Check a piece on its own and after the end of the text shown: the text to show, a stop, or nothing. */
  async function judge(piece: string): Promise<StreamEvent | undefined> {
    const window = context > 0 ? recent.slice(lastVisible(recent, context)) + piece : piece;
    const texts = window === piece ? [piece] : [piece, window];
    let verdicts: Verdict[];
    try {
      verdicts = await ravel.checkBatch(texts, sent);
    } catch (error) {
      if (options.signal?.aborted) throw error;
      return { type: "blocked", verdict: failClosed(error), text: piece, shown };
    }
    const alone = verdicts[0]!;
    const joined = verdicts[1] ?? alone;
    if (joined.blocked) return { type: "blocked", verdict: joined, text: window, shown };
    if (alone.blocked) return { type: "blocked", verdict: alone, text: piece, shown };
    reply += piece;
    shown += alone.sanitized_text;
    if (context > 0) {
      const compacted = compact(recent + piece);
      recent = compacted.slice(lastVisible(compacted, context + WORD_BACK));
    }
    return alone.sanitized_text ? { type: "text", text: alone.sanitized_text } : undefined;
  }

  // A for await loop closes `chunks` when it is left early: on a stop, or when the reader of this generator stops.
  for await (const chunk of chunks as AsyncIterable<string>) {
    if (typeof chunk !== "string") throw new TypeError(`each chunk must be a string, not ${typeof chunk}`);
    pending += chunk;
    bytes += encoder.encode(chunk).length;
    if (bytes > maxBytes) {
      yield { type: "blocked", verdict: tooLong(maxBytes), text: "", shown };
      return;
    }
    for (let at = cut(pending, maxHold, false); at > 0; at = cut(pending, maxHold, false)) {
      const event = await judge(pending.slice(0, at));
      pending = pending.slice(at);
      if (event) yield event;
      if (event?.type === "blocked") return;
    }
  }
  for (let at = cut(pending, maxHold, true); at > 0; at = cut(pending, maxHold, true)) {
    const event = await judge(pending.slice(0, at));
    pending = pending.slice(at);
    if (event) yield event;
    if (event?.type === "blocked") return;
  }
  // The whole reply, once more. maxReplyBytes keeps it within what the server takes.
  let verdict: Verdict;
  try {
    [verdict] = (await ravel.checkMany([reply], sent)) as [Verdict];
  } catch (error) {
    if (options.signal?.aborted) throw error;
    verdict = failClosed(error);
  }
  yield verdict.blocked ? { type: "blocked", verdict, text: reply, shown } : { type: "done", verdict };
}

/** Where the next piece of `pending` ends; 0 to wait for more text. Never inside a surrogate pair. */
function cut(pending: string, maxHold: number, final: boolean): number {
  if (pending === "") return 0;
  const head = pending.slice(0, maxHold);
  let last = 0;
  for (const m of head.matchAll(SENTENCE_END)) last = m.index + m[0].length;
  if (last > 0) return whole(pending, last, final);
  if (pending.length < maxHold) return final ? pending.length : 0;
  const space = Math.max(head.lastIndexOf(" "), head.lastIndexOf("\n"), head.lastIndexOf("\t"));
  return space > 0 ? space + 1 : whole(pending, maxHold, final);
}

/**
 * `at`, or one less if `at` would split a surrogate pair: one whose second half is there, or, before the reply is
 * complete, may still arrive in the next chunk.
 */
function whole(text: string, at: number, final: boolean): number {
  const before = text.charCodeAt(at - 1);
  if (!(before >= 0xd800 && before <= 0xdbff) || at <= 1) return at;
  if (at === text.length) return final ? at : at - 1;
  const after = text.charCodeAt(at);
  return after >= 0xdc00 && after <= 0xdfff ? at - 1 : at;
}

/**
 * The text with each long run of characters that are not visible cut to its two ends. Every reading detection makes
 * of a run (as spaces, removed, a gap narrower or wider than the next) is kept; only its length is not.
 */
function compact(text: string): string {
  let out = "";
  let run: string[] = [];
  const flush = () => {
    out += (run.length <= 2 * RUN_KEPT ? run : [...run.slice(0, RUN_KEPT), ...run.slice(-RUN_KEPT)]).join("");
    run = [];
  };
  for (const c of text) {
    if (visible(c)) {
      flush();
      out += c;
    } else {
      run.push(c);
    }
  }
  flush();
  return out;
}

/** Where the last `n` visible characters of `text` start, in UTF-16 units, moved back to the start of their word. */
function lastVisible(text: string, n: number): number {
  const chars = [...text];
  let at = chars.length;
  let seen = 0;
  while (at > 0 && seen < n) {
    at -= 1;
    if (visible(chars[at]!)) seen += 1;
  }
  for (let back = 0; at > 0 && back < WORD_BACK && wordlike(chars[at - 1]!) && wordlike(chars[at]!); back += 1) at -= 1;
  let units = 0;
  for (let i = 0; i < at; i += 1) units += chars[i]!.length;
  return units;
}

/** The verdict for a reply that passed maxReplyBytes: it blocks, and the reply's check would not fit the server. */
function tooLong(maxBytes: number): Verdict {
  return {
    blocked: true,
    flagged: false,
    reasons: [
      {
        stage: "client",
        code: "too_large",
        category: "size",
        detail: `the reply passed ${maxBytes} bytes (maxReplyBytes)`,
        span: null,
        spanUtf16: null,
        blocks: true,
      },
    ],
    sanitized_text: "",
    scores: {},
    version: "",
    model_sha: "",
    ms: 0,
  };
}
