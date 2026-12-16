# Operating Ravel

Operator notes for the Ravel platform (the gateway server and web app), moved here from the README so the front page stays short. The server is configured by environment variables, set where it is deployed.

## Contents

- [Behind a reverse proxy](#behind-a-reverse-proxy)
- [After upgrading an existing deployment](#after-upgrading-an-existing-deployment)
- [What users and operators will notice](#what-users-and-operators-will-notice)
- [Configuration](#configuration)

## Behind a reverse proxy

The limits per client address (5 login attempts a minute, 2 chunked bodies read at once, 10 database places for logins and registrations) need each client's own address. Behind a reverse proxy the app sees the proxy's address on every request, so all clients would share one address's limits, unless the app trusts the proxy:
1. Have the proxy set `X-Forwarded-For` to the client's address.
2. Set `FORWARDED_ALLOW_IPS` to the address the proxy's connections come from, as the app sees it, before `docker compose up` (a comma-separated list of addresses or networks), for example `export FORWARDED_ALLOW_IPS=172.18.0.1`. To find that address, send a request through the proxy and read the address at the start of its line in `docker compose logs ravel`. The default, `127.0.0.1`, fits only a proxy on the same machine as a server run without Docker, where `--forwarded-allow-ips` on the uvicorn command line does the same.
3. Don't set it to `*` unless nothing but the proxy can reach the app: any client could then claim any address.

## After upgrading an existing deployment

1. Rotate the token signing key: set a new `RAVEL_JWT_SECRET` of 32 characters or more, or delete the old key file so that a new one is written (`docker compose exec ravel rm /app/backend/data/.secret_key`, then `docker compose restart ravel`; without Docker, delete `backend/data/.secret_key` and restart the server). Everyone logs in again.
2. Review the admin accounts on the Admin page, and set any account that should not be an admin back to a user.
3. Install the backend's dependencies again (`pip install -r backend/requirements.txt`), or rebuild the image with `docker compose up -d --build`: the server needs FastAPI 0.166.0 or later and uvicorn 0.36.0 or later.
4. Open the Admin page and check each setting, then save. The server now enforces them, and a stored value it can't read shows as off or 0 until it is saved again.
5. Without Docker, in a git checkout whose admin saved a security policy: `backend/data/security_policy.yaml` is no longer tracked, so `git pull` stops on it. Keep it, pull, and put it back:
   ```bash
   cp backend/data/security_policy.yaml ../security_policy.yaml.saved
   git checkout -- backend/data/security_policy.yaml
   git pull
   cp ../security_policy.yaml.saved backend/data/security_policy.yaml   # or into $RAVEL_DATA_DIR, if you set it
   ```
   At startup the server applies the policy's thresholds, removes the settings it does not apply from the file, and logs which ones it removed. With Docker, the policy is in the data volume and needs nothing.
6. Registration is now closed by default once there is an admin account. If new users should be able to register, open it on the Admin page ("Registration enabled") and save; a deployment whose admin had already saved the setting keeps it.

## What users and operators will notice

For users:
- After 5 failed logins on an account in 15 minutes, the next attempt from an address that has failed on it waits, from 1 second up to 5 minutes (see [Login limits](#configuration)).
- A browser you have logged in from before waits only from 100 failed logins on an account, not from 20, when they come from elsewhere. Logging in or registering sets a `ravel_device` cookie for this; logging out clears it, and a new password ends every such cookie given before it.
- Changing your password logs out your other sessions; the one you changed it in stays. A wrong current password counts as a failed login.
- When the server can't end a session at logout, the app says so and asks whether to log out of this browser anyway.
- A link to a chat that carries a prompt puts it in the input box; you send it yourself.
- The model menus list only the models the admin allows.
- When the model can't answer, the reply is a plain message with a request id to pass on to the operator.
- New conversations and memories stop at the admin's limits, with a message saying so. Registration is closed (403) unless the admin opens it, or there is no admin account yet.
- A memory import whose `[importance: …]` is not a number from 0 to 1 is refused, naming the line, and nothing from the file is saved.
- An email address longer than 254 characters is refused (422) at registration and login.

For operators:
- A request body over 1 MiB is answered 413 before any route runs, whatever the method: at once when it declares its length, and as soon as it passes the limit when it is chunked. `RAVEL_MAX_BODY_BYTES` can lower the limit.
- `/docs`, `/redoc` and `/openapi.json` are off unless `RAVEL_API_DOCS=true`.
- The admin settings are enforced, a request can name only an allowed model (by default only the default model), and the Admin page's guard threshold field is gone: the threshold is set in the security policy. An unknown setting or a value that is not valid is answered 400.
- When `RAVEL_ADMIN_EMAIL` names an existing account that is not an admin, the server logs a warning, and it does not start if there is no admin account at all.
- An error while asking the model is logged with its request id; the caller gets only the id.
- `GET /api/health` asks Ollama at most once every 10 seconds, names no model (`GET /api/models` names the default model to a logged-in caller), and uses no database connection, so it answers while the server is busy.
- Database work and password hashing run in worker threads, never on the server's event loop, so the server keeps answering under load and stops promptly on SIGTERM. The login limits and the account limits hold for requests handled at the same time.
- At most 100 requests use the database at once, no more than 10 of them from one account (or, for a login or a registration, from one address), and at most 20 wait on the model, no more than 3 of them from one account; another is answered 503 with `Retry-After: 5`. A request whose session turns out to be ended or suspended gives its database place back as it is refused. A request is authenticated, and a login or registration counted against its address's attempts, before it takes either place. A request that waits on the model holds no database connection meanwhile, so the others keep being answered while the model is busy, and a chat gives its place back once its answer is saved, before the memories are taken from it.
- A chunked request body has 10 seconds to arrive, or the request is answered 408; at most 20 are read at once, no more than 2 from one address (an IPv6 /64), and a request with another is answered 503. No route runs for a body that never ends.
- The image runs uvicorn with `--http server_protocol:Protocol --timeout-keep-alive 5`, and so does `python app.py`; use the same when you run uvicorn yourself. A connection that has not sent a request's headers within 10 seconds is closed, and one idle after an answer within 5. There is no limit on connections (`--limit-concurrency`): it counts idle connections, so they could keep every request out; the server's own limits bound the work instead. The server keeps at most its open-files limit less 512 connections open (half the limit, when that is more), so that it always has file handles left: past that, a new connection closes the oldest one on which no request is being answered. `docker-compose.yml` sets the limit to 65,536 (`ulimits: nofile`); without Docker, raise it (`ulimit -n`) before starting the server.
- Requests made at the same moment that would add the same row (one email registered twice, one new conversation, a setting saved for the first time) are answered as if they came one after another, never 500.
- A memory's importance is a number from 0 to 1 everywhere: the API answers 422 to any other, including NaN, Infinity, true and false. A 422 response lists what was wrong but does not repeat the value sent.
- The per-address login limits count an IPv6 client by its /64 network.
- `POST /api/benchmark` runs on the admin's default model.
- A query or chat prompt longer than 65,536 characters is answered 422 before it is checked. The Ravel checks of a prompt run in worker threads, at most 4 at once, so the server keeps answering other requests while a long prompt is checked. A finding that only flags a prompt (an instruction written into a passage, `passage_instruction`, or hidden characters, for example) does not stop it: the prompt goes on to the model, and the finding's code is returned in `flagged`, kept in the request's metrics and counted on the dashboard and in Prometheus (`sentinel_findings_flagged_total`).

## Configuration

The server is configured by environment variables, set where it is deployed.

| Variable | Default | What it sets |
|---|---|---|
| `RAVEL_ADMIN_EMAIL`, `RAVEL_ADMIN_PASSWORD` | none | The admin account, made at startup if no account has that email. Without them there is no admin (registering always makes a user) and the server says so at startup; with only one of the two it does not start. An existing account with that email is left as it is: when it is not an admin, the server logs a warning, and when there is also no admin account, it does not start (set another email). |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | The Ollama server every query, chat and health check calls. A request can name only a model the admin allows on it (see Admin settings), never another address. |
| `RAVEL_JWT_SECRET` | a key file | The key that signs login tokens, 32 characters or more. Without it the server writes one to `.secret_key` in the data directory, readable by the server's user only. |
| `RAVEL_DATA_DIR` | `backend/data` | Where the server writes its database (`ravel.db`), its token signing key (`.secret_key`), the security policy (`security_policy.yaml`, written with the default policy on first use) and the knowledge store (`chroma_db`). Give an absolute path. To move an existing deployment, stop the server and move those four from `backend/data` into the new directory: the server does not start while any of them is still in `backend/data` and not in the new directory. |
| `RAVEL_CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | The web origins, other than the server's own, whose pages may call the API from a browser. The built frontend is served by the server itself and needs none. A wildcard is refused. |
| `HOST`, `PORT` | `127.0.0.1`, `8000` | Where `python app.py` listens. |
| `RAVEL_API_DOCS` | off | Set to `true` to serve the API's own documentation at `/docs`, `/redoc` and `/openapi.json`. Off, those addresses serve the web app like any other page. |
| `RAVEL_MAX_BODY_BYTES` | `1048576` (1 MiB) | The largest request body the server reads, JSON or upload, in bytes. A request that declares a larger body (`Content-Length`) is answered 413 before any route runs or any of the body is read; a body sent without a length (chunked) is read up to the limit before any route runs, and answered 413 once it passes it, or 408 when it has not all come within 10 seconds. It can be set lower, from 1 byte, but not higher: 1 MiB holds the largest memory import (1 MB) with its form fields. |

**Login limits.** One client address can make 5 login attempts a minute; the next is answered 429. An IPv6 address counts as its /64 network here and below. On each account, failed logins are counted for 15 minutes. After 5 of them, the next attempt has to wait 1 second after the last failure, and the wait doubles with each new failure, up to 5 minutes; an attempt that comes sooner is answered 429 with a `Retry-After` header, and its password is not checked. An address that has had no failed login on that account in those 15 minutes does not wait, so failed logins from somewhere else don't keep the owner out. Once an account has had 20 failed logins in 15 minutes, every address waits, except a browser that has logged in to that account before, which waits from 100: a login (or registering) gives the browser a device cookie, `ravel_device`, which names the account and is signed with the server's secret and the account's password hash (HttpOnly, SameSite=Strict, sent only to `/api/auth`, Secure over HTTPS, kept for a year). Logging out clears it, and a new password ends every cookie given before it; the browser that set the password gets a new one. With the cookie, the browser also waits if its own address has failed on the account, and its address still has 5 attempts a minute. Attempts made at the same time are counted as if they came one after another. An email with no account is counted and answered the same way, and every spelling of an email (case, surrounding spaces) counts on the same account; the server keeps a hash of the email for this, never the email. A password change (`PUT /api/auth/me`) checks the current password under the same limits, and a wrong one counts as a failed login on the account.

**Admin settings.** On the Admin page, an admin sets whether new accounts can register (when closed, registering is answered 403; until the admin saves this setting, registration is open only while there is no admin account), the most conversations and the most memories one account can have (1 to 100,000; at the limit a new conversation or memory is answered 403, and an import or the memories taken from chats stop there), whether memories are taken from chats, the default model, which a request that names no model is sent to, and the other models a request may name (up to 20; by default none, so only the default model). A request that names any other model is answered 400, admins' requests included. A setting the server doesn't know, or a value that isn't valid, is answered 400 and nothing is saved. The guard's threshold is set in the security policy.

An account that is not an admin can send 20 prompts a minute to the model, through `/api/query` and `/api/chat` together. The counts are kept in the server process, so run one process, and when the server is behind a reverse proxy tell uvicorn which proxy to trust for the client address (`--forwarded-allow-ips`, or the `FORWARDED_ALLOW_IPS` environment variable, which `docker-compose.yml` passes on).
