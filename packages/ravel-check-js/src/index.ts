/**
 * TypeScript client for the Ravel check engine: check a user's prompt, a retrieved document or a model's reply over
 * HTTP, and get back the same verdict as `ravel.check()` in Python.
 *
 *   const ravel = new RavelClient({ baseUrl: "http://127.0.0.1:8080", apiKey: process.env.RAVEL_API_KEY });
 *   const verdict = await ravel.check(prompt).catch(failClosed);
 *   if (verdict.blocked) refuse();
 *   else send(verdict.sanitized_text);
 */
import { RavelError } from "./errors.js";
import type { Verdict } from "./types.js";

export { RavelClient } from "./client.js";
export {
  RavelApiError,
  RavelAuthError,
  RavelConnectionError,
  RavelError,
  RavelResponseError,
  RavelTimeoutError,
  RavelUnavailableError,
} from "./errors.js";
export type {
  BatchItem,
  CheckManyOptions,
  CheckOptions,
  Direction,
  Finding,
  Health,
  Policy,
  PolicyFields,
  PolicyPreset,
  RavelClientOptions,
  RequestOptions,
  Verdict,
  VersionInfo,
} from "./types.js";

/**
 * A verdict that blocks, for when there is no verdict: the server is down, overloaded, slow, or answered something
 * that is not a verdict. Use it so that an error never lets a text through:
 *
 *   const verdict = await ravel.check(text).catch(failClosed);
 *
 * Its one finding has stage "client", code "check_failed" and category "unavailable", and its detail names the
 * error's code. `sanitized_text` is "", so nothing is forwarded by mistake. It blocks on every error, a wrong
 * argument included, so log the error's `code` first if you want to see why.
 */
export function failClosed(error: unknown): Verdict {
  const code = error instanceof RavelError ? error.code : error instanceof Error ? error.name : "unknown";
  return {
    blocked: true,
    flagged: false,
    reasons: [
      {
        stage: "client",
        code: "check_failed",
        category: "unavailable",
        detail: `no verdict: the check failed (${code})`,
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
