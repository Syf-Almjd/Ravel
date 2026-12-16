/**
 * TypeScript client for the Ravel check engine: check a user's prompt, a retrieved document or a model's reply over
 * HTTP, and get back the same verdict as `ravel.check()` in Python.
 *
 *   const ravel = new RavelClient({ baseUrl: "http://127.0.0.1:8080", apiKey: process.env.RAVEL_API_KEY });
 *   const verdict = await ravel.check(prompt).catch(failClosed);
 *   if (verdict.blocked) refuse();
 *   else send(verdict.sanitized_text);
 */
export { RavelClient } from "./client.js";
export { failClosed } from "./fail.js";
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
  CheckStreamOptions,
  Direction,
  Finding,
  Health,
  Policy,
  PolicyFields,
  PolicyPreset,
  RavelClientOptions,
  RequestOptions,
  StreamEvent,
  Verdict,
  VersionInfo,
} from "./types.js";
