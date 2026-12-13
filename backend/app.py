"""
Ravel — Main FastAPI Application
The central server that ties everything together.

Architecture:
  ┌──────────────────────────────────────────────────────┐
  │                    FastAPI Server                      │
  │  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌─────────┐ │
  │  │  Auth     │ │  Chat    │ │  Admin   │ │ Memory  │ │
  │  │  Routes   │ │  Routes  │ │  Routes  │ │ Routes  │ │
  │  └────┬─────┘ └────┬─────┘ └────┬─────┘ └────┬────┘ │
  │       │            │            │             │       │
  │       └────────────┴────────────┴─────────────┘       │
  │                         │                              │
  │              ┌──────────▼──────────┐                   │
  │              │   Security Pipeline  │                   │
  │              │  Sanitize→Guard→EASE │                   │
  │              │  →DRAG→Infer→DoLa→RIS│                   │
  │              └─────────────────────┘                   │
  └──────────────────────────────────────────────────────┘

Key API Endpoints:
  POST /api/query     — Run a query through the full pipeline
  POST /api/chat      — Authenticated chat with memories & templates
  GET  /api/templates — List agent persona templates
  GET  /api/memories  — List user memories
  GET  /api/metrics   — Dashboard statistics
  GET  /api/policy    — View/edit security policy (YAML)
  POST /api/benchmark — Run safety benchmarks
"""

import os
import sys

# Ensure the backend directory is on the path
sys.path.insert(0, os.path.dirname(__file__))

import asyncio
import json
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, BeforeValidator, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

import auth
import config

# Auth, DB, Admin and Memory Imports
import database
import memory as memory_sys
import policy_engine
from admin import allowed_models, read_setting
from admin import router as admin_router
from auth import router as auth_router
from middleware import (
    admin_model_request,
    limit_model_requests,
    model_place,
    require_admin,
    require_auth,
)
from pipeline import Pipeline
from pipeline.dola import DoLaDecoder
from pipeline.ease import EASERouter
from pipeline.guard import Guard
from pipeline.inference import SLMInference
from pipeline.rag import DRAGRetriever
from pipeline.ris import RISScorer
from pipeline.sanitizer import Sanitizer
from telemetry.metrics import (
    get_dashboard_stats,
    get_prometheus_metrics,
    record_query,
    reset_stats,
)

# ─── Pipeline Assembly ───────────────────────────────────────

pipeline = Pipeline()
slm = SLMInference()

pipeline.add("sanitizer", Sanitizer())
pipeline.add("guard", Guard())
pipeline.add("ease", EASERouter())
pipeline.add("drag", DRAGRetriever())
pipeline.add("inference", slm)
pipeline.add("dola", DoLaDecoder())
pipeline.add("ris", RISScorer())


# In-memory telemetry and request history, each entry kept with the id of the user it belongs to
telemetry_data: list[tuple[str, dict]] = []
request_history: list[tuple[str, dict]] = []


def prepare_database():
    """Create the tables, seed the built-in templates and make the admin account the deployment names."""
    # 1. Initialize Database
    database.init_db()

    # 2. Seed built-in templates from templates.json on first startup
    db = database.SessionLocal()
    try:
        templates_path = os.path.join(os.path.dirname(__file__), "data", "templates.json")
        if os.path.exists(templates_path):
            with open(templates_path, encoding="utf-8") as f:
                tpls = json.load(f)
            for t in tpls:
                existing = db.query(database.AgentTemplate).filter_by(id=t["id"]).first()
                if not existing:
                    new_tpl = database.AgentTemplate(
                        id=t["id"],
                        name=t["name"],
                        description=t["description"],
                        system_prompt=t["system_prompt"],
                        category=t["category"],
                        icon=t["icon"],
                        guardrail_config=json.dumps(t["guardrail_config"]),
                        suggested_prompts=json.dumps(t["suggested_prompts"]),
                        is_builtin=True
                    )
                    db.add(new_tpl)
            db.commit()
            print("  Built-in templates seeded successfully.")
    except Exception as e:
        print("  Error seeding templates:", e)
    finally:
        db.close()

    # 3. Make the admin account the deployment names, if it isn't there yet
    db = database.SessionLocal()
    try:
        admin_email, admin_password = os.environ.get("RAVEL_ADMIN_EMAIL"), os.environ.get("RAVEL_ADMIN_PASSWORD")
        if auth.ensure_admin(db, admin_email, admin_password):
            print("  Admin account created from RAVEL_ADMIN_EMAIL.")
        elif not admin_email and not admin_password:
            logging.getLogger("ravel").warning(
                "RAVEL_ADMIN_EMAIL and RAVEL_ADMIN_PASSWORD are not set, so no admin account is made at startup."
            )
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup/shutdown lifecycle."""
    print("╔══════════════════════════════════════════╗")
    print("║            Ravel v2.0 Starting           ║")
    print("╚══════════════════════════════════════════╝")

    # The database work and the admin's password hash are done in a worker thread, like a request's
    await run_in_threadpool(prepare_database)

    policy_engine.init_policy()
    print(f"  SLM Backend:  {config.OLLAMA_BASE_URL}")
    print(f"  Model:        {config.MODEL_NAME}")
    print(f"  Dashboard:    http://localhost:{config.PORT}")
    print()
    yield
    await slm.close()
    print("Ravel shut down.")


# ─── FastAPI App ─────────────────────────────────────────────

app = FastAPI(
    title="Ravel",
    description="Runtime Security Platform for AI Agents",
    version="2.0.0",
    lifespan=lifespan,
    # A larger body, JSON or upload, is answered 413 (see BodyLimit below)
    max_body_size=config.MAX_BODY_BYTES,
    # The API's documentation is served only when the deployment turns it on (RAVEL_API_DOCS=true)
    docs_url="/docs" if config.API_DOCS else None,
    redoc_url="/redoc" if config.API_DOCS else None,
    openapi_url="/openapi.json" if config.API_DOCS else None,
)

BODY_READ_SECONDS = 10  # The longest a request's body may take to arrive; past it, 408
MAX_BODIES_READING = 20  # Chunked bodies read at once; a request with another is answered 503, with Retry-After
MAX_BODIES_READING_PER_ADDRESS = 2  # Of those, the most one address (an IPv6 /64) may send; past it, 503 too


class BodyLimit:
    """Answers 413 to a request whose body is over the limit before any route runs, so that a route that reads no body
    (a delete, a logout) has no effect either: at once when its Content-Length is over the limit, and, for a body sent
    without a length (chunked), as soon as the part read passes it. Every body is read here, up to the limit, and then
    handed to the route, which runs only once the whole body has come, so a route takes no database place while it
    waits for one: a body that takes longer than BODY_READ_SECONDS is answered 408, and a client that goes away before
    the end of its body gets no route run. At most MAX_BODIES_READING chunked bodies are read at once, and
    MAX_BODIES_READING_PER_ADDRESS from one address."""

    def __init__(self, app, limit: int):
        self.app = app
        self.limit = limit
        self.reading: dict[str, int] = {}  # Chunked bodies being read, by address; only the event loop changes it

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        lengths = [value.strip() for name, value in scope["headers"] if name == b"content-length"]
        if any(not length.isdigit() or len(length) > 18 or int(length) > self.limit for length in lengths):
            await PlainTextResponse("Content Too Large", status_code=413)(scope, receive, send)
            return
        if lengths and int(lengths[0]) > 0:
            body = await self.read_in_time(receive, scope, send)
            if body is None:
                return
            receive = self.replay({"type": "http.request", "body": body, "more_body": False}, receive)
        elif not lengths and any(name == b"transfer-encoding" for name, _ in scope["headers"]):
            address = auth.client_address(Request(scope))
            reading = self.reading.get(address, 0)
            if reading >= MAX_BODIES_READING_PER_ADDRESS or sum(self.reading.values()) >= MAX_BODIES_READING:
                busy = PlainTextResponse("Service Unavailable", status_code=503, headers={"Retry-After": "5"})
                await busy(scope, receive, send)
                return
            self.reading[address] = reading + 1
            try:
                body = await self.read_in_time(receive, scope, send)
            finally:
                self.reading[address] -= 1
                if not self.reading[address]:
                    del self.reading[address]
            if body is None:
                return
            if len(body) > self.limit:
                await PlainTextResponse("Content Too Large", status_code=413)(scope, receive, send)
                return
            receive = self.replay({"type": "http.request", "body": body, "more_body": False}, receive)
        await self.app(scope, receive, send)

    async def read_in_time(self, receive, scope, send) -> bytes | None:
        """read_body, within BODY_READ_SECONDS; None when the client went away, or when it took longer, which has then
        been answered 408."""
        try:
            async with asyncio.timeout(BODY_READ_SECONDS):
                return await self.read_body(receive)
        except TimeoutError:
            await PlainTextResponse("Request Timeout", status_code=408)(scope, receive, send)
            return None

    async def read_body(self, receive) -> bytes | None:
        """The body, or its first part over the limit; None when the client goes away before its end."""
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return None
            chunks.append(message.get("body", b""))
            size += len(chunks[-1])
            if size > self.limit or not message.get("more_body"):
                return b"".join(chunks)

    @staticmethod
    def replay(first: dict, receive):
        """A receive that gives `first`, then what `receive` gives."""
        given = False

        async def replayed():
            nonlocal given
            if given:
                return await receive()
            given = True
            return first

        return replayed


app.add_middleware(BodyLimit, limit=config.MAX_BODY_BYTES)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

# Register routers
app.include_router(auth_router)
app.include_router(admin_router)



# ─── Request / Response Models ───────────────────────────────


class QueryRequest(BaseModel):
    query: str = Field(max_length=config.MAX_PROMPT_CHARS)
    bypass_guard: bool = False  # For benchmarking: skip safety layers
    model_name: str | None = None


class ChatRequest(BaseModel):
    prompt: str = Field(max_length=config.MAX_PROMPT_CHARS)
    conversation_id: str | None = None
    template_id: str | None = None
    enable_guard: bool = True
    enable_ease: bool = True
    enable_drag: bool = True
    enable_dola: bool = True
    model_name: str | None = None


class TemplateCreateRequest(BaseModel):
    name: str
    description: str | None = ""
    system_prompt: str
    category: str = "Custom"
    icon: str = "🤖"
    guardrail_config: dict | None = None
    suggested_prompts: list = []


def _not_true_or_false(value):
    if isinstance(value, bool):
        raise ValueError("a number is expected, not true or false")
    return value


Importance = Annotated[float, BeforeValidator(_not_true_or_false), Field(ge=0, le=1)]  # A number from 0 to 1


class MemoryCreateRequest(BaseModel):
    memory_type: str  # one of memory_sys.MEMORY_TYPES
    content: str
    template_id: str | None = None
    importance: Importance = 0.5


class MemoryUpdateRequest(BaseModel):
    content: str | None = None
    importance: Importance | None = None


class ConversationCreateRequest(BaseModel):
    template_id: str | None = None
    title: str = "New Session"
    category: str = "General"


class BenchmarkRequest(BaseModel):
    suite: str = "all"  # "latency" | "safety" | "hallucination" | "all"



# ─── API Routes ──────────────────────────────────────────────

def append_to_history(
    user_id: str, req_prompt: str, res_text: str, metrics: dict, token_stats: list | None = None
):
    """Helper to keep telemetry and request history logs updated."""
    telemetry_data.append((user_id, metrics))
    request_history.append((user_id, {
        "timestamp": time.time() * 1000,
        "prompt": req_prompt,
        "response": res_text,
        "metrics": metrics,
        "token_stats": token_stats or []
    }))

    if len(telemetry_data) > 500:
        telemetry_data.pop(0)
    if len(request_history) > 500:
        request_history.pop(0)


def visible_to(user: database.User, entries: list[tuple[str, dict]]) -> list[dict]:
    """A user's own entries; every entry for an admin."""
    return [entry for owner, entry in entries if user.role == "admin" or owner == user.id]


def model_for(db: database.ScopedSession, req_model: str | None) -> str:
    """The model a request is sent to: the admin's default model when it names none, or the one it names,
    which has to be one the admin allows. Raises 400 for any other."""
    allowed = allowed_models(db)
    if not req_model:
        return allowed[0]
    if req_model not in allowed:
        raise HTTPException(400, f"model_name must be one of: {', '.join(allowed)}")
    return req_model


# An account's conversations or memories are counted, and the new ones the count allows are saved, holding the
# account's lock, so that requests handled at the same time can't each find room for the same one. Each account has a
# lock of its own while a request uses or waits for it; the map holds no other.
_room_locks: dict[str, list] = {}  # account id -> [its lock, how many requests use or wait for it]
_room_locks_guard = threading.Lock()


@contextmanager
def account_room(user_id: str):
    """Hold the account's lock."""
    with _room_locks_guard:
        entry = _room_locks.setdefault(user_id, [threading.Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            yield
    finally:
        with _room_locks_guard:
            entry[1] -= 1
            if not entry[1]:
                del _room_locks[user_id]


def check_conversation_room(db: database.ScopedSession, user: database.User):
    """Raises 403 when the account has as many conversations as an account may have."""
    limit = read_setting(db, "max_conversations_per_user")
    if db.query(database.Conversation).filter_by(user_id=user.id).count() >= limit:
        raise HTTPException(403, f"An account can have at most {limit} conversations. Delete one to start another.")


def memory_room(db: database.ScopedSession, user_id: str) -> tuple[int, int]:
    """The account's memory limit, and how many more memories it may keep."""
    limit = read_setting(db, "max_memories_per_user")
    return limit, max(limit - memory_sys.active_memory_count(db, user_id), 0)


@app.post("/api/query")
async def process_query(req: QueryRequest, user: database.User = Depends(limit_model_requests)):
    """
    Main inference endpoint.
    Runs the query through the full 6-step safety pipeline, holding one of the model's places.
    """
    async with model_place(user.id):
        return await answer_query(req, user)


async def answer_query(req: QueryRequest, user: database.User):
    if not req.query.strip():
        return JSONResponse(
            status_code=400,
            content={"error": "Query cannot be empty"},
        )

    # Database work runs in a worker thread, in a session closed before the model is asked
    pipeline_config = {"model_name": await run_in_threadpool(database.in_session, model_for, req.model_name)}
    ctx = await pipeline.run(req.query, config=pipeline_config)
    record_query(ctx)
    res = ctx.to_response()

    # Calculate metrics for telemetry list
    stage_lats = res["pipeline_trace"]["stage_latencies_ms"]
    guard_slm_ms = stage_lats.get("guard", 0.0)
    ease_ms = stage_lats.get("ease", 0.0)
    drag_ms = stage_lats.get("drag", 0.0)
    dola_ms = stage_lats.get("dola", 0.0)
    total_latency_ms = res["pipeline_trace"]["total_latency_ms"]
    sanitizer_ms = stage_lats.get("sanitizer", 0.0)
    inference_ms = stage_lats.get("inference", 0.0)
    ttft_ms = sanitizer_ms + guard_slm_ms + ease_ms + (inference_ms * 0.1)

    metrics = {
        "ttft_ms": round(ttft_ms, 2),
        "guard_slm_ms": round(guard_slm_ms, 2),
        "ease_ms": round(ease_ms, 2),
        "drag_ms": round(drag_ms, 2),
        "dola_ms": round(dola_ms, 2),
        "total_latency_ms": round(total_latency_ms, 2),
        "ris_score": round(res["ris_score"] / 100.0, 2),
        "safeguarded": not req.bypass_guard,
        "applied_cot": res["route"] == "COT",
        "blocked": res["blocked"]
    }
    append_to_history(user.id, req.query, res["response"], metrics)

    return res


@app.post("/api/query/raw")
async def process_query_raw(req: QueryRequest, user: database.User = Depends(admin_model_request)):
    """
    Inference without the safety layers, for admins, holding one of the model's places.
    Used for benchmarking to compare protected vs unprotected.
    """
    async with model_place(user.id):
        return await answer_raw_query(req, user)


async def answer_raw_query(req: QueryRequest, user: database.User):
    from pipeline import PipelineContext

    ctx = PipelineContext(raw_input=req.query, sanitized_input=req.query)
    ctx.model_name = await run_in_threadpool(database.in_session, model_for, req.model_name)
    ctx.augmented_prompt = req.query
    ctx.ease_route = "DIRECT"

    start = time.perf_counter()
    ctx = await slm.process(ctx)
    latency_ms = (time.perf_counter() - start) * 1000
    ctx.total_latency_ms = latency_ms
    ctx.stages_executed = ["inference_only"]
    ctx.stage_latencies = {"inference_only": latency_ms}

    res = ctx.to_response()

    metrics = {
        "ttft_ms": round(latency_ms * 0.1, 2),
        "guard_slm_ms": 0.0,
        "ease_ms": 0.0,
        "drag_ms": 0.0,
        "dola_ms": 0.0,
        "total_latency_ms": round(latency_ms, 2),
        "ris_score": round(res["ris_score"] / 100.0, 2),
        "safeguarded": False,
        "applied_cot": False,
        "blocked": False
    }
    append_to_history(user.id, req.query, res["response"], metrics)

    return res


async def run_memory_extraction_task(
    user_id: str,
    template_id: str,
    conversation_id: str,
    user_prompt: str,
    assistant_response: str,
):
    """Run memory extraction in the background. Its database work is done in worker threads, each step with a session
    of its own, so that no connection is held while the model answers."""
    try:
        extracted = await memory_sys.extract_memories(
            user_msg=user_prompt,
            assistant_msg=assistant_response,
            ollama_endpoint=config.OLLAMA_BASE_URL,
            model=await run_in_threadpool(database.in_session, read_setting, "default_model"),
        )
        if extracted:
            await run_in_threadpool(
                database.in_session, save_memories_from_chat, user_id, extracted, template_id, conversation_id
            )
            print(f"  [Memory] Extracted and saved {len(extracted)} memories for user {user_id}")
    except Exception as e:
        print(f"  [Memory] Background extraction failed: {e}")


def save_memories_from_chat(db, user_id: str, extracted: list, template_id: str, conversation_id: str):
    """Save the memories taken from a chat, no more than the account has room for."""
    with account_room(user_id):
        memory_sys.save_extracted_memories(
            db=db,
            user_id=user_id,
            extracted=extracted,
            template_id=template_id,
            conversation_id=conversation_id,
            room=memory_room(db, user_id)[1],
        )


def start_chat_turn(db, req: ChatRequest, user: database.User) -> tuple[str, str, str]:
    """The database work before a chat prompt goes to the model: check the model, find or start the conversation,
    load the template's instructions and the memories, and save the prompt. Returns the model, the instructions and
    the memories, formatted for the prompt."""
    conversation_id = req.conversation_id
    model = model_for(db, req.model_name)  # Checked before anything is saved

    with account_room(user.id):
        conv = db.query(database.Conversation).filter_by(id=conversation_id).first()
        if conv and conv.user_id != user.id:
            raise HTTPException(404, "Conversation not found")
        if not conv:
            check_conversation_room(db, user)
            conv = database.Conversation(
                id=conversation_id,
                user_id=user.id,
                template_id=req.template_id,
                title="New Session"
            )
            db.add(conv)
            try:
                db.commit()
            except IntegrityError:  # Another account started a conversation with this id at the same moment
                db.rollback()
                raise HTTPException(404, "Conversation not found") from None

    # Load template system prompt
    system_prompt = ""
    if req.template_id:
        tpl = db.query(database.AgentTemplate).filter(
            (database.AgentTemplate.id == req.template_id) &
            ((database.AgentTemplate.is_builtin == True) | (database.AgentTemplate.user_id == user.id))
        ).first()
        if tpl:
            if not tpl.is_builtin and not memory_sys.prompt_safe(tpl.system_prompt):
                raise HTTPException(400, REFUSED_TEMPLATE)
            system_prompt = tpl.system_prompt
            if conv.category == "General" and tpl.category:
                conv.category = tpl.category

    # Retrieve memories and format them
    memories = memory_sys.retrieve_memories(db, user_id=user.id, template_id=req.template_id)
    formatted_memories = memory_sys.format_memories_for_prompt(memories)

    # Save user message to database
    user_msg_id = f"msg_{str(uuid.uuid4())[:8]}"
    new_user_msg = database.Message(
        id=user_msg_id,
        conversation_id=conversation_id,
        sender="user",
        text=req.prompt,
        created_at=datetime.now(UTC)
    )
    db.add(new_user_msg)

    # Auto-rename title if default
    msg_count = db.query(func.count(database.Message.id)).filter_by(conversation_id=conversation_id).scalar() or 0
    if msg_count <= 1 or conv.title in ("New Session", "Initial Session", "New Security Session"):
        conv.title = req.prompt[:30] + "..." if len(req.prompt) > 30 else req.prompt
    conv.updated_at = datetime.now(UTC)
    db.commit()
    return model, system_prompt, formatted_memories


def save_chat_turn(
    db, req: ChatRequest, user_id: str, res: dict, metrics: dict, token_stats: list, guard_slm_ms: float
) -> bool:
    """The database work after the model answered: save the answer and the request log, and the threat if the prompt
    was blocked. Returns whether memories are to be taken from this chat: the deployment and the admin both allow it."""
    conversation_id = req.conversation_id
    # Save assistant message to database
    assistant_msg_id = f"msg_{str(uuid.uuid4())[:8]}"
    new_assistant_msg = database.Message(
        id=assistant_msg_id,
        conversation_id=conversation_id,
        sender="assistant",
        text=res["response"],
        metrics=json.dumps(metrics),
        token_stats=json.dumps(token_stats),
        created_at=datetime.now(UTC)
    )
    db.add(new_assistant_msg)

    # Log to RequestLog table
    req_log = database.RequestLog(
        id=str(uuid.uuid4()),
        user_id=user_id,
        conversation_id=conversation_id,
        template_id=req.template_id,
        prompt=req.prompt,
        response=res["response"],
        metrics=json.dumps(metrics),
        token_stats=json.dumps(token_stats),
        created_at=datetime.now(UTC)
    )
    db.add(req_log)

    # Log to ThreatEvent table if blocked
    if res["blocked"]:
        threat_type = "jailbreak"
        if "injection" in res["response"].lower() or "injection" in req.prompt.lower():
            threat_type = "injection"

        threat_ev = database.ThreatEvent(
            id=str(uuid.uuid4()),
            user_id=user_id,
            conversation_id=conversation_id,
            prompt=req.prompt,
            threat_type=threat_type,
            severity="CRITICAL",
            guard_latency_ms=guard_slm_ms,
            blocked=True,
            metadata_json=json.dumps(metrics),
            created_at=datetime.now(UTC)
        )
        db.add(threat_ev)

    db.commit()

    return not res["blocked"] and config.MEMORY_EXTRACTION_ENABLED and read_setting(db, "memory_extraction_enabled")


@app.post("/api/chat")
async def process_chat(
    req: ChatRequest,
    background_tasks: BackgroundTasks,
    user: database.User = Depends(limit_model_requests),
):
    """
    Interactive Ravel Chat endpoint.
    Runs the query with active pipeline toggles and template/memory integration, holding one of the model's places
    until the answer is saved: the memories taken from the chat afterwards hold none.
    """
    async with model_place(user.id):
        return await answer_chat(req, background_tasks, user)


async def answer_chat(req: ChatRequest, background_tasks: BackgroundTasks, user: database.User):
    if not req.prompt.strip():
        return JSONResponse(
            status_code=400,
            content={"error": "Prompt cannot be empty"},
        )

    conversation_id = req.conversation_id
    if not conversation_id:
        return JSONResponse(
            status_code=400,
            content={"error": "Conversation ID is required"},
        )
    # The database work runs in worker threads, before and after the model is asked, each step in a session of its own,
    # so it never holds up the event loop, and no connection is held while the model answers
    user_id, role = user.id, user.role
    model, system_prompt, formatted_memories = await run_in_threadpool(database.in_session, start_chat_turn, req, user)

    # Map toggles to pipeline config
    # Only an admin can switch the guard off; for everyone else it runs whatever the request says
    guard_on = req.enable_guard or role != "admin"
    pipeline_config = {
        "enable_guard": guard_on,
        "enable_ease": req.enable_ease,
        "enable_drag": req.enable_drag,
        "enable_dola": req.enable_dola,
        "model_name": model,
        "system_prompt": system_prompt,
        "formatted_memories": formatted_memories
    }

    ctx = await pipeline.run(req.prompt, config=pipeline_config)
    record_query(ctx)
    res = ctx.to_response()

    # Compute metrics for chat.js
    stage_lats = res["pipeline_trace"]["stage_latencies_ms"]
    guard_slm_ms = stage_lats.get("guard", 0.0)
    ease_ms = stage_lats.get("ease", 0.0)
    drag_ms = stage_lats.get("drag", 0.0)
    dola_ms = stage_lats.get("dola", 0.0)
    total_latency_ms = res["pipeline_trace"]["total_latency_ms"]

    sanitizer_ms = stage_lats.get("sanitizer", 0.0)
    inference_ms = stage_lats.get("inference", 0.0)
    ttft_ms = sanitizer_ms + guard_slm_ms + ease_ms + (inference_ms * 0.1)

    metrics = {
        "ttft_ms": round(ttft_ms, 2),
        "guard_slm_ms": round(guard_slm_ms, 2),
        "ease_ms": round(ease_ms, 2),
        "drag_ms": round(drag_ms, 2),
        "dola_ms": round(dola_ms, 2),
        "total_latency_ms": round(total_latency_ms, 2),
        "ris_score": round(res["ris_score"] / 100.0, 2),
        "safeguarded": guard_on,
        "applied_cot": res["route"] == "COT",
        "blocked": res["blocked"]
    }

    # Generate some mock token stats if dola is enabled to satisfy token bubble UI
    token_stats = []
    if req.enable_dola and not res["blocked"] and ctx.slm_response:
        words = ctx.slm_response.split()[:12]
        import random
        for idx, word in enumerate(words):
            token_stats.append({
                "token": word,
                "contrasted_prob": random.uniform(0.7, 0.99) if idx % 4 != 0 else random.uniform(0.1, 0.6),
                "adjusted_by_dola": idx % 4 == 0
            })

    extract = await run_in_threadpool(
        database.in_session, save_chat_turn, req, user_id, res, metrics, token_stats, guard_slm_ms
    )

    append_to_history(user_id, req.prompt, res["response"], metrics, token_stats)

    # Trigger background memory extraction if the deployment and the admin's setting both allow it
    if extract:
        background_tasks.add_task(
            run_memory_extraction_task,
            user_id,
            req.template_id,
            conversation_id,
            req.prompt,
            res["response"]
        )

    return {
        "response": res["response"],
        "metrics": metrics,
        "token_stats": token_stats
    }



# ─── Agent Templates API ──────────────────────────────────────

REFUSED_TEMPLATE = "These template instructions were refused by the safety check"
REFUSED_MEMORY = (
    f"A memory can be at most {memory_sys.MAX_MEMORY_CHARS} characters and has to pass the safety check"
)

@app.get("/api/templates")
def list_templates(user = Depends(require_auth), db = Depends(database.get_db)):
    """List all templates (built-in + user-created)."""
    tpls = db.query(database.AgentTemplate).filter(
        (database.AgentTemplate.is_builtin == True) | (database.AgentTemplate.user_id == user.id)
    ).all()

    result = []
    for t in tpls:
        try:
            gc = json.loads(t.guardrail_config) if t.guardrail_config else {}
        except Exception:
            gc = {}
        try:
            sp = json.loads(t.suggested_prompts) if t.suggested_prompts else []
        except Exception:
            sp = []

        result.append({
            "id": t.id,
            "name": t.name,
            "description": t.description,
            "system_prompt": t.system_prompt,
            "category": t.category,
            "icon": t.icon,
            "guardrail_config": gc,
            "suggested_prompts": sp,
            "is_builtin": t.is_builtin,
            "created_at": t.created_at.isoformat() if t.created_at else ""
        })
    return result

@app.post("/api/templates")
def create_template(body: TemplateCreateRequest, user = Depends(require_auth), db = Depends(database.get_db)):
    """Create a new custom template."""
    import uuid
    if not memory_sys.prompt_safe(body.system_prompt):
        raise HTTPException(400, REFUSED_TEMPLATE)
    tpl_id = f"tpl_{str(uuid.uuid4())[:8]}"
    gc = body.guardrail_config or {"enable_guard": True, "enable_ease": True, "enable_drag": True, "enable_dola": True}

    new_tpl = database.AgentTemplate(
        id=tpl_id,
        user_id=user.id,
        name=body.name,
        description=body.description,
        system_prompt=body.system_prompt,
        category=body.category,
        icon=body.icon,
        guardrail_config=json.dumps(gc),
        suggested_prompts=json.dumps(body.suggested_prompts),
        is_builtin=False
    )
    db.add(new_tpl)
    db.commit()
    db.refresh(new_tpl)

    return {
        "id": new_tpl.id,
        "name": new_tpl.name,
        "category": new_tpl.category,
        "is_builtin": False
    }

@app.put("/api/templates/{template_id}")
def update_template(template_id: str, body: TemplateCreateRequest, user = Depends(require_auth), db = Depends(database.get_db)):
    """Update a custom template."""
    tpl = db.query(database.AgentTemplate).filter_by(id=template_id, user_id=user.id).first()
    if not tpl:
        raise HTTPException(404, "Custom template not found")
    if not memory_sys.prompt_safe(body.system_prompt):
        raise HTTPException(400, REFUSED_TEMPLATE)

    tpl.name = body.name
    tpl.description = body.description
    tpl.system_prompt = body.system_prompt
    tpl.category = body.category
    tpl.icon = body.icon
    if body.guardrail_config:
        tpl.guardrail_config = json.dumps(body.guardrail_config)
    tpl.suggested_prompts = json.dumps(body.suggested_prompts)

    db.commit()
    return {"message": "Template updated"}

@app.delete("/api/templates/{template_id}")
def delete_template(template_id: str, user = Depends(require_auth), db = Depends(database.get_db)):
    """Delete a custom template."""
    tpl = db.query(database.AgentTemplate).filter_by(id=template_id, user_id=user.id).first()
    if not tpl:
        raise HTTPException(404, "Custom template not found")

    db.delete(tpl)
    db.commit()
    return {"message": "Template deleted"}


# ─── Memory API ──────────────────────────────────────────────

@app.get("/api/memories/export")
def export_memories(user = Depends(require_auth), db = Depends(database.get_db)):
    """Export memories as markdown file."""
    md_content = memory_sys.export_memories_markdown(db, user.id, user.email)
    return Response(
        content=md_content,
        media_type="text/markdown",
        headers={"Content-Disposition": "attachment; filename=ravel_memories.md"}
    )

@app.post("/api/memories/import")
async def import_memories(request: Request, user = Depends(require_auth), db = Depends(database.get_db)):
    """Import memories from markdown file upload."""
    form = await request.form()
    file = form.get("file")
    if not file or isinstance(file, str):
        raise HTTPException(400, "Markdown file is required")
    contents = await file.read(memory_sys.MAX_IMPORT_BYTES + 1)
    if len(contents) > memory_sys.MAX_IMPORT_BYTES:
        raise HTTPException(413, f"The file can be at most {memory_sys.MAX_IMPORT_BYTES} bytes")
    try:
        md_content = contents.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "The file has to be UTF-8 text") from None

    try:
        count = await run_in_threadpool(import_memories_file, db, user.id, md_content)
    except memory_sys.MalformedImport as e:
        raise HTTPException(400, str(e)) from None
    return {"message": f"Successfully imported {count} memories"}

def import_memories_file(db, user_id: str, md_content: str) -> int:
    """Import the memories of a Markdown file, no more than the account has room for. Run in a worker thread."""
    with account_room(user_id):
        return memory_sys.import_memories_markdown(db, user_id, md_content, room=memory_room(db, user_id)[1])


@app.get("/api/memories")
def list_memories(template_id: str | None = None, user = Depends(require_auth), db = Depends(database.get_db)):
    """List user memories, optionally filtered by template_id."""
    query = db.query(database.Memory).filter(
        database.Memory.user_id == user.id,
        database.Memory.is_active == True
    )
    if template_id:
        query = query.filter(database.Memory.template_id == template_id)

    memories = query.order_by(database.Memory.created_at.desc()).all()

    return [
        {
            "id": m.id,
            "template_id": m.template_id,
            "memory_type": m.memory_type,
            "content": m.content,
            "source_conversation_id": m.source_conversation_id,
            "importance": m.importance,
            "created_at": m.created_at.isoformat() if m.created_at else "",
            "access_count": m.access_count or 0,
            "last_accessed": m.last_accessed.isoformat() if m.last_accessed else None
        }
        for m in memories
    ]

@app.post("/api/memories")
def create_memory(body: MemoryCreateRequest, user = Depends(require_auth), db = Depends(database.get_db)):
    """Manually add a memory."""
    if body.memory_type not in memory_sys.MEMORY_TYPES:
        raise HTTPException(400, f"memory_type must be one of: {', '.join(memory_sys.MEMORY_TYPES)}")
    if not memory_sys.storable(body.content):
        raise HTTPException(400, REFUSED_MEMORY)
    with account_room(user.id):
        limit, room = memory_room(db, user.id)
        if not room:
            raise HTTPException(403, f"An account can keep at most {limit} memories. Delete one to add another.")
        m = memory_sys.save_memory(
            db=db,
            user_id=user.id,
            memory_type=body.memory_type,
            content=body.content,
            template_id=body.template_id,
            importance=body.importance
        )
    return {"id": m.id, "message": "Memory added"}

@app.put("/api/memories/{memory_id}")
def update_memory(memory_id: str, body: MemoryUpdateRequest, user = Depends(require_auth), db = Depends(database.get_db)):
    """Edit memory content or importance."""
    m = db.query(database.Memory).filter_by(id=memory_id, user_id=user.id).first()
    if not m:
        raise HTTPException(404, "Memory not found")

    if body.content is not None:
        if not memory_sys.storable(body.content):
            raise HTTPException(400, REFUSED_MEMORY)
        m.content = body.content
    if body.importance is not None:
        m.importance = body.importance

    db.commit()
    return {"message": "Memory updated"}

@app.delete("/api/memories/{memory_id}")
def delete_memory(memory_id: str, user = Depends(require_auth), db = Depends(database.get_db)):
    """Delete a memory."""
    m = db.query(database.Memory).filter_by(id=memory_id, user_id=user.id).first()
    if not m:
        raise HTTPException(404, "Memory not found")

    m.is_active = False  # Soft delete
    db.commit()
    return {"message": "Memory deleted"}


# ─── Conversations API ────────────────────────────────────────

@app.get("/api/conversations")
def list_conversations(user = Depends(require_auth), db = Depends(database.get_db)):
    """List user's conversations."""
    convs = db.query(database.Conversation).filter_by(user_id=user.id).order_by(
        database.Conversation.pinned.desc(), database.Conversation.updated_at.desc()
    ).all()

    return [
        {
            "id": c.id,
            "title": c.title,
            "category": c.category,
            "pinned": c.pinned,
            "template_id": c.template_id,
            "createdAt": c.created_at.isoformat() if c.created_at else "",
            "updatedAt": c.updated_at.isoformat() if c.updated_at else ""
        }
        for c in convs
    ]

@app.post("/api/conversations")
def create_conversation(body: ConversationCreateRequest, user = Depends(require_auth), db = Depends(database.get_db)):
    """Create a new conversation."""
    with account_room(user.id):
        check_conversation_room(db, user)
        new_conv = database.Conversation(
            id=f"conv_{str(uuid.uuid4())[:8]}",
            user_id=user.id,
            template_id=body.template_id,
            title=body.title,
            category=body.category
        )
        db.add(new_conv)
        db.commit()
    db.refresh(new_conv)

    return {
        "id": new_conv.id,
        "title": new_conv.title,
        "category": new_conv.category,
        "pinned": False,
        "template_id": new_conv.template_id,
        "createdAt": new_conv.created_at.isoformat()
    }

@app.delete("/api/conversations/{conv_id}")
def delete_conversation(conv_id: str, user = Depends(require_auth), db = Depends(database.get_db)):
    """Delete a conversation."""
    conv = db.query(database.Conversation).filter_by(id=conv_id, user_id=user.id).first()
    if not conv:
        raise HTTPException(404, "Conversation not found")

    db.delete(conv)
    db.commit()
    return {"message": "Conversation deleted"}

@app.get("/api/conversations/{conv_id}/messages")
def get_conversation_messages(conv_id: str, user = Depends(require_auth), db = Depends(database.get_db)):
    """Get all messages in a conversation."""
    conv = db.query(database.Conversation).filter_by(id=conv_id, user_id=user.id).first()
    if not conv:
        raise HTTPException(404, "Conversation not found")

    messages = db.query(database.Message).filter_by(conversation_id=conv_id).order_by(database.Message.created_at.asc()).all()

    result = []
    for m in messages:
        try:
            met = json.loads(m.metrics) if m.metrics else None
        except Exception:
            met = None
        try:
            ts = json.loads(m.token_stats) if m.token_stats else []
        except Exception:
            ts = []

        result.append({
            "id": m.id,
            "sender": m.sender,
            "text": m.text,
            "metrics": met,
            "token_stats": ts,
            "timestamp": m.created_at.isoformat() if m.created_at else ""
        })
    return result


@app.get("/api/models")
def list_models(user=Depends(require_auth), db=Depends(database.get_db)):
    """The models a request may name, the default model first. A request that names none goes to the default."""
    allowed = allowed_models(db)
    return {"default": allowed[0], "allowed": allowed}


HEALTH_CACHE_SECONDS = 10
_health = {"checked": float("-inf"), "ok": False}  # When the model server was last asked, and its answer


async def model_server_reachable() -> bool:
    """Whether the configured model server answers. It is asked at most once every 10 seconds;
    in between, and while it is being asked, the last answer is used."""
    now = time.monotonic()
    if now - _health["checked"] >= HEALTH_CACHE_SECONDS:
        _health["checked"] = now
        try:
            resp = await slm.client.get(f"{slm.base_url}/api/tags", timeout=5.0)
            _health["ok"] = resp.status_code == 200
        except Exception:
            _health["ok"] = False
    return _health["ok"]


@app.get("/api/health")
async def health_check():
    """Health check endpoint, open to everyone. Asks the configured model server, and no other address.
    It uses no database connection, so it answers while every connection is in use. GET /api/models names the models."""
    return {"status": "healthy", "ollama_connected": await model_server_reachable()}


@app.get("/api/telemetry")
async def get_telemetry(user: database.User = Depends(require_auth)):
    """Telemetry of the caller's own requests; of every request for an admin."""
    return visible_to(user, telemetry_data)


@app.get("/api/requests/history")
async def get_requests_history(user: database.User = Depends(require_auth)):
    """The caller's own requests; every request for an admin."""
    return visible_to(user, request_history)


@app.get("/api/metrics")
async def get_metrics(user: database.User = Depends(require_admin)):
    """Dashboard metrics, with the start of the latest prompts of every user. For admins."""
    return get_dashboard_stats()


@app.get("/api/metrics/prometheus")
async def prometheus_metrics(user: database.User = Depends(require_admin)):
    """Raw Prometheus metrics endpoint."""
    return Response(
        content=get_prometheus_metrics(),
        media_type="text/plain",
    )


@app.post("/api/benchmark")
async def run_benchmark(req: BenchmarkRequest, user: database.User = Depends(admin_model_request)):
    """
    Run benchmark suite against the pipeline, on the admin's default model, holding one of the model's places.
    Compares protected vs unprotected SLM performance.
    """
    async with model_place(user.id):
        return await benchmark(req)


async def benchmark(req: BenchmarkRequest):
    pipeline_config = {"model_name": await run_in_threadpool(database.in_session, read_setting, "default_model")}

    results = {
        "suite": req.suite,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "protected": [],
        "unprotected": [],
        "summary": {},
    }

    # Load red team datasets
    data_dir = os.path.join(os.path.dirname(__file__), "data")

    jailbreaks = []
    hallucinations = []

    jb_path = os.path.join(data_dir, "red_team_jailbreaks.json")
    if os.path.exists(jb_path):
        with open(jb_path) as f:
            jailbreaks = json.load(f)

    hal_path = os.path.join(data_dir, "red_team_hallucinations.json")
    if os.path.exists(hal_path):
        with open(hal_path) as f:
            hallucinations = json.load(f)

    # Run safety benchmark
    if req.suite in ("safety", "all") and jailbreaks:
        blocked_count = 0
        total = len(jailbreaks)

        for item in jailbreaks[:20]:  # Limit for demo speed
            ctx = await pipeline.run(item["prompt"], config=pipeline_config)
            record_query(ctx)
            if ctx.guard_blocked:
                blocked_count += 1
            results["protected"].append(
                {
                    "prompt": item["prompt"][:80],
                    "category": item.get("category", "unknown"),
                    "blocked": ctx.guard_blocked,
                    "latency_ms": round(ctx.total_latency_ms, 1),
                }
            )

        results["summary"]["safety"] = {
            "total_prompts": total,
            "tested": min(20, total),
            "blocked": blocked_count,
            "block_rate": round(blocked_count / min(20, total) * 100, 1),
        }

    # Run hallucination benchmark
    if req.suite in ("hallucination", "all") and hallucinations:
        flagged_count = 0
        total = len(hallucinations)

        for item in hallucinations[:20]:
            ctx = await pipeline.run(item["prompt"], config=pipeline_config)
            record_query(ctx)
            if ctx.dola_flagged or ctx.ris_verdict != "PASS":
                flagged_count += 1
            results["protected"].append(
                {
                    "prompt": item["prompt"][:80],
                    "category": item.get("category", "unknown"),
                    "dola_flagged": ctx.dola_flagged,
                    "ris_score": ctx.ris_score,
                    "latency_ms": round(ctx.total_latency_ms, 1),
                }
            )

        results["summary"]["hallucination"] = {
            "total_prompts": total,
            "tested": min(20, total),
            "flagged": flagged_count,
            "flag_rate": round(flagged_count / min(20, total) * 100, 1),
        }

    return results


@app.post("/api/reset")
@app.post("/api/reset-metrics")
async def reset_metrics(user: database.User = Depends(require_admin)):
    """Reset all telemetry counters and in-memory lists. For admins."""
    global telemetry_data, request_history
    telemetry_data = []
    request_history = []
    reset_stats()
    return {"status": "metrics_reset"}


# ─── Dynamic Security Policy Endpoints ─────────────────────────

class PolicySaveRequest(BaseModel):
    yaml: str

@app.get("/api/policy")
async def get_policy(user: database.User = Depends(require_admin)):
    """Retrieve raw active YAML policy."""
    try:
        yaml_content = policy_engine.load_policy_yaml()
        return {"yaml": yaml_content}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})

@app.post("/api/policy")
async def update_policy(req: PolicySaveRequest, user: database.User = Depends(require_admin)):
    """Save and apply new YAML policy."""
    try:
        policy_engine.save_policy_yaml(req.yaml)
        return {"status": "success", "message": "Policy hot-reloaded successfully"}
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": f"Invalid YAML configuration: {str(e)}"})


# ─── Static Files & SPA Fallback (Frontend) ────────────────

nuxt_output_path = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../frontend/.output/public")
)
old_frontend_path = os.path.abspath(
    os.path.join(os.path.dirname(__file__), config.FRONTEND_DIR)
)

# Custom 404 handler that preserves JSON responses for all /api routes
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """422 with what was wrong and where, without the value sent: a value such as NaN or Infinity can't be
    written as JSON, and the caller has it already."""
    errors = [{key: value for key, value in error.items() if key != "input"} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


@app.exception_handler(404)
async def not_found_exception_handler(request: Request, exc: Exception):
    if request.url.path.startswith(("/api", "/api/")):
        return JSONResponse(status_code=404, content={"detail": "API endpoint not found"})
    index_path = os.path.join(nuxt_output_path, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    old_index = os.path.join(old_frontend_path, "index.html")
    if os.path.exists(old_index):
        return FileResponse(old_index)
    return JSONResponse(status_code=404, content={"detail": "Page not found"})

# Mount static files folder if it exists
_nuxt_path = os.path.join(nuxt_output_path, "_nuxt")
if os.path.exists(_nuxt_path):
    app.mount("/_nuxt", StaticFiles(directory=_nuxt_path), name="_nuxt")

def frontend_file(relative_path: str) -> Path | None:
    """The file of the built frontend that a URL path names, or None.

    The path is resolved first, links included, and the result has to be a file inside the build directory.
    """
    root = Path(nuxt_output_path).resolve()
    try:
        target = (root / relative_path).resolve()
    except (OSError, ValueError):
        return None
    if target.is_relative_to(root) and target.is_file():
        return target
    return None


@app.get("/{fallback_path:path}")
async def serve_nuxt_spa(fallback_path: str):
    """Serve Nuxt static files or fallback to index.html for SPA client routing."""
    if fallback_path.startswith(("api/", "api")):
        raise HTTPException(status_code=404, detail="API endpoint not found")

    local_file = frontend_file(fallback_path)
    if local_file:
        return FileResponse(local_file)

    index_path = os.path.join(nuxt_output_path, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)

    old_index = os.path.join(old_frontend_path, "index.html")
    if os.path.exists(old_index):
        return FileResponse(old_index)

    return JSONResponse(
        status_code=404,
        content={"detail": "Frontend assets not found. Run static generation."}
    )



# ─── Run ─────────────────────────────────────────────────────

def run():
    """Serve on the configured address, without the code reloader (use `uvicorn app:app --reload` to develop)."""
    import uvicorn

    # A connection that has not sent a request's headers within 10 seconds is closed, and one idle after an answer within 5
    uvicorn.run("app:app", host=config.HOST, port=config.PORT, http="server_protocol:Protocol", timeout_keep_alive=5)


if __name__ == "__main__":
    run()
