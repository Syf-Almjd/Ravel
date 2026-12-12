import {
  RavelApiError,
  RavelAuthError,
  RavelConnectionError,
  RavelError,
  RavelResponseError,
  RavelTimeoutError,
  RavelUnavailableError,
} from "./errors.js";
import type {
  BatchItem,
  CheckOptions,
  Finding,
  Health,
  RavelClientOptions,
  RequestOptions,
  Verdict,
  VersionInfo,
} from "./types.js";

const DEFAULT_TIMEOUT_MS = 5000;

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
    return asVerdict(json, requestId);
  }

  /** Check several texts in one call (at most the server's RAVEL_MAX_BATCH, default 64). Verdicts come in order. */
  async checkBatch(items: ReadonlyArray<string | BatchItem>, options: CheckOptions = {}): Promise<Verdict[]> {
    if (!Array.isArray(items) || items.length === 0) {
      throw new TypeError("items must be a non-empty array");
    }
    const shared = defaults(options);
    const sent = items.map((item, i) =>
      typeof item === "string"
        ? { text: item, ...shared }
        : { ...shared, ...stripUndefined(item), text: requireText(item?.text, `items[${i}].text`) },
    );
    const { json, requestId } = await this.#request("POST", "/v1/check/batch", { items: sent }, options);
    const results = (json as { results?: unknown }).results;
    if (!Array.isArray(results) || results.length !== items.length) {
      throw new RavelResponseError("the server's answer does not hold one verdict per item", {
        code: "bad_response",
        requestId,
      });
    }
    return results.map((v) => asVerdict(v, requestId));
  }

  /** "ok" once the server has loaded its classifier, "starting" before. Rejects when the server can't be reached. */
  async health(options: RequestOptions = {}): Promise<Health> {
    try {
      const { json } = await this.#request("GET", "/v1/health", undefined, options);
      if ((json as Health).status === "ok") return { status: "ok" };
    } catch (error) {
      if (error instanceof RavelUnavailableError && error.status === 503) return { status: "starting" };
      throw error;
    }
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

  async #request(
    method: "GET" | "POST",
    path: string,
    body: unknown,
    options: RequestOptions,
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
      if (!response.ok) throw apiError(response.status, json, requestId, response.headers.get("retry-after"));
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

function stripUndefined<T extends object>(value: T): T {
  return Object.fromEntries(Object.entries(value).filter(([, v]) => v !== undefined)) as T;
}

function requireText(text: unknown, name: string): string {
  if (typeof text !== "string") throw new TypeError(`${name} must be a string, not ${typeof text}`);
  return text;
}

function apiError(status: number, json: unknown, requestId: string | undefined, retryAfter: string | null): RavelApiError {
  const error = (json as { error?: { code?: unknown; message?: unknown; request_id?: unknown } } | undefined)?.error;
  const code = typeof error?.code === "string" ? error.code : `http_${status}`;
  const message = typeof error?.message === "string" ? error.message : `the server answered HTTP ${status}`;
  const id = typeof error?.request_id === "string" ? error.request_id : requestId;
  if (status === 401) return new RavelAuthError(message, { code, status, requestId: id });
  if (status === 503 || status === 504) {
    const seconds = retryAfter !== null && /^\d+$/.test(retryAfter) ? Number(retryAfter) : undefined;
    return new RavelUnavailableError(message, { code, status, requestId: id, retryAfterSeconds: seconds });
  }
  return new RavelApiError(message, { code, status, requestId: id });
}

/** The answer, checked to be a verdict. Anything else is a RavelResponseError, never a verdict that lets text through. */
function asVerdict(value: unknown, requestId: string | undefined): Verdict {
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
  return withUtf16Spans(v as Verdict);
}

/**
 * The verdict with each finding's span also in UTF-16 units. The server counts code points in sanitized_text; a
 * JavaScript string counts UTF-16 units, so the two differ after any character outside the Basic Multilingual
 * Plane. A span that does not fit the text gets null.
 */
function withUtf16Spans(verdict: Verdict): Verdict {
  let offsets: number[] | undefined; // offsets[k]: where code point k starts, in UTF-16 units
  const reasons = verdict.reasons.map((finding) => {
    const span = finding.span;
    if (span === null) return { ...finding, spanUtf16: null };
    offsets ??= utf16Offsets(verdict.sanitized_text);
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
