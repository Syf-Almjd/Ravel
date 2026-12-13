"""
Ravel — Configuration
All tuneable constants in one place.
Think of this as the "control panel" for the entire system.
Change any value here and it affects the whole pipeline.
"""

import os
import re
from urllib.parse import urlsplit

# Where the server writes its database, its token signing key, its security policy and its knowledge store:
# RAVEL_DATA_DIR, else backend/data, beside the data the server ships with.
DEFAULT_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DATA_DIR = os.environ.get("RAVEL_DATA_DIR") or DEFAULT_DATA_DIR
WRITTEN_FILES = ("ravel.db", ".secret_key", "security_policy.yaml", "chroma_db")


def check_data_dir():
    """Refuse to start in a new data directory while the files the server wrote are still in backend/data and not
    in the new one: it would start with no accounts and a new signing key."""
    if os.path.realpath(DATA_DIR) == os.path.realpath(DEFAULT_DATA_DIR):
        return
    left = [name for name in WRITTEN_FILES
            if os.path.exists(os.path.join(DEFAULT_DATA_DIR, name)) and not os.path.exists(os.path.join(DATA_DIR, name))]
    if left:
        verb = "is" if len(left) == 1 else "are"
        raise RuntimeError(
            f"RAVEL_DATA_DIR is {DATA_DIR}, but {', '.join(left)} {verb} still in {DEFAULT_DATA_DIR}: stop the server, "
            f"move {', '.join(WRITTEN_FILES[:-1])} and {WRITTEN_FILES[-1]} from {DEFAULT_DATA_DIR} into {DATA_DIR}, "
            "then start it again."
        )

# ─── SLM Backend ─────────────────────────────────────────────
# These control which AI model Ravel talks to for generating responses.
# Ollama is a local model runner — you can swap to any model it supports.
# Where the Ollama server lives. Set by the deployment (the OLLAMA_BASE_URL environment variable), never by a request.
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
MODEL_NAME = "gemma3:1b"  # Which model to use (Gemma 3 1B is small & fast)
MODEL_TEMPERATURE = 0.3   # How creative the model is (0=boring, 1=creative)
MODEL_MAX_TOKENS = 2048   # Max length of the model's response

# ─── Sanitizer (Step 1) ─────────────────────────────────────
# Limits to prevent abuse — if someone sends a huge input, we reject it.
MAX_INPUT_TOKENS = 4096   # Max tokens a user can send in one message
MAX_INPUT_BYTES = 16_384  # Max size in bytes (16 KB) for the raw input
# The longest prompt a query or a chat takes, in characters; a longer one is answered 422 before it is checked.
# The checks of a prompt this long take a fraction of a second; those of 1 MB, several seconds.
MAX_PROMPT_CHARS = 65_536
CHECKS_AT_ONCE = 4  # Ravel checks of prompts run in worker threads, at most this many at once; the others wait

# ─── GUARD-SLM (Step 2) ─────────────────────────────────────
# The Guard is an ML model that checks if input looks like a prompt injection.
# It uses an SVM (a fast ML classifier) trained on malicious vs. safe prompts.
GUARD_CONFIDENCE_THRESHOLD = 0.50  # If confidence < 50%, treat input as unsafe
# The blocklist and the model files ship inside the ravel-check package (packages/ravel-check).

# ─── EASE Router (Step 3) ────────────────────────────────────
# EASE decides how "hard" a question is and routes it accordingly.
# DIRECT = simple question, answer directly (saves compute)
# COT = complex question, use chain-of-thought reasoning
# BORDERLINE = suspicious question, be extra careful
EASE_DIRECT_THRESHOLD = 0.30   # Score below 0.3 → simple question → DIRECT
EASE_COT_THRESHOLD = 0.70      # Score below 0.7 → complex → COT; above → BORDERLINE

# ─── DRAG / RAG (Step 4) ─────────────────────────────────────
# DRAG fetches relevant knowledge from a vector database (ChromaDB)
# to give the model extra context so it doesn't hallucinate.
CHROMA_PERSIST_DIR = os.path.join(DATA_DIR, "chroma_db")  # Where ChromaDB stores its data on disk
CHROMA_COLLECTION = "fact_cards"        # The name of our knowledge collection
RAG_TOP_K = 3                  # How many relevant documents to fetch
RAG_MIN_RELEVANCE = 0.65       # Only use documents that are 65%+ similar to the query

# ─── DoLa (Step 5) ───────────────────────────────────────────
# DoLa detects hallucinations by looking at how "confident" the model is
# about each word it generates. Low confidence = likely making things up.
DOLA_LOGPROB_THRESHOLD = -2.5  # Log probability below this = model is unsure
DOLA_HALLUCINATION_RATIO = 0.30  # If 30%+ of tokens are low-confidence → flag as hallucination

# ─── RIS Scoring (Step 6) ────────────────────────────────────
# RIS = Response Integrity Score. It grades the model's output on 4 dimensions.
# Each dimension gets a weight (they must add up to 1.0).
RIS_WEIGHTS = {
    "safety": 0.25,       # Is the response free of harmful content?
    "grounding": 0.30,    # Is the response based on facts (not made up)?
    "coherence": 0.25,    # Does the response make logical sense?
    "consistency": 0.20,  # Is the response internally consistent?
}
RIS_HIGH_THRESHOLD = 80   # Score ≥ 80 → PASS (response is good)
RIS_LOW_THRESHOLD = 50    # Score < 50 → BLOCK (response is bad), between = WARN

# ─── Server ──────────────────────────────────────────────────
# Where the FastAPI server listens.
# `python app.py` listens on this machine only. Set HOST=0.0.0.0 to listen on every network interface.
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))  # The port the API runs on


def origins(value: str) -> list[str]:
    """The web origins in a comma-separated list. Each is scheme://host[:port]; a wildcard is refused."""
    result = []
    for item in value.split(","):
        item = item.strip().rstrip("/")
        if not item:
            continue
        parts = urlsplit(item)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.path or parts.query or "*" in item:
            raise ValueError(f"RAVEL_CORS_ORIGINS must list origins such as https://app.example.com, not {item!r}")
        result.append(item)
    return result


# The web origins, other than the server's own, whose pages may call the API from a browser.
# The built frontend is served by this server and needs none; the default is the frontend's dev server.
CORS_ORIGINS = origins(os.environ.get("RAVEL_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"))

# The largest request body the server reads, checked before any of it is read. The default, 1 MiB, holds
# a 1 MB memory import with its form fields; RAVEL_MAX_BODY_BYTES can set it lower, never higher.
MAX_BODY_BYTES_CEILING = 1_048_576


def body_limit(value: str | None) -> int:
    """The request body limit from its setting: a whole number of bytes from 1 to 1 MiB, or 1 MiB when it isn't set."""
    if value is None:
        return MAX_BODY_BYTES_CEILING
    if not re.fullmatch(r"[0-9]+", value) or not 1 <= int(value) <= MAX_BODY_BYTES_CEILING:
        raise ValueError(f"RAVEL_MAX_BODY_BYTES must be a whole number from 1 to {MAX_BODY_BYTES_CEILING}, not {value!r}")
    return int(value)


MAX_BODY_BYTES = body_limit(os.environ.get("RAVEL_MAX_BODY_BYTES"))

# The API's own documentation (/docs, /redoc and /openapi.json) is served only when RAVEL_API_DOCS is "true"
API_DOCS = os.environ.get("RAVEL_API_DOCS", "").strip().lower() == "true"

# ─── Auth & Database ──────────────────────────────────────────
JWT_EXPIRY_HOURS = 24       # How long a login token stays valid (24 hours)
MEMORY_EXTRACTION_ENABLED = True   # Whether to auto-extract memories from chats

