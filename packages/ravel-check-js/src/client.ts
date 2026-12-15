import {
  RavelApiError,
  RavelAuthError,
  RavelConnectionError,
  RavelError,
  RavelResponseError,
  RavelTimeoutError,
  RavelUnavailableError,
} from "./errors.js";
import { checkStream } from "./stream.js";
import type {
  BatchItem,
  CheckManyOptions,
  CheckOptions,
  CheckStreamOptions,
  Finding,
  Health,
  RavelClientOptions,
  RequestOptions,
  StreamEvent,
  Verdict,
  VersionInfo,
} from "./types.js";

const DEFAULT_TIMEOUT_MS = 5000;
const DEFAULT_MAX_BATCH = 64; // the server's default RAVEL_MAX_BATCH
const DEFAULT_MAX_BODY_BYTES = 786_432; // 768 KiB, well under the server's default RAVEL_MAX_BODY_BYTES of 1 MiB

type Sent = { text: string; direction?: unknown; policy?: unknown };

/** A client for the Ravel check engine's HTTP server (`ravel-security serve`). */
export class RavelClient {
  readonly baseUrl: string;
  readonly timeoutMs: number;
  // Private fields: the key is not shown by console.log, util.inspect or JSON.stringify.
  readonly #apiKey: string | undefined;
  readonly #fetch: typeof fetch;

  constructor(options: RavelClientOptions) {
    let url: URL;
    try {
      url = new URL(options.baseUrl);
    } catch {
      throw new TypeError(`baseUrl is not a URL: ${String(options.baseUrl)}`);
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      throw new TypeError(`baseUrl must be http or https, not ${url.protocol}`);
    }
    this.baseUrl = url.href.replace(/\/+$/, "");
    const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    if (typeof timeoutMs !== "number" || !Number.isFinite(timeoutMs) || timeoutMs <= 0) {
      throw new TypeError(`timeoutMs must be a number above 0, not ${String(timeoutMs)}`);
    }
    this.timeoutMs = timeoutMs;
    this.#apiKey = options.apiKey || undefined;
    const fetchFn = options.fetch ?? globalThis.fetch;
    if (typeof fetchFn !== "function") {
      throw new TypeError("there is no global fetch: use Node 18 or newer, or pass options.fetch");
    }
    this.#fetch = fetchFn;
  }

  /** Check one text. Rejects with a RavelError when there is no verdict; see `failClosed()` for what to do then. */
  async check(text: string, options: CheckOptions = {}): Promise<Verdict> {
    const body = { text: requireText(text, "text"), ...defaults(options) };
    const { json, requestId } = await this.#request("POST", "/v1/check", body, options);
    return asVerdict(json, requestId, body.text);
  }

  /**
   * Check several texts in one request: at most the server's RAVEL_MAX_BATCH (default 64), within its
   * RAVEL_MAX_BODY_BYTES (default 1 MiB). Verdicts come in order. For any number of texts, use `checkMany()`.
   */
  async checkBatch(items: ReadonlyArray<string | BatchItem>, options: CheckOptions = {}): Promise<Verdict[]> {
    if (!Array.isArray(items) || items.length === 0) {
      throw new TypeError("items must be a non-empty array");
    }
    return this.#batch(prepare(items, options), options);
  }

  /**
   * Check any number of texts, in as many requests as it takes, one after the other. A request holds at most
   * `maxBatch` texts and `maxBodyBytes` of JSON; one the server still refuses as too large (413) is split in two and
   * sent again. A text the server refuses as too large on its own gets a verdict that blocks, with one finding of
   * stage "client", code "too_large" and category "size", so it is never forwarded unchecked and is not mistaken
   * for an outage. Any other error rejects the whole call: catch it with `failClosed`. Verdicts come in order.
   */
  async checkMany(items: ReadonlyArray<string | BatchItem>, options: CheckManyOptions = {}): Promise<Verdict[]> {
    if (!Array.isArray(items)) throw new TypeError("items must be an array");
    const maxBatch = options.maxBatch ?? DEFAULT_MAX_BATCH;
    const maxBodyBytes = options.maxBodyBytes ?? DEFAULT_MAX_BODY_BYTES;
    if (!Number.isInteger(maxBatch) || maxBatch < 1) throw new TypeError(`maxBatch must be an integer of at least 1`);
    if (!Number.isInteger(maxBodyBytes) || maxBodyBytes < 1024) {
      throw new TypeError(`maxBodyBytes must be an integer of at least 1024`);
    }
    const sent = prepare(items, options);
    const verdicts: Verdict[] = [];
    let group: Sent[] = [];
    let bytes = BATCH_ENVELOPE_BYTES;
    for (const item of sent) {
      const size = utf8Length(JSON.stringify(item)) + 1; // and a comma
      if (group.length > 0 && (group.length === maxBatch || bytes + size > maxBodyBytes)) {
        verdicts.push(...(await this.#batchOrSplit(group, options)));
        group = [];
        bytes = BATCH_ENVELOPE_BYTES;
      }
      group.push(item);
      bytes += size;
    }
    if (group.length > 0) verdicts.push(...(await this.#batchOrSplit(group, options)));
    return verdicts;
  }

  /**
   * Check a model's reply while it streams, and yield it piece by piece once each piece has passed. A piece ends where
   * a sentence ends, or after `maxHoldChars` with no sentence end. Each piece is checked on its own and together with
   * the last `contextChars` of the text already shown, in one request, so a marker cut in two between pieces is still
   * read whole; when the reply is complete it is checked once more as a whole. The texts are `sanitized_text`.
   *
   * It never rejects for a failed check: with no verdict it yields `blocked` with a `failClosed` verdict and stops.
   * It rejects for a wrong argument, an error from `chunks`, and an aborted `signal`. Stopping, or leaving the loop
   * early, closes `chunks`, so a model's stream that is no longer read is cancelled.
   *
   *   for await (const event of ravel.checkStream(modelChunks)) {
   *     if (event.type === "text") send(event.text);
   *     else if (event.type === "blocked") takeDown(event.shown);  // what was shown before the stop
   *   }
   */
  checkStream(
    chunks: AsyncIterable<string> | Iterable<string>,
    options: CheckStreamOptions = {},
  ): AsyncGenerator<StreamEvent, void, undefined> {
    return checkStream(this, chunks, options);
  }

  /**
   * "ok" once the server has loaded its classifier, "starting" while it loads. Any other answer, a 503 from a
   * proxy or from the server's connection limit included, rejects with its error.
   */
  async health(options: RequestOptions = {}): Promise<Health> {
    const starting = (status: number, json: unknown) => status === 503 && (json as Partial<Health>)?.status === "starting";
    const { json } = await this.#request("GET", "/v1/health", undefined, options, starting);
    const status = (json as Partial<Health>).status;
    if (status === "ok" || status === "starting") return { status };
    throw new RavelResponseError("the server's health answer is not a Ravel one", { code: "bad_response" });
  }

  /** The server's package version and classifier model. */
  async version(options: RequestOptions = {}): Promise<VersionInfo> {
    const { json, requestId } = await this.#request("GET", "/v1/version", undefined, options);
    const info = json as VersionInfo;
    if (typeof info?.version !== "string" || typeof info.model_sha !== "string") {
      throw new RavelResponseError("the server's version answer is not a Ravel one", { code: "bad_response", requestId });
    }
    return { version: info.version, model_sha: info.model_sha, api: "v1" };
  }

  async #batch(sent: Sent[], options: RequestOptions): Promise<Verdict[]> {
    const { json, requestId } = await this.#request("POST", "/v1/check/batch", { items: sent }, options);
    const results = (json as { results?: unknown }).results;
    if (!Array.isArray(results) || results.length !== sent.length) {
      throw new RavelResponseError("the server's answer does not hold one verdict per item", {
        code: "bad_response",
        requestId,
      });
    }
    return results.map((v, i) => asVerdict(v, requestId, sent[i]!.text));
  }

  async #batchOrSplit(group: Sent[], options: RequestOptions): Promise<Verdict[]> {
    try {
      return await this.#batch(group, options);
    } catch (error) {
      if (!(error instanceof RavelApiError) || error.status !== 413) throw error;
      if (group.length === 1) return [tooLarge(error)];
      const half = Math.ceil(group.length / 2);
      return [
        ...(await this.#batchOrSplit(group.slice(0, half), options)),
        ...(await this.#batchOrSplit(group.slice(half), options)),
      ];
    }
  }

  async #request(
    method: "GET" | "POST",
    path: string,
    body: unknown,
    options: RequestOptions,
    accept?: (status: number, json: unknown) => boolean, // an error status that is an answer here, not an error
  ): Promise<{ json: unknown; requestId: string | undefined }> {
    const signal = options.signal;
    signal?.throwIfAborted?.();
    const controller = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, this.timeoutMs);
    const onAbort = () => controller.abort(signal?.reason);
    signal?.addEventListener("abort", onAbort, { once: true });

    const headers: Record<string, string> = { accept: "application/json" };
    if (body !== undefined) headers["content-type"] = "application/json";
    if (this.#apiKey) headers.authorization = `Bearer ${this.#apiKey}`;
    if (options.requestId) headers["x-request-id"] = options.requestId;

    try {
      const init: RequestInit = {
        method,
        headers,
        signal: controller.signal,
        redirect: "error", // a text to check is never sent on to another address
      };
      if (body !== undefined) init.body = JSON.stringify(body);
      const response = await this.#fetch(this.baseUrl + path, init);
      const raw = await response.text(); // inside the time limit too
      const requestId = response.headers.get("x-request-id") ?? undefined;
      let json: unknown;
      try {
        json = raw === "" ? undefined : JSON.parse(raw);
      } catch {
        json = undefined;
      }
      if (!response.ok && !accept?.(response.status, json)) {
        throw apiError(response.status, json, requestId, response.headers.get("retry-after"));
      }
      if (json === undefined || json === null || typeof json !== "object") {
        throw new RavelResponseError(`the server's answer (HTTP ${response.status}) is not JSON`, {
          code: "bad_response",
          status: response.status,
          requestId,
        });
      }
      return { json, requestId };
    } catch (error) {
      if (signal?.aborted) throw signal.reason;
      if (timedOut) {
        throw new RavelTimeoutError(`no answer from ${this.baseUrl} within ${this.timeoutMs} ms`, {
          code: "client_timeout",
        });
      }
      if (error instanceof RavelError) throw error;
      throw new RavelConnectionError(`could not reach ${this.baseUrl}`, { code: "connection_failed", cause: error });
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
    }
  }
}

function defaults(options: CheckOptions): Omit<BatchItem, "text"> {
  return stripUndefined({ direction: options.direction ?? "input", policy: options.policy });
}

/** The items as the server takes them, each with the shared direction and policy where it has none of its own. */
function prepare(items: ReadonlyArray<string | BatchItem>, options: CheckOptions): Sent[] {
  const shared = defaults(options);
  return items.map((item, i) => {
    if (typeof item === "string") return { text: item, ...shared };
    if (item === null || typeof item !== "object") {
      throw new TypeError(`items[${i}] must be a string or an object with a text, not ${item === null ? "null" : typeof item}`);
    }
    return { ...shared, ...stripUndefined(item), text: requireText(item.text, `items[${i}].text`) };
  });
}

const BATCH_ENVELOPE_BYTES = utf8Length(JSON.stringify({ items: [] }));

function utf8Length(text: string): number {
  return new TextEncoder().encode(text).length;
}

/** The verdict for a text the server would not take for its size: it blocks, as an unchecked text must. */
function tooLarge(error: RavelApiError): Verdict {
  return {
    blocked: true,
    flagged: false,
    reasons: [
      {
        stage: "client",
        code: "too_large",
        category: "size",
        detail: `not checked: the server refused the text as too large (${error.code})`,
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

function stripUndefined<T extends object>(value: T): T {
  return Object.fromEntries(Object.entries(value).filter(([, v]) => v !== undefined)) as T;
}

function requireText(text: unknown, name: string): string {
  if (typeof text !== "string") throw new TypeError(`${name} must be a string, not ${typeof text}`);
  return text;
}

function apiError(status: number, json: unknown, requestId: string | undefined, retryAfter: string | null): RavelApiError {
  const error = (json as { error?: { code?: unknown; message?: unknown; request_id?: unknown; details?: unknown } } | undefined)
    ?.error;
  const code = typeof error?.code === "string" ? error.code : `http_${status}`;
  const message = typeof error?.message === "string" ? error.message : `the server answered HTTP ${status}`;
  const id = typeof error?.request_id === "string" ? error.request_id : requestId;
  if (status === 401) return new RavelAuthError(message, { code, status, requestId: id });
  if (status === 503 || status === 504) {
    const seconds = retryAfter !== null && /^\d+$/.test(retryAfter) ? Number(retryAfter) : undefined;
    return new RavelUnavailableError(message, { code, status, requestId: id, retryAfterSeconds: seconds });
  }
  const details = Array.isArray(error?.details)
    ? error.details.filter(
        (d): d is { field: string; message: string } =>
          typeof d?.field === "string" && typeof d?.message === "string",
      )
    : undefined;
  return new RavelApiError(message, { code, status, requestId: id, details });
}

/**
 * The answer for `text`, checked to be a verdict. Anything else is a RavelResponseError, never a verdict that lets
 * text through.
 */
function asVerdict(value: unknown, requestId: string | undefined, text: string): Verdict {
  const v = value as Partial<Verdict> | null;
  const reasons = v?.reasons;
  const valid =
    typeof v === "object" &&
    v !== null &&
    typeof v.blocked === "boolean" &&
    typeof v.flagged === "boolean" &&
    Array.isArray(reasons) &&
    reasons.every(isFinding) &&
    typeof v.sanitized_text === "string" &&
    typeof v.scores === "object" &&
    v.scores !== null &&
    typeof v.version === "string" &&
    typeof v.model_sha === "string" &&
    typeof v.ms === "number" &&
    // A finding that blocks in a verdict that doesn't is not an answer the engine gives.
    v.blocked === reasons.some((f) => f.blocks);
  if (!valid) throw new RavelResponseError("the server's answer is not a verdict", { code: "bad_response", requestId });
  return withUtf16Spans(v as Verdict, text);
}

/**
 * The verdict with each finding's span also in UTF-16 units. The server counts code points in the text that was sent
 * (not in sanitized_text, which has lost any hidden characters); a JavaScript string counts UTF-16 units, so the two
 * differ after any character outside the Basic Multilingual Plane. A span that does not fit the text gets null.
 */
function withUtf16Spans(verdict: Verdict, text: string): Verdict {
  let offsets: number[] | undefined; // offsets[k]: where code point k starts, in UTF-16 units
  const reasons = verdict.reasons.map((finding) => {
    const span = finding.span;
    if (span === null) return { ...finding, spanUtf16: null };
    offsets ??= utf16Offsets(text);
    const [start, end] = span;
    const fits = Number.isInteger(start) && Number.isInteger(end) && 0 <= start && start <= end && end < offsets.length;
    return { ...finding, spanUtf16: fits ? ([offsets[start]!, offsets[end]!] as [number, number]) : null };
  });
  return { ...verdict, reasons };
}

function utf16Offsets(text: string): number[] {
  const offsets = [0];
  let unit = 0;
  for (const character of text) {
    unit += character.length;
    offsets.push(unit);
  }
  return offsets;
}

function isFinding(f: unknown): f is Finding {
  const x = f as Partial<Finding> | null;
  return (
    typeof x === "object" &&
    x !== null &&
    typeof x.stage === "string" &&
    typeof x.code === "string" &&
    typeof x.category === "string" &&
    typeof x.detail === "string" &&
    typeof x.blocks === "boolean" &&
    (x.span === null || (Array.isArray(x.span) && x.span.length === 2 && x.span.every((n) => typeof n === "number")))
  );
}
