# REST API reference

The Ravel platform's HTTP API. Every route under `/api` needs `Authorization: Bearer <jwt_token>`, except `GET /api/health`, `POST /api/auth/register` and `POST /api/auth/login`. Routes marked **admin** need an admin's token. The interactive OpenAPI pages (`/docs`, `/redoc`) are off unless `RAVEL_API_DOCS=true` (see [operations.md](operations.md#configuration)).

## Authentication & Users
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/auth/register` | Register a new user (email of at most 254 characters, password of 8 characters to 72 bytes; a longer email is answered 422) |
| `POST` | `/api/auth/login` | Authenticate user credentials and receive JWT bearer token (a longer email than 254 characters is answered 422) |
| `GET` | `/api/auth/me` | Fetch active user profile and role |
| `PUT` | `/api/auth/me` | Change the display name, or the password (with `current_password`); a new password ends every other session of the account and every device cookie given before it; the session that made the change stays, and its browser gets a new device cookie |
| `POST` | `/api/auth/logout` | Revoke this session's token and clear the device cookie; answers 500 when it could not be revoked, and the session then stays valid |

Registering an email that already has an account is answered 409. Registering logs the new account in at once, and the server sends no email to confirm an address, so it can't give that email the same answer as a new one: it would have to log the caller into an account that isn't theirs, or hand out a login that doesn't work. Registration counts toward the same 5 attempts a minute per address as logging in, and an admin can close it.

## Security Gateway & Pipeline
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

## Agent Memory Bank
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/memories` | Retrieve stored memories filtered by persona template |
| `POST` | `/api/memories` | Manually store an agent memory with importance score (0 to 1; any other value is answered 422) |
| `PUT` | `/api/memories/{id}` | Update memory content or importance (0 to 1) |
| `DELETE` | `/api/memories/{id}` | Delete memory from the vector index |
| `GET` | `/api/memories/export` | Export memory bank to Markdown |
| `POST` | `/api/memories/import` | Import memory bank from Markdown. A line whose `[importance: …]` is not a number from 0 to 1 is answered 400, naming the line, and nothing from the file is saved |

## Administration & Policies
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/admin/stats` | **admin** System-wide aggregates (users, sessions, deflections) |
| `GET` | `/api/admin/users` | **admin** List all registered users |
| `GET` | `/api/admin/threats` | **admin** Global blocked threat audit trail |
| `GET` | `/api/policy` | **admin** Read active YAML security policy |
| `POST` | `/api/policy` | **admin** Check, save and hot-reload a YAML security policy |
| `GET` | `/api/metrics` | **admin** Dashboard statistics, with the start of the latest prompts |
| `GET` | `/api/metrics/prometheus` | **admin** Prometheus telemetry metrics |
