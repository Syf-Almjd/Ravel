# Ravel: Enterprise Zero-Trust Security Gateway for LLM Agents

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![CI](https://github.com/Syf-Almjd/Ravel/actions/workflows/ci.yml/badge.svg)](https://github.com/Syf-Almjd/Ravel/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Nuxt 4 / Vue 3](https://img.shields.io/badge/frontend-Nuxt%204%20%7C%20Vue%203-00DC82.svg)](https://nuxt.com/)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)

> **Check the prompts sent to a small language model, and score its answers, without a second model call.**

**Only need the checks?** Ravel's check engine is a package of its own, `ravel-security`. It comes as a Python library, an HTTP server with a Docker image, and a TypeScript client. Read [docs/engine.md](docs/engine.md). If you are a coding agent adding it to an app, follow [docs/for-agents.md](docs/for-agents.md).

Ravel is a runtime security platform for Small Language Models (SLMs) and the agents built on them. Many AI guardrails ask a second LLM to judge each request (LLM-as-a-judge), which adds a model call to every request.

Ravel takes another approach, **Selective Compute Defense-in-Depth**: a multi-stage pipeline of heuristics and a calibrated classifier that runs before the model, asks the model to reason step by step (Chain-of-Thought) only when a query looks complex, and scores the answer afterwards.

---

## 🛡️ Architecture & Pipeline Flow

```mermaid
flowchart LR
    A[User Query] --> B[Sanitizer]
    B --> C[GUARD-SLM]
    C -->|Blocked| Z[Deflected Response]
    C -->|Safe| D[EASE Router]
    D -->|Direct / CoT| E[D-RAG Retrieval]
    E --> F[SLM Inference]
    F --> G[DoLa check]
    G --> H[RIS score]
    H --> I[Scored Output]
```

### Defense-in-Depth Pipeline Layers

| Stage | Component | What it does |
|---|---|---|
| **1** | **Sanitizer** | Removes invisible (zero-width) characters, reads nine look-alike letters (six Cyrillic, three fullwidth) as English ones, finds known injection phrases and chat-template markers, and checks the input's size. |
| **2** | **GUARD-SLM** | A keyword blocklist, then a calibrated linear SVM (`LinearSVC` + `CalibratedClassifierCV`) on TF-IDF features. |
| **3** | **EASE Router** | Scores how complex a query looks (its length, questions, conditions, steps and clauses) and sends it to the model directly or with a Chain-of-Thought (CoT) prompt. |
| **4** | **D-RAG** | Adds the fact cards from ChromaDB whose relevance to the query passes a threshold to the prompt. |
| **5** | **Inference Engine** | The model's answer, from the Ollama server the deployment names. |
| **6** | **DoLa check** | Named after Decoding by Contrasting Layers, but it does not contrast the model's layers. After the answer is generated, it counts the words that look uncertain (hedging words, numbers, long words), as Ollama returns no per-token probabilities, and flags the answer when too many are. |
| **7** | **RIS score** | The Response Integrity Score, 0.00 to 1.00: the guard's verdict, the overlap of the answer's words with the fact cards, the DoLa check and the answer's length, weighted. It is a heuristic score, not a check of meaning. |

Each stage's time is measured for every request and returned in `pipeline_trace.stage_latencies_ms`; this README states no figures for it.

---

## ✨ Enterprise Features

- **Long-Term Agent Memory Bank**: Each account's memories, kept in the database and put into prompts by importance (0.0–1.0) and recency, with duplicates skipped and Markdown export/import.
- **Enterprise RBAC & Auth**: Secure JWT-based authentication with cryptographic JTI session tracking, user roles (`admin` vs. `user`), and zero-trust instant session revocation.
- **Dynamic Policy Hot-Reloading**: A YAML security policy (`security_policy.yaml` in the data directory) whose thresholds are applied as soon as an admin saves it, without a restart. A setting the server does not apply is refused.
- **Telemetry**: Prometheus metrics (`/api/metrics/prometheus`, for admins) and a request history with each stage's time, the end-to-end time and whether the request was blocked.
- **Nuxt 4 single-page app**: A dashboard with latency charts and the request history, chat, persona templates, memories and security logs. The dashboard's threat map is a demo with made-up events, and says so.

---

## 🚀 Quick Start

### Option A: Docker Compose (Recommended)

Run the entire stack (Ravel Gateway + Ollama) with a single command:

```bash
# The admin account is made at startup from these two settings; registering never makes an admin
export RAVEL_ADMIN_EMAIL=you@example.com
export RAVEL_ADMIN_PASSWORD='a passphrase of 8 characters or more'

docker compose up -d --build
```

Access the web interface at **`http://localhost:8000`**. The stack is published on this machine only; to serve other machines, put a TLS-terminating proxy in front of it. See [Configuration](#-configuration).

Pull an SLM model into the Ollama container:
```bash
docker compose exec ollama ollama pull gemma3:1b
```

#### Behind a reverse proxy
The limits per client address (5 login attempts a minute, 2 chunked bodies read at once, 10 database places for logins and registrations) need each client's own address. Behind a reverse proxy the app sees the proxy's address on every request, so all clients would share one address's limits, unless the app trusts the proxy:
1. Have the proxy set `X-Forwarded-For` to the client's address.
2. Set `FORWARDED_ALLOW_IPS` to the address the proxy's connections come from, as the app sees it, before `docker compose up` (a comma-separated list of addresses or networks), for example `export FORWARDED_ALLOW_IPS=172.18.0.1`. To find that address, send a request through the proxy and read the address at the start of its line in `docker compose logs ravel`. The default, `127.0.0.1`, fits only a proxy on the same machine as a server run without Docker, where `--forwarded-allow-ips` on the uvicorn command line does the same.
3. Don't set it to `*` unless nothing but the proxy can reach the app: any client could then claim any address.

#### After upgrading an existing deployment
1. Rotate the token signing key: set a new `RAVEL_JWT_SECRET` of 32 characters or more, or delete the old key file so that a new one is written (`docker compose exec ravel rm /app/backend/data/.secret_key`, then `docker compose restart ravel`; without Docker, delete `backend/data/.secret_key` and restart the server). Everyone logs in again.
2. Review the admin accounts on the Admin page, and set any account that should not be an admin back to a user.
3. Install the backend's dependencies again (`pip install -r backend/requirements.txt`), or rebuild the image with `docker compose up -d --build`: the server needs FastAPI 0.164.0 or later and uvicorn 0.36.0 or later.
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

#### What users and operators will notice
For users:
- After 5 failed logins on an account in 15 minutes, the next attempt from an address that has failed on it waits, from 1 second up to 5 minutes (see [Login limits](#-configuration)).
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

---

### Option B: Local Development Setup

#### 1. Prerequisites
- **Python 3.11+**
- **Node.js 20+** and **npm**
- **Ollama** ([Download](https://ollama.com/download))

#### 2. Backend Setup
```bash
# Clone the repository
git clone https://github.com/Syf-Almjd/Ravel.git
cd Ravel

# Create and activate virtual environment
python3.11 -m venv .venv
source .venv/bin/activate

# Install dependencies and Ravel's checks (the ravel-security package in packages/ravel-check, which carries the guard model)
pip install -r backend/requirements.txt ./packages/ravel-check
pip install pytest pytest-asyncio httpx ruff

# Seed Vector DB (the guard model ships inside ravel-security; there is nothing to train)
python backend/scripts/seed_chromadb.py
python backend/scripts/generate_templates.py

# Launch FastAPI server (set RAVEL_ADMIN_EMAIL and RAVEL_ADMIN_PASSWORD first to have an admin account)
cd backend
uvicorn app:app --reload --port 8000 --http server_protocol:Protocol --timeout-keep-alive 5
```

#### 3. Frontend Setup
```bash
cd frontend
npm install

# For local development with hot-reload
npm run dev -- --port 3000

# Or compile static production assets for FastAPI
npm run generate
```

---

## 🧪 Testing & Code Quality

Automated tests cover authentication, memory persistence, the pipeline's stages and the REST endpoints; CI runs them on every pull request:

```bash
# Run backend test suite (isolated SQLite fixtures)
pytest backend/tests/ -v

# Run frontend tests
cd frontend && npm test && cd ..

# Run Python linting and code style verification, over the whole repository
ruff check .

# Verify Nuxt static generation
cd frontend && npm run generate
```

---

## 🔧 Configuration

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

---

## 📡 REST API Reference

Every route under `/api` needs `Authorization: Bearer <jwt_token>`, except `GET /api/health`, `POST /api/auth/register` and `POST /api/auth/login`. Routes marked **admin** need an admin's token.

### Authentication & Users
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/auth/register` | Register a new user (email of at most 254 characters, password of 8 characters to 72 bytes; a longer email is answered 422) |
| `POST` | `/api/auth/login` | Authenticate user credentials and receive JWT bearer token (a longer email than 254 characters is answered 422) |
| `GET` | `/api/auth/me` | Fetch active user profile and role |
| `PUT` | `/api/auth/me` | Change the display name, or the password (with `current_password`); a new password ends every other session of the account and every device cookie given before it; the session that made the change stays, and its browser gets a new device cookie |
| `POST` | `/api/auth/logout` | Revoke this session's token and clear the device cookie; answers 500 when it could not be revoked, and the session then stays valid |

Registering an email that already has an account is answered 409. Registering logs the new account in at once, and the server sends no email to confirm an address, so it can't give that email the same answer as a new one: it would have to log the caller into an account that isn't theirs, or hand out a login that doesn't work. Registration counts toward the same 5 attempts a minute per address as logging in, and an admin can close it.

### Security Gateway & Pipeline
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/chat` | Main shielded conversation route with stage flags (only an admin can switch the guard off) |
| `POST` | `/api/query` | Single-turn prompt submission through the security pipeline |
| `POST` | `/api/query/raw` | **admin** Bypass security pipeline for red-team benchmarking |
| `GET` | `/api/models` | The models a request may name, the default first |
| `GET` | `/api/health` | Healthcheck, the server's version and Ollama connectivity status (open). Ollama is asked at most once every 10 seconds. It names no model and uses no database connection |
| `GET` | `/api/telemetry` | Latency metrics of the caller's own requests; of every request for an admin |
| `GET` | `/api/requests/history` | The caller's own processed queries; every query for an admin |
| `POST` | `/api/reset-metrics` | **admin** Reset telemetry counters and transaction logs |
| `POST` | `/api/benchmark` | **admin** Run the safety benchmarks |

### Agent Memory Bank
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/memories` | Retrieve stored memories filtered by persona template |
| `POST` | `/api/memories` | Manually store an agent memory with importance score (0 to 1; any other value is answered 422) |
| `PUT` | `/api/memories/{id}` | Update memory content or importance (0 to 1) |
| `DELETE` | `/api/memories/{id}` | Delete memory from the vector index |
| `GET` | `/api/memories/export` | Export memory bank to Markdown |
| `POST` | `/api/memories/import` | Import memory bank from Markdown. A line whose `[importance: …]` is not a number from 0 to 1 is answered 400, naming the line, and nothing from the file is saved |

### Administration & Policies
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/admin/stats` | **admin** System-wide aggregates (users, sessions, deflections) |
| `GET` | `/api/admin/users` | **admin** List all registered users |
| `GET` | `/api/admin/threats` | **admin** Global blocked threat audit trail |
| `GET` | `/api/policy` | **admin** Read active YAML security policy |
| `POST` | `/api/policy` | **admin** Check, save and hot-reload a YAML security policy |
| `GET` | `/api/metrics` | **admin** Dashboard statistics, with the start of the latest prompts |
| `GET` | `/api/metrics/prometheus` | **admin** Prometheus telemetry metrics |

---

## 🔒 Security & Vulnerability Reporting

Please review our [Security Policy](SECURITY.md) for details on supported versions and responsible disclosure. To report a security vulnerability, report it privately through GitHub: Security tab → Report a vulnerability (https://github.com/Syf-Almjd/Ravel/security/advisories/new).

---

## 🤝 Contributing

We welcome contributions from the AI security, NLP, and open-source developer communities! Please see [CONTRIBUTING.md](CONTRIBUTING.md) for setup instructions and code guidelines, and review our [Code of Conduct](CODE_OF_CONDUCT.md). What changed, and in which pull request, is in [CHANGELOG.md](CHANGELOG.md).

---

## 📄 License

Ravel is open-source software licensed under the [MIT License](LICENSE).
