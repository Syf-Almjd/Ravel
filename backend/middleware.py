"""
Ravel — Auth Middleware
Handles JWT token creation/validation, rate limiting, and route protection.
This is the "gatekeeper" — it checks who you are before letting you access routes.
"""

import os
import secrets  # For generating cryptographically secure random values
import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt  # PyJWT — JSON Web Token library for creating/verifying tokens
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session as DBSession

import config
from database import Session as SessionModel
from database import User, get_db

# ─── JWT Configuration ───────────────────────────────────────
# JWT tokens are how we keep users logged in without storing passwords in cookies.

JWT_ALGORITHM = "HS256"       # HMAC-SHA256 (standard signing algorithm)
MIN_SECRET_CHARS = 32

# The secret key signs tokens: whoever has it can sign a token for any account.
# It comes from the RAVEL_JWT_SECRET environment variable, or from a file that only the server's user can read,
# written on first run so that it survives restarts.
SECRET_KEY_PATH = os.path.join(os.path.dirname(__file__), "data", ".secret_key")


def load_or_create_secret(path: str = SECRET_KEY_PATH, environ=os.environ) -> str:
    """The signing secret: from the environment, else from the key file, which is created if it isn't there.

    The key file is created readable and writable by its owner only, and an existing key file is set to the same.
    A secret shorter than 32 characters stops the server instead of signing with it."""
    secret = environ.get("RAVEL_JWT_SECRET")
    if secret is None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            os.chmod(path, 0o600)
            with open(path) as f:
                secret = f.read().strip()
        else:
            secret = secrets.token_hex(32)
            with os.fdopen(descriptor, "w") as f:
                f.write(secret)
    if len(secret) < MIN_SECRET_CHARS:
        raise ValueError(
            "the token signing secret must be at least 32 characters: "
            f"set RAVEL_JWT_SECRET, or delete {path} so that a new one is written"
        )
    return secret


JWT_SECRET = load_or_create_secret()


# ─── JWT Token Operations ────────────────────────────────────

def create_jwt(user_id: str, role: str) -> tuple[str, str, datetime]:
    """Create a signed JWT token for a user.
    Returns (token_string, unique_token_id, expiry_datetime)."""
    jti = str(uuid.uuid4())  # Unique ID for this token (used for revocation)
    now = datetime.now(UTC)
    exp = now + timedelta(hours=config.JWT_EXPIRY_HOURS)
    payload = {
        "sub": user_id,       # "subject" — who this token belongs to
        "role": role,          # Their role (admin/user) — checked by require_admin
        "jti": jti,            # Unique token ID — checked during revocation
        "exp": exp,            # Expiry time — token is invalid after this
        "iat": now,            # "issued at" — when was this token created
    }
    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    return token, jti, exp


def decode_jwt(token: str) -> dict:
    """Decode and verify a JWT token. Returns the payload dict.
    Raises HTTP 401 if token is expired or tampered with."""
    try:
        return jwt.decode(
            token, JWT_SECRET, algorithms=[JWT_ALGORITHM], options={"require": ["exp", "sub", "jti"]}
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")


# ─── Rate Limiter ────────────────────────────────────────────
# Limits how many login attempts are made per client address and per account,
# and how many prompts each account sends to the model.
# The counts live in this process: run one server process, or put a shared limiter in front of several.

_rate_limit_store: dict[str, list[float]] = {}  # key (an address or an account) → times of its attempts
RATE_LIMIT_MAX = 5       # Max 5 login attempts per window
RATE_LIMIT_WINDOW = 60   # Within 60 seconds
RATE_LIMIT_KEYS = 10_000  # Above this many keys, the ones whose window has passed are dropped
MODEL_REQUEST_LIMIT = 20  # Prompts an account may send to the model per window; an admin is not limited
LOGIN_LIMITED = "Too many authentication attempts. Try again in 60 seconds."

def check_rate_limit(key: str, limit: int = RATE_LIMIT_MAX, detail: str = LOGIN_LIMITED):
    """Count an attempt for this key. Raises 429 once the key has made `limit` attempts in the window."""
    now = time.time()
    if len(_rate_limit_store) >= RATE_LIMIT_KEYS:
        for old in [k for k, times in _rate_limit_store.items() if now - times[-1] >= RATE_LIMIT_WINDOW]:
            del _rate_limit_store[old]

    # Keep only the attempts inside the window
    recent = [t for t in _rate_limit_store.get(key, ()) if now - t < RATE_LIMIT_WINDOW]
    if len(recent) >= limit:
        raise HTTPException(status_code=429, detail=detail)

    # Record this attempt
    recent.append(now)
    _rate_limit_store[key] = recent


# ─── FastAPI Dependencies ────────────────────────────────────
# These are used as `Depends()` in route handlers to enforce auth.

def _extract_token(request: Request) -> str | None:
    """Pull the JWT from the Authorization header, the only place it is read from.

    A browser never attaches that header by itself, so a page on another site can't act as a logged-in user."""
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header[7:]  # Strip "Bearer " to get just the token
    return None


async def get_current_user(
    request: Request,
    db: DBSession = Depends(get_db),
) -> User | None:
    """Extract JWT from request, validate it, and return the User object.
    Returns None if no valid token found (does NOT raise an error).
    Use this for optional auth — routes that work with or without login."""
    token = _extract_token(request)
    if not token:
        return None

    try:
        payload = decode_jwt(token)
    except HTTPException:
        return None

    user_id = payload["sub"]

    # A token counts only while its session is on record for this user and not revoked (e.g. by logging out)
    session = db.query(SessionModel).filter_by(token_jti=payload["jti"]).first()
    if not session or session.revoked or session.user_id != user_id:
        return None

    # Look up the user and make sure they're not banned
    user = db.query(User).filter_by(id=user_id).first()
    if not user or not user.is_active:
        return None

    return user


async def require_auth(
    request: Request,
    db: DBSession = Depends(get_db),
) -> User:
    """FastAPI dependency — use this to protect a route.
    Returns the authenticated User, or raises 401 if not logged in.
    Usage: `user: User = Depends(require_auth)`"""
    user = await get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user


async def require_admin(
    user: User = Depends(require_auth),
) -> User:
    """FastAPI dependency — use this to restrict a route to admins only.
    Returns the admin User, or raises 403 if they're not an admin.
    Usage: `user: User = Depends(require_admin)`"""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


async def limit_model_requests(user: User = Depends(require_auth)) -> User:
    """FastAPI dependency for a route that sends a prompt to the model.
    Returns the authenticated User, or raises 429 once a user who is not an admin has sent the limit for the window."""
    if user.role != "admin":
        check_rate_limit(f"model:{user.id}", MODEL_REQUEST_LIMIT, "Too many requests. Try again in 60 seconds.")
    return user
