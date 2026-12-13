# Changelog

The changes to the Ravel platform: the server (`backend/`) and the web app (`frontend/`). The version is the server's (`version` in `backend/app.py`). Each entry names the pull request that made it.

## Unreleased

### What the product says (#13)
- The security policy holds only the thresholds the server applies. Saving a policy with any other setting is refused, naming those settings; a policy file that has them still has its thresholds applied at startup, with a warning.
- Queries and chats no longer report a time to first token, which was never measured. The query request has no `bypass_guard` field; `/api/query/raw`, for admins, asks the model without the safety layers.
- The settings page no longer has API keys or team invitations, which were made in the browser and never reached the server. The dashboard's threat map is labelled as a demo with made-up events.
- The README describes each pipeline stage as the code runs it and states no latency figures; the docs page shows `ravel-security`, the checks as a library, with its install from GitHub until its first release on PyPI and npm.
- The root project is `ravel-platform` 2.0.0, the server's version, and SECURITY.md supports 2.x.

### Operations (#13)
- `RAVEL_DATA_DIR` sets where the server writes its database, signing key, security policy and knowledge store (default `backend/data`). The security policy is no longer a tracked file.
- The server logs through the `ravel` logger. Settings that nothing read are removed.
- Every backend requirement is bounded below its next major version; the unused langchain packages are removed.
- CI pins its actions by commit, type-checks the frontend and audits its dependencies; Dependabot proposes updates.

### Server clean-up (#12)
- A connection that sends no request within 10 seconds is closed, and idle connections no longer count against the requests the server answers.
- A request is authenticated before it takes a database place or a place with the model. One account may have at most 3 prompts waiting on the model, and a chat gives its place back once its answer is saved.
- One address has at most 2 chunked bodies read at once.
- The server needs uvicorn 0.36.0 or later, the first release that loads its protocol; CI also tests the backend on the oldest dependencies it allows.
- A body with a declared length has 10 seconds to arrive, and is read before any route runs, so no route takes a database place while it waits.
- One account, or one address for a login or a registration, holds at most 10 of the 100 database places.
- The server keeps its connections below its open-files limit (less 512), closing the oldest idle one first; `docker-compose.yml` raises the limit to 65,536.
- Registration is closed by default once there is an admin account, until the admin opens it.
- A prompt over 65,536 characters is answered 422; the Ravel checks of a prompt run in worker threads, at most 4 at once.
- Findings that flag a prompt without blocking it, such as `passage_instruction`, are returned in `flagged`, kept in the request's metrics and counted.

## Earlier

### Server concurrency (#9)
- Database work and password hashing run in worker threads. At most 100 requests use the database at once and 20 wait on the model; past them, 503 with `Retry-After`.
- Requests made at the same moment that would add the same row are answered as if they came one after another.
- Chunked bodies are read with a deadline and a bound, and the limits per address count an IPv6 address as its /64 network.

### Server hardening, second part (#8)
- The admin settings are enforced, a request may name only a model the admin allows, and the API's documentation is served only when `RAVEL_API_DOCS` is true.
- Failed logins make an account wait without keeping the owner out; a new password ends the account's other sessions.
- No request body over 1 MiB is read.

### Server hardening (#7)
- Every API route needs a login, and the admin routes an admin. The admin account comes from the deployment.
- The model server's address comes from the deployment, browsers may call the API only from listed origins, and chat messages are escaped.

### The checks as a package (#6)
- The sanitizer and the guard became `ravel-check` (`packages/ravel-check`), one `check()` call with no server and no model call.

### Before
- #1 to #5: the first pipeline, the test suite, the frontend and the project's open-source files.
