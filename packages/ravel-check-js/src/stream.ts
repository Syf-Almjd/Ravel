// Checking a streamed reply piece by piece: RavelClient.checkStream. The same steps as Python's ravel.check_stream.
import { failClosed } from "./fail.js";
import type { CheckOptions, CheckStreamOptions, StreamEvent, Verdict } from "./types.js";

const MAX_HOLD = 400;
const CONTEXT = 256;

// Where a sentence ends: a full stop, question or exclamation mark (and any closing quote or bracket) followed by
// whitespace, or a line break. "3.5 mg" is not an end.
const SENTENCE_END = /[.!?…。！？]["'”’»)\]]*\s+|\n/g;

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
  if (!Number.isInteger(maxHold) || maxHold < 2) throw new TypeError(`maxHoldChars must be an integer of at least 2`);
  if (!Number.isInteger(context) || context < 0) throw new TypeError(`contextChars must be an integer of at least 0`);
  if (chunks === null || typeof chunks !== "object" || !(Symbol.asyncIterator in chunks || Symbol.iterator in chunks)) {
    throw new TypeError("chunks must be an iterable or an async iterable of strings");
  }
  const sent: CheckOptions = {
    direction: "output",
    policy: options.policy,
    signal: options.signal,
    requestId: options.requestId,
  };
  let pending = ""; // arrived, not yet checked
  let reply = ""; // checked and shown, as it arrived
  let shown = ""; // checked and shown, as shown (sanitized)

  /** Check a piece on its own and after the end of the text shown: the text to show, a stop, or nothing. */
  async function judge(piece: string): Promise<StreamEvent | undefined> {
    const window = context > 0 ? tail(reply, context) + piece : piece;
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
    return alone.sanitized_text ? { type: "text", text: alone.sanitized_text } : undefined;
  }

  // A for await loop closes `chunks` when it is left early: on a stop, or when the reader of this generator stops.
  for await (const chunk of chunks as AsyncIterable<string>) {
    if (typeof chunk !== "string") throw new TypeError(`each chunk must be a string, not ${typeof chunk}`);
    pending += chunk;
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
  // The whole reply, once more. checkMany gives a reply too large for the server a verdict that blocks.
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
  if (last > 0) return whole(pending, last);
  if (pending.length < maxHold) return final ? pending.length : 0;
  const space = Math.max(head.lastIndexOf(" "), head.lastIndexOf("\n"), head.lastIndexOf("\t"));
  return space > 0 ? space + 1 : whole(pending, maxHold);
}

/** `at`, or one less if `at` would split a surrogate pair. */
function whole(text: string, at: number): number {
  const before = text.charCodeAt(at - 1);
  const after = text.charCodeAt(at);
  return before >= 0xd800 && before <= 0xdbff && after >= 0xdc00 && after <= 0xdfff ? at - 1 : at;
}

/** The last `n` UTF-16 units of `text`, without half of a surrogate pair at the start. */
function tail(text: string, n: number): string {
  const start = Math.max(0, text.length - n);
  return start > 0 ? text.slice(whole(text, start)) : text;
}
