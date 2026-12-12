# ravel-security for TypeScript

A client for the Ravel check engine's HTTP server. It checks a user's prompt, a retrieved document or a model's reply, and returns the same verdict as `ravel.check()` in Python.

- No runtime dependencies. It uses the global `fetch`.
- Node 18 or newer.
- ES module and CommonJS builds, with types.

The client needs the server running: `pip install "ravel-security[server]"` and then `ravel-security serve`, or the Docker image `ghcr.io/syf-almjd/ravel-security`. [docs/engine.md](https://github.com/Syf-Almjd/ravel/blob/main/docs/engine.md) explains both, and covers what the checks catch and what they don't. [docs/for-agents.md](https://github.com/Syf-Almjd/ravel/blob/main/docs/for-agents.md) gives step-by-step instructions for adding the checks to a copilot.

```bash
npm install ravel-security
```

```ts
import { RavelClient, failClosed } from "ravel-security";

const ravel = new RavelClient({
  baseUrl: process.env.RAVEL_URL ?? "http://127.0.0.1:8080",
  apiKey: process.env.RAVEL_API_KEY,
  timeoutMs: 2000,
});

// A user's prompt. No verdict (server down, slow, overloaded) counts as blocked.
const verdict = await ravel.check(prompt).catch(failClosed);
if (verdict.blocked) throw new Error(`refused: ${verdict.reasons.map((r) => r.category).join(", ")}`);
const answer = await callModel(verdict.sanitized_text);          // forward the cleaned text, not the original

// Retrieved documents: the documents policy blocks only injection markers and flags the rest.
const verdicts = await ravel.checkBatch(passages, { policy: "documents" });

// The model's reply.
const reply = await ravel.check(answer, { direction: "output" }).catch(failClosed);
```

## API

`new RavelClient({ baseUrl, apiKey?, timeoutMs? = 5000, fetch? })`

| Method | Answers |
|---|---|
| `check(text, { direction?, policy?, signal?, requestId? })` | `Verdict` |
| `checkBatch(items, { direction?, policy?, signal?, requestId? })` | `Verdict[]` in order. An item is a string or `{ text, direction?, policy? }`. At most 64 items, the server's default limit |
| `health()` | `{ status: "ok" }`, or `{ status: "starting" }` while the server loads its classifier |
| `version()` | `{ version, model_sha, api: "v1" }` |

`direction` is `"input"` (the default) or `"output"`. `policy` takes one of two forms:

- a preset, `"default"` or `"documents"`;
- an object with an optional `base` preset and the fields of `ravel.Policy` that differ from it, such as `{ base: "documents", classifier_threshold: 0.3 }`.

A misspelt field is a compile error, and the server refuses it as well.

`Verdict` has the same fields as the Python one:

- `blocked`, `flagged`;
- `reasons: Finding[]`, each with `stage`, `code`, `category`, `detail`, `span` and `blocks`;
- `sanitized_text`;
- `scores.classifier_safe`;
- `version`, `model_sha`, `ms`.

A finding's `detail` can quote the text, so don't log it.

## Errors

Every failure is a `RavelError` with a `code`. It also has a `status` and a `requestId` when the server answered.

| Class | When |
|---|---|
| `RavelAuthError` | 401: no API key, or the wrong one |
| `RavelUnavailableError` | 503 (`starting`, `overloaded`) or 504 (`timeout`). Has `retryAfterSeconds` |
| `RavelApiError` | Any other error answer: 422 `invalid_request`, 413 `text_too_large`, `batch_too_large`, ... |
| `RavelTimeoutError` | No answer within `timeoutMs` |
| `RavelConnectionError` | The server can't be reached. The cause is in `cause` |
| `RavelResponseError` | A 2xx answer that is not a verdict, such as a proxy's page. The client never turns it into a verdict |

A wrong argument is a `TypeError`. A call cancelled through `signal` rejects with the signal's reason.

## Fail closed

`failClosed(error)` returns a verdict that blocks:

- `blocked: true`, with one finding (`stage: "client"`, `code: "check_failed"`, `category: "unavailable"`);
- an empty `sanitized_text`, so nothing is forwarded by mistake.

Use it as `.catch(failClosed)` on every check, so that an error never lets a text through. It blocks on any error, a wrong argument included. To see why a check failed, log the error's `code` before you call it:

```ts
const verdict = await ravel.check(text).catch((error) => {
  logger.warn({ code: error?.code, requestId: error?.requestId }, "ravel check failed");
  return failClosed(error);
});
```

Call the client from server-side code only. In a browser, the page would hold the API key.

## Develop

```bash
npm ci
npm test                    # build, type-check, and test against a mock server
RAVEL_URL=http://127.0.0.1:8080 RAVEL_API_KEY=... npm run test:integration   # against a running server
```

MIT licensed.
