# Ravel

**Zero-trust security gateway for small language models and LLM agents: check prompts before the model sees them and score answers afterwards, without a second model call.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![CI](https://github.com/Syf-Almjd/Ravel/actions/workflows/ci.yml/badge.svg)](https://github.com/Syf-Almjd/Ravel/actions/workflows/ci.yml)
[![Last commit](https://img.shields.io/github/last-commit/Syf-Almjd/Ravel)](https://github.com/Syf-Almjd/Ravel/commits/main)
[![Stars](https://img.shields.io/github/stars/Syf-Almjd/Ravel?style=flat)](https://github.com/Syf-Almjd/Ravel/stargazers)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/backend-FastAPI-009688.svg)](https://fastapi.tiangolo.com/)
[![Nuxt 4 / Vue 3](https://img.shields.io/badge/frontend-Nuxt%204%20%7C%20Vue%203-00DC82.svg)](https://nuxt.com/)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)

**Only need the checks?** Ravel's check engine is a package of its own, `ravel-security`: a Python library, an HTTP server with a Docker image, and a TypeScript client. Read [docs/engine.md](docs/engine.md). If you are a coding agent adding it to an app, follow [docs/for-agents.md](docs/for-agents.md).

## Why Ravel

Many AI guardrails ask a second LLM to judge every request (LLM-as-a-judge), which adds a model call to each one. Ravel takes another approach, **selective compute defense-in-depth**: a pipeline of heuristics and a calibrated classifier runs *before* the model, the model is asked to reason step by step (Chain-of-Thought) only when a query looks complex, and the answer is scored *afterwards*. It is a runtime platform, not just a filter: it adds accounts and roles, a long-term memory bank, a hot-reloadable security policy, telemetry and a web app.

## Features

- **Seven-stage security pipeline** around every request and response (see [the diagram](#the-7-stage-pipeline)).
- **Long-term agent memory bank**: each account's memories, kept in the database and put into prompts by importance (0.0 to 1.0) and recency, with duplicates skipped and Markdown export and import.
- **Enterprise-style auth and RBAC**: JWT sessions with JTI tracking, `admin` and `user` roles, instant session revocation, per-address and per-account login limits.
- **Dynamic policy hot-reloading**: a YAML security policy whose thresholds apply as soon as an admin saves it, without a restart. A setting the server does not apply is refused.
- **Telemetry**: Prometheus metrics (`/api/metrics/prometheus`, admin only) and a request history with each stage's time, the end-to-end time and whether the request was blocked.
- **Nuxt 4 single-page app**: dashboard with latency charts and request history, chat, persona templates, memories and security logs. The dashboard's threat map is a demo with made-up events, and says so.
- **Standalone engine**: the same checks as a Python library, HTTP server and TypeScript client (`ravel-security`).

## Architecture

### System overview

```mermaid
flowchart LR
    subgraph Client
        UI["Nuxt 4 / Vue 3 SPA"]
        TS["ravel-security TS client"]
    end
    subgraph Gateway["FastAPI gateway"]
        API["REST API /api"]
        AUTH["JWT auth, RBAC, rate limits"]
        PIPE["7-stage pipeline"]
        POL["YAML policy engine (hot reload)"]
        MET["Telemetry / Prometheus"]
    end
    subgraph Stores
        DB[("SQLite via SQLAlchemy")]
        VDB[("ChromaDB fact cards")]
    end
    LLM["Ollama (local SLM)"]
    ENG["ravel-security engine"]

    UI --> API
    API --> AUTH --> PIPE
    PIPE --> ENG
    PIPE --> VDB
    PIPE --> LLM
    POL --> PIPE
    API --> DB
    PIPE --> MET
    TS -.->|"HTTP check server"| ENG
```

### The 7-stage pipeline

```mermaid
flowchart LR
    A["User query"] --> B["1. Sanitizer"]
    B --> C["2. GUARD-SLM"]
    C -->|"blocked"| Z["Deflected response"]
    C -->|"safe"| D["3. EASE router"]
    D -->|"direct or CoT prompt"| E["4. D-RAG retrieval"]
    E --> F["5. SLM inference"]
    F --> G["6. DoLa check"]
    G --> H["7. RIS score"]
    H --> I["Scored output + pipeline_trace"]
```

| Stage | Component | What it does |
|---|---|---|
| **1** | **Sanitizer** | Removes invisible (zero-width) characters, reads nine look-alike letters (six Cyrillic, three fullwidth) as English ones, finds known injection phrases and chat-template markers, and checks the input's size. |
| **2** | **GUARD-SLM** | A keyword blocklist, then a calibrated linear SVM (`LinearSVC` + `CalibratedClassifierCV`) on TF-IDF features. |
| **3** | **EASE Router** | Scores how complex a query looks (its length, questions, conditions, steps and clauses) and sends it to the model directly or with a Chain-of-Thought (CoT) prompt. |
| **4** | **D-RAG** | Adds the fact cards from ChromaDB whose relevance to the query passes a threshold to the prompt. |
| **5** | **Inference engine** | The model's answer, from the Ollama server the deployment names. |
| **6** | **DoLa check** | Named after Decoding by Contrasting Layers, but it does not contrast the model's layers. After the answer is generated, it counts the words that look uncertain (hedging words, numbers, long words), as Ollama returns no per-token probabilities, and flags the answer when too many are. |
| **7** | **RIS score** | The Response Integrity Score, 0.00 to 1.00: the guard's verdict, the overlap of the answer's words with the fact cards, the DoLa check and the answer's length, weighted. It is a heuristic score, not a check of meaning. |

Each stage's time is measured for every request and returned in `pipeline_trace.stage_latencies_ms`; this README states no latency figures.

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11+, FastAPI, uvicorn (custom HTTP protocol class), SQLAlchemy, PyJWT, bcrypt, httpx |
| Security engine | `ravel-security` package: scikit-learn (TF-IDF + calibrated linear SVM), rule-based sanitizer, YAML policies |
| Retrieval | ChromaDB (fact cards) |
| Model serving | Ollama (local small language models) |
| Frontend | Nuxt 4, Vue 3, TypeScript, `marked` |
| Observability | `prometheus-client`, per-stage latency trace |
| Tooling | pytest, ruff, Locust benchmarks, Docker and Docker Compose, GitHub Actions, Dependabot |
| Client SDK | TypeScript (`packages/ravel-check-js`), Node 18+ |

## Project structure

```text
Ravel/
├── backend/
│   ├── app.py              # FastAPI app and routes
│   ├── auth.py, admin.py   # JWT auth, roles, admin routes
│   ├── policy_engine.py    # YAML security policy, hot reload
│   ├── memory.py           # long-term agent memory bank
│   ├── pipeline/           # sanitizer, guard, ease, rag, inference, dola, ris
│   ├── telemetry/          # metrics and Prometheus export
│   ├── scripts/            # seed ChromaDB, generate persona templates
│   └── tests/              # backend test suite
├── frontend/               # Nuxt 4 single-page app
├── packages/
│   ├── ravel-check/        # ravel-security: Python engine, HTTP server, models
│   └── ravel-check-js/     # ravel-security: TypeScript client
├── benchmarks/             # Locust and benchmark runners
├── docs/                   # engine, agent guide, operations, API, releasing
├── Dockerfile
└── docker-compose.yml
```

## Getting started

### Option A: Docker Compose (recommended)

Runs the gateway and Ollama together:

```bash
# The admin account is made at startup from these two settings; registering never makes an admin
export RAVEL_ADMIN_EMAIL=you@example.com
export RAVEL_ADMIN_PASSWORD='a passphrase of 8 characters or more'

docker compose up -d --build

# Pull a small model into the Ollama container
docker compose exec ollama ollama pull gemma3:1b
```

Open **http://localhost:8000**. The stack is published on this machine only; to serve other machines, put a TLS-terminating proxy in front of it. See [docs/operations.md](docs/operations.md) for reverse-proxy setup, upgrade notes and every configuration variable.

### Option B: local development

Prerequisites: Python 3.11+, Node.js 20+ with npm, and [Ollama](https://ollama.com/download).

```bash
git clone https://github.com/Syf-Almjd/Ravel.git
cd Ravel

# Backend
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt ./packages/ravel-check
pip install pytest pytest-asyncio httpx ruff

# Seed the vector DB and persona templates (the guard model ships inside ravel-security; nothing to train)
python backend/scripts/seed_chromadb.py
python backend/scripts/generate_templates.py

# Run the API (set RAVEL_ADMIN_EMAIL and RAVEL_ADMIN_PASSWORD first to have an admin account)
cd backend
uvicorn app:app --reload --port 8000 --http server_protocol:Protocol --timeout-keep-alive 5
```

```bash
# Frontend (in another terminal)
cd frontend
npm install
npm run dev -- --port 3000     # hot-reload dev server
npm run generate               # or build static assets for FastAPI to serve
```

## Configuration and API

- **[docs/operations.md](docs/operations.md)**: environment variables (`RAVEL_ADMIN_EMAIL`, `OLLAMA_BASE_URL`, `RAVEL_JWT_SECRET`, `RAVEL_DATA_DIR`, ...), login limits, admin settings, reverse-proxy and upgrade notes.
- **[docs/api.md](docs/api.md)**: REST API reference (auth, security gateway, memory bank, administration and policies).
- **[docs/engine.md](docs/engine.md)**: the standalone `ravel-security` engine: what it checks and, as importantly, what it does not.

## Testing and code quality

```bash
pytest backend/tests/ -v          # backend suite (isolated SQLite fixtures)
cd frontend && npm test           # frontend tests
ruff check .                      # lint the whole repository
cd frontend && npm run generate   # verify the Nuxt static build
```

CI runs the tests on every pull request.

## Project status and honesty notes

Ravel is an actively developed platform (server version 2.x). The README and docs describe what the code does, and they say where it does less than its stage names suggest (for example, the DoLa check is a heuristic, and `ravel-security` is explicitly *not* a complete defence against prompt injection). [app.md](app.md) is the original design document; parts of it describe plans that were not built. What changed, and in which pull request, is in [CHANGELOG.md](CHANGELOG.md).

## Security

See [SECURITY.md](SECURITY.md) for supported versions. To report a vulnerability, use GitHub: Security tab, Report a vulnerability (https://github.com/Syf-Almjd/Ravel/security/advisories/new).

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

[MIT](LICENSE)

## More projects

- [agentic-clean-coded](https://github.com/Syf-Almjd/agentic-clean-coded): template where people and AI agents ship together
- [flutter_clean_coded](https://github.com/Syf-Almjd/flutter_clean_coded): feature-first Clean Architecture starter
- [dart_secure](https://github.com/Syf-Almjd/dart_secure): Flutter security toolkit on pub.dev
- [uiflow](https://github.com/Syf-Almjd/uiflow): Flutter UI toolkit on pub.dev

## Author

Built by **Saif Almajd**, full-stack and AI engineer. GitHub: [@Syf-Almjd](https://github.com/Syf-Almjd).
