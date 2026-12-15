# ravel-security for TypeScript

A client for the Ravel check engine's HTTP server. It checks a user's prompt, a retrieved document or a model's reply, and returns the same verdict as `ravel.check()` in Python.

- No runtime dependencies. It uses the global `fetch`.
- Node 18 or newer.
- ES module and CommonJS builds, with types.

The client needs the server running: `pip install "ravel-security[server]"` and then `ravel-security serve`, or the Docker image `ghcr.io/syf-almjd/ravel-security`. [docs/engine.md](https://github.com/Syf-Almjd/Ravel/blob/main/docs/engine.md) explains both, and covers what the checks catch and what they don't. [docs/for-agents.md](https://github.com/Syf-Almjd/Ravel/blob/main/docs/for-agents.md) gives step-by-step instructions for adding the checks to a copilot.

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
// checkMany sends any number of passages in batches the server accepts.
const verdicts = await ravel.checkMany(passages, { policy: "documents" });

// The model's reply.
const reply = await ravel.check(answer, { direction: "output" }).catch(failClosed);
```

## API

`new RavelClient({ baseUrl, apiKey?, timeoutMs? = 5000, fetch? })`. Every optional field also takes `undefined`, so `apiKey: process.env.RAVEL_API_KEY` compiles with `exactOptionalPropertyTypes` on.

| Method | Answers |
|---|---|
| `check(text, { direction?, policy?, signal?, requestId? })` | `Verdict` |
| `checkBatch(items, { direction?, policy?, signal?, requestId? })` | `Verdict[]` in order, from one request. An item is a string or `{ text, direction?, policy? }`. At most 64 items and 1 MiB of JSON, the server's default limits |
| `checkMany(items, { direction?, policy?, maxBatch? = 64, maxBodyBytes? = 786432, signal?, requestId? })` | `Verdict[]` in order, for any number of items. See below |
| `checkStream(chunks, { policy?, maxHoldChars? = 400, contextChars? = 256, maxReplyBytes? = 65536, signal?, requestId? })` | An async generator of events for a reply that streams. See below |
| `health()` | `{ status: "ok" }`, or `{ status: "starting" }` while the server loads its classifier. Any other answer, such as a 503 from a proxy, rejects |
| `version()` | `{ version, model_sha, api: "v1" }` |

`direction` is `"input"` (the default) or `"output"`. `policy` takes one of two forms:

- a preset, `"default"` or `"documents"`;
- an object with an optional `base` preset and the fields of `ravel.Policy` that differ from it, such as `{ base: "documents", classifier_threshold: 0.3 }`, or `{ base: "documents", indirect_blocks: true }` to block on an instruction written into a passage for a model (category `indirect_injection`), which both presets only flag.

A misspelt field is a compile error, and the server refuses it as well.

`Verdict` has the same fields as the Python one:

- `blocked`, `flagged`;
- `reasons: Finding[]`, each with `stage`, `code`, `category`, `detail`, `span`, `spanUtf16` and `blocks`;
- `sanitized_text`;
- `scores.classifier_safe`;
- `version`, `model_sha`, `ms`.

A finding's `detail` can quote the text, so don't log it.

**Spans.** `span` is `[start, end)` in the text you sent, not in `sanitized_text`, counted in Unicode code points, as the server and Python count. A JavaScript string counts UTF-16 units, and the two differ once an emoji or another character outside the Basic Multilingual Plane comes first. The client adds `spanUtf16`, the same place in UTF-16 units, so `text.slice(...finding.spanUtf16)` is what matched. Both are `null` for a finding with no place.

### checkMany

`checkMany` checks any number of texts, in as many requests as it takes, one after the other:

- A request holds at most `maxBatch` texts and `maxBodyBytes` of JSON, counted in UTF-8 bytes. The defaults fit a server with the default `RAVEL_MAX_BATCH` and `RAVEL_MAX_BODY_BYTES`.
- A request the server still refuses as too large (413) is split in two and sent again.
- A text the server refuses as too large on its own (over `RAVEL_MAX_TEXT_BYTES`, 64 KiB by default) gets a verdict that blocks, with one finding of stage `"client"`, code `"too_large"` and category `"size"`, and an empty `sanitized_text`. It is never forwarded unchecked, and it is not mistaken for an outage.
- Any other error rejects the whole call. Catch it with `failClosed`.

### checkStream

A check can't take back text already on screen, so `checkStream` shows a streamed reply a sentence at a time, each piece only after it has passed:

```ts
for await (const event of ravel.checkStream(modelStream)) {
  if (event.type === "text") send(event.text);              // checked: show it
  else if (event.type === "blocked") takeDown(event.shown);   // stopped: take down what was shown
  // "done": event.verdict is the whole reply's verdict
}
```

- A piece ends where a sentence ends, or after `maxHoldChars` with no sentence end. It is checked on its own and after the last `contextChars` visible characters of the text already shown (whitespace, hidden characters and combining marks don't count), in one request, as a reply.
- When the reply is complete it is checked once more as a whole. A match spanning more than `contextChars` visible characters is found only then, after every piece was shown, so on `blocked` always take the reply down: `shown` is what was shown.
- A reply longer than `maxReplyBytes` (UTF-8) stops with `blocked`, code `reply_too_large`, before more of it is shown. The default is the server's default `RAVEL_MAX_TEXT_BYTES`, so the whole reply's check fits; raise both together.
- A failed check is a `blocked` event with a `failClosed` verdict, never an error. It rejects only for a wrong argument, an error from `chunks`, or an aborted `signal`.
- Stopping, or leaving the loop early, closes `chunks`, which cancels the model's stream.

More: [docs/engine.md](../../docs/engine.md#a-streamed-reply).

## Errors

Every failure is a `RavelError` with a `code`. It also has a `status` and a `requestId` when the server answered.

| Class | When |
|---|---|
| `RavelAuthError` | 401: no API key, or the wrong one |
| `RavelUnavailableError` | 503 (`starting`, `overloaded`, `shutting_down`) or 504 (`timeout`). Has `retryAfterSeconds` |
| `RavelApiError` | Any other error answer: 422 `invalid_request`, 413 `text_too_large`, `batch_too_large`, ... For a 422, `details` lists each field that is not valid, as `{ field, message }` |
| `RavelTimeoutError` | No answer within `timeoutMs` |
| `RavelConnectionError` | The server can't be reached. The cause is in `cause` |
| `RavelResponseError` | A 2xx answer that is not a verdict, such as a proxy's page. The client never turns it into a verdict |

A wrong argument is a `TypeError`. A call cancelled through `signal` rejects with the signal's reason. The client does not follow redirects: a redirect is a `RavelConnectionError`, so a text is never sent on to another address.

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
