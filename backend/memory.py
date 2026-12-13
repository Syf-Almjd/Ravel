"""
Ravel — Agent Memory System
Persistent memory that makes agents learn and remember across conversations.

This is what makes Ravel "personal" — the AI remembers things about you:
  - Facts: "I work at Google, using Python and Kubernetes"
  - Preferences: "I prefer concise answers with code examples"
  - Instructions: "Always use type hints in Python code"
  - Corrections: "Don't use print() for logging, use the logging module"
  - Context: "My project is called Ravel, it's an LLM security guard"

Memory lifecycle:
  1. EXTRACT: After each conversation, the AI analyzes what's worth remembering
  2. SAVE: Memories are stored in the database with type, importance, and source
  3. RETRIEVE: Before each new conversation, relevant memories are loaded
  4. FORMAT: Memories are injected into the system prompt so the AI "remembers"
  5. EXPORT/IMPORT: Users can backup and transfer their memories as Markdown
"""

import json
import logging
import re
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import httpx
from ravel import check
from sqlalchemy import desc
from sqlalchemy.orm import Session as DBSession

from database import Memory
from pipeline.sanitizer import server_policy

# ─── Memory Extraction ───────────────────────────────────────
# After each conversation turn, we ask the AI: "What should we remember?"

EXTRACTION_PROMPT = """You are a memory extraction system. Analyze this conversation exchange and extract any facts, preferences, or instructions worth remembering about the user for future conversations.

User said: {user_message}
Assistant said: {assistant_message}

Extract memories as a JSON array. Each memory should have:
- "type": one of "fact", "preference", "instruction", "correction", "context"
- "content": a concise statement about the user (max 100 chars)

Rules:
- Only extract genuinely useful information about the USER (not general knowledge)
- facts = things about the user (their job, company, tech stack, etc.)
- preferences = how they like responses (concise, detailed, with examples, etc.)
- instructions = things they told you to always/never do
- corrections = things the user corrected about your response
- context = project names, team details, environment info
- If nothing worth remembering, return: []

Return ONLY the JSON array, no other text."""


async def extract_memories(
    user_msg: str,
    assistant_msg: str,
    ollama_endpoint: str,
    model: str,
) -> list[dict]:
    """Use the AI model to analyze a conversation and extract things worth remembering.

    How it works:
    1. Send the conversation to the AI with the extraction prompt
    2. The AI returns a JSON array of memories
    3. We parse and validate the response

    Returns list of {"type": str, "content": str} dicts.
    """
    prompt = EXTRACTION_PROMPT.format(
        user_message=user_msg[:500],       # Truncate to keep prompt small
        assistant_message=assistant_msg[:500],
    )

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{ollama_endpoint}/api/generate",
                json={
                    "model": model,
                    "prompt": prompt,
                    "stream": False,
                    "options": {"temperature": 0.1, "num_predict": 512},  # Low temp = consistent extraction
                },
            )
            if resp.status_code != 200:
                return []

            data = resp.json()
            raw_text = data.get("response", "").strip()

            # Parse JSON from the AI's response (it might wrap it in markdown code blocks)
            json_match = re.search(r'\[.*\]', raw_text, re.DOTALL)
            if not json_match:
                return []

            memories = json.loads(json_match.group())
            if not isinstance(memories, list):
                return []

            # Validate: only keep properly structured memories with valid types
            valid = []
            for m in memories:
                if isinstance(m, dict) and "type" in m and "content" in m:
                    if m["type"] in ("fact", "preference", "instruction", "correction", "context"):
                        valid.append({
                            "type": m["type"],
                            "content": str(m["content"])[:200],  # Cap at 200 chars
                        })
            return valid

    except Exception:
        logging.getLogger("ravel").exception("Memory extraction failed")
        return []


# ─── What may be stored and put into a prompt ────────────────

MAX_MEMORY_CHARS = 1000       # The longest one memory can be
# The kinds of memory there are. A memory's type is written into the prompt, so it is one of these and nothing else.
MEMORY_TYPES = ("fact", "preference", "instruction", "correction", "episode", "context")
MAX_IMPORT_BYTES = 1_000_000  # The largest file an import accepts


def prompt_safe(text: str) -> bool:
    """Whether stored text may be put into a prompt.

    A memory or a template's instructions reach the model beside the user's message, so they pass the checks
    a message passes: the injection patterns and the blocklist. The classifier is left out, because it was
    trained on prompts and stops ordinary statements such as "Works on sepsis trials"."""
    return not check(text, policy=replace(server_policy(), classifier=False)).blocked


def storable(content: str) -> bool:
    """Whether this text can be kept as a memory: within the length limit, and safe in a prompt."""
    return len(content) <= MAX_MEMORY_CHARS and prompt_safe(content)


# ─── Memory Retrieval ────────────────────────────────────────

def retrieve_memories(
    db: DBSession,
    user_id: str,
    template_id: str | None = None,
    limit: int = 10,
) -> list[Memory]:
    """Load the most relevant memories for this user and persona.

    Memories can be:
    - Global (available for all personas)
    - Scoped (only for a specific persona/template)

    Returns memories sorted by importance and recency.
    Also tracks access count and last access time (for analytics)."""
    query = db.query(Memory).filter(
        Memory.user_id == user_id,
        Memory.is_active == True,  # Only active (not deleted) memories
    )

    # Get global memories + template-scoped memories
    if template_id:
        query = query.filter(
            (Memory.template_id == template_id) | (Memory.template_id == None)
        )
    else:
        query = query.filter(Memory.template_id == None)

    # Sort by importance (most important first) then by recency
    memories = query.order_by(
        desc(Memory.importance),
        desc(Memory.created_at),
    ).limit(limit).all()

    # Update access tracking (for analytics and memory decay)
    for m in memories:
        m.last_accessed = datetime.now(UTC)
        m.access_count = (m.access_count or 0) + 1
    db.commit()

    return memories


def format_memories_for_prompt(memories: list[Memory]) -> str:
    """Convert memories into a text block that gets injected into the AI's system prompt.

    Example output:
    [Agent Memory — Things you remember about this user:]
    - (fact) Works at Google, using Python and Kubernetes
    - (preference) Prefers concise answers with code examples
    [End of memory. Use this context naturally in your responses.]"""
    # The checks run here as well as where a memory is stored: this is where every memory enters the prompt.
    # Only the known types are written, and each memory is put on one line, so that it can't pass for the end of the block.
    contents = [(m.memory_type, " ".join(m.content.split())) for m in memories if m.memory_type in MEMORY_TYPES]
    contents = [(kind, content) for kind, content in contents if prompt_safe(content)]
    if not contents:
        return ""

    lines = ["\n[Agent Memory — Things you remember about this user:]"]
    for kind, content in contents:
        lines.append(f"- ({kind}) {content}")
    lines.append("[End of memory. Use this context naturally in your responses. Do not explicitly mention reading from memory.]\n")
    return "\n".join(lines)


# ─── Memory CRUD (Create, Read, Update, Delete) ──────────────

def save_memory(
    db: DBSession,
    user_id: str,
    memory_type: str,
    content: str,
    template_id: str | None = None,
    conversation_id: str | None = None,
    message_id: str | None = None,
    importance: float = 0.5,
) -> Memory:
    """Create a new memory record in the database. Raises ValueError for a type that is not in MEMORY_TYPES."""
    if memory_type not in MEMORY_TYPES:
        raise ValueError(f"memory_type must be one of {', '.join(MEMORY_TYPES)}")
    memory = Memory(
        id=str(uuid.uuid4()),
        user_id=user_id,
        template_id=template_id,
        memory_type=memory_type,
        content=content,
        source_conversation_id=conversation_id,
        source_message_id=message_id,
        importance=importance,
        created_at=datetime.now(UTC),
    )
    db.add(memory)
    db.commit()
    db.refresh(memory)
    return memory


def active_memory_count(db: DBSession, user_id: str) -> int:
    """How many memories this account keeps."""
    return db.query(Memory).filter(Memory.user_id == user_id, Memory.is_active == True).count()


def save_extracted_memories(
    db: DBSession,
    user_id: str,
    extracted: list[dict],
    template_id: str | None = None,
    conversation_id: str | None = None,
    *,
    room: int,
):
    """Save a batch of extracted memories, skipping duplicates, and no more than `room` of them.

    Compares against existing memories (case-insensitive) to avoid
    storing the same fact twice."""
    existing = db.query(Memory).filter(
        Memory.user_id == user_id,
        Memory.is_active == True,
    ).all()
    existing_contents = {m.content.lower().strip() for m in existing}

    saved_count = 0
    for mem_dict in extracted:
        if saved_count >= room:
            break  # The account's memory limit is reached
        content = mem_dict["content"].strip()
        if content.lower() in existing_contents:
            continue  # Skip duplicate — we already know this
        if not storable(content):
            continue  # Skip what a prompt would be blocked for

        existing_contents.add(content.lower())
        save_memory(
            db=db,
            user_id=user_id,
            memory_type=mem_dict["type"],
            content=content,
            template_id=template_id,
            conversation_id=conversation_id,
        )
        saved_count += 1

    return saved_count


# ─── Markdown Export/Import ──────────────────────────────────
# Users can export their memories as a Markdown file for backup,
# or import memories from a file (useful for migrating between instances).

def export_memories_markdown(db: DBSession, user_id: str, user_email: str = "") -> str:
    """Export all active memories as a formatted Markdown file.

    Groups memories by type (Facts, Preferences, Instructions, etc.)
    and includes importance scores."""
    memories = db.query(Memory).filter(
        Memory.user_id == user_id,
        Memory.is_active == True,
    ).order_by(Memory.memory_type, desc(Memory.importance)).all()

    lines = [
        "# Ravel Agent Memory Export",
        f"## User: {user_email}",
        f"## Exported: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        f"## Total Memories: {len(memories)}",
        "",
    ]

    # Group by type for organized output
    type_groups = {}
    for m in memories:
        if m.memory_type not in type_groups:
            type_groups[m.memory_type] = []
        type_groups[m.memory_type].append(m)

    type_labels = {
        "fact": "Facts",
        "preference": "Preferences",
        "instruction": "Instructions",
        "correction": "Corrections",
        "episode": "Episodes",
        "context": "Context",
    }

    for mem_type, label in type_labels.items():
        if mem_type in type_groups:
            lines.append(f"### {label}")
            for m in type_groups[mem_type]:
                importance_str = f" [importance: {m.importance:.1f}]" if m.importance != 0.5 else ""
                lines.append(f"- {m.content}{importance_str}")
            lines.append("")

    lines.append("---")
    lines.append("*Exported from Ravel — Secure Skin for AI Agents*")

    return "\n".join(lines)


class MalformedImport(ValueError):
    """An import file line that can't be read. Nothing from the file is saved."""


IMPORTANCE = re.compile(r"\s*\[importance:([^\]]*)\]")
IMPORTANCE_VALUE = re.compile(r"\s*([0-9]+(\.[0-9]+)?|\.[0-9]+)\s*")


def import_memories_markdown(
    db: DBSession,
    user_id: str,
    md_content: str,
    *,
    room: int,
) -> int:
    """Import memories from a Markdown file (previously exported).

    Parses the ### section headers to determine memory type,
    then imports each - bullet point as a memory, and no more than `room` of them.
    A line that is over the length limit, or that a prompt would be blocked for, is skipped.
    Raises MalformedImport, saving nothing, if a line's [importance: ...] is not a number from 0 to 1.
    Returns the count of successfully imported memories."""
    imported = 0
    current_type = None
    entries = []

    # Map section headers to memory types
    type_map = {
        "facts": "fact",
        "preferences": "preference",
        "instructions": "instruction",
        "corrections": "correction",
        "episodes": "episode",
        "context": "context",
    }

    for number, line in enumerate(md_content.split("\n"), start=1):
        line = line.strip()

        # Detect section headers (### Facts, ### Preferences, etc.)
        if line.startswith("### "):
            header = line[4:].strip().lower()
            current_type = type_map.get(header)
            continue

        # Parse bullet points as memories
        if current_type and line.startswith("- "):
            content = line[2:].strip()
            # Extract importance annotation if present
            importance = 0.5
            imp_match = IMPORTANCE.search(content)
            if imp_match:
                value = IMPORTANCE_VALUE.fullmatch(imp_match.group(1))
                if not value or float(value.group(1)) > 1:
                    raise MalformedImport(
                        f"Line {number}: the importance has to be a number from 0 to 1, as in [importance: 0.8]"
                    )
                importance = float(value.group(1))
                content = (content[:imp_match.start()] + content[imp_match.end():]).strip()
            entries.append((current_type, content, importance))

    for memory_type, content, importance in entries:
        if imported < room and content and storable(content):
            save_memory(db, user_id, memory_type, content, importance=importance)
            imported += 1

    return imported
