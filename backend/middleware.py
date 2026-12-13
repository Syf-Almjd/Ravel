"""
Ravel — Auth Middleware
Handles JWT token creation/validation, rate limiting, and route protection.
This is the "gatekeeper" — it checks who you are before letting you access routes.
"""

import hashlib
import hmac
import math
import os
import re
import secrets  # For generating cryptographically secure random values
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import jwt  # PyJWT — JSON Web Token library for creating/verifying tokens
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session as DBSession

import config
from database import Session as SessionModel
from database import User, get_db, in_session

# ─── JWT Configuration ───────────────────────────────────────
# JWT tokens are how we keep users logged in without storing passwords in cookies.

JWT_ALGORITHM = "HS256"       # HMAC-SHA256 (standard signing algorithm)
MIN_SECRET_CHARS = 32

# The secret key signs tokens: whoever has it can sign a token for any account.
# It comes from the RAVEL_JWT_SECRET environment variable, or from a file that only the server's user can read,
# written on first run so that it survives restarts.
SECRET_KEY_PATH = os.path.join(config.DATA_DIR, ".secret_key")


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


# A server moved to a new data directory is refused before a new key is written there (config.check_data_dir)
config.check_data_dir()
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
# Limits how many login attempts are made per client address, and how many prompts each account sends to the model.
# The counts live in this process: run one server process, or put a shared limiter in front of several.
# Route handlers run in worker threads, so every read and write of the two stores below holds this lock.

_limits_lock = threading.RLock()
_rate_limit_store: dict[str, list[float]] = {}  # key (an address or an account) → times of its attempts
RATE_LIMIT_MAX = 5       # Max 5 login attempts per window
RATE_LIMIT_WINDOW = 60   # Within 60 seconds
RATE_LIMIT_KEYS = 10_000  # Above this many keys, the ones whose window has passed are dropped
MODEL_REQUEST_LIMIT = 20  # Prompts an account may send to the model per window; an admin is not limited
LOGIN_LIMITED = "Too many authentication attempts. Try again in 60 seconds."

def check_rate_limit(key: str, limit: int = RATE_LIMIT_MAX, detail: str = LOGIN_LIMITED):
    """Count an attempt for this key. Raises 429 once the key has made `limit` attempts in the window."""
    with _limits_lock:
        now = time.time()
        _drop_old_keys(_rate_limit_store, RATE_LIMIT_WINDOW, now)

        # Keep only the attempts inside the window
        recent = [t for t in _rate_limit_store.get(key, ()) if now - t < RATE_LIMIT_WINDOW]
        if len(recent) >= limit:
            raise HTTPException(status_code=429, detail=detail)

        # Record this attempt
        recent.append(now)
        _rate_limit_store[key] = recent


def _drop_old_keys(store: dict[str, list[float]], window: float, now: float):
    """Above RATE_LIMIT_KEYS keys, drop the keys whose last time is older than the window. Called holding the lock."""
    if len(store) >= RATE_LIMIT_KEYS:
        for old in [k for k, times in store.items() if now - times[-1] >= window]:
            del store[old]


# ─── Failed logins on an account ─────────────────────────────
# An account's failed logins are remembered for 15 minutes, and so is each address they came from.
# After 5 of them, the next attempt on the account has to wait 1 second after the last failure, and the wait
# doubles with each new failure, up to 5 minutes. An address with no failed login on the account in those
# 15 minutes does not wait, so failures from elsewhere don't keep the owner out, unless the account has had
# 20 or more failed logins in that time. A browser that has logged in to the account before (it has the account's
# device cookie) waits from 100 failed logins instead of 20, and like any other when its own address has failed.
# An attempt counts as a failed login from the moment it starts until its password is found correct, so attempts
# made at the same time each see the others.

LOGIN_FAILURE_WINDOW = 900   # Seconds a failed login is remembered
LOGIN_FREE_FAILURES = 5      # Failed logins on an account before an attempt has to wait
LOGIN_MAX_WAIT = 300         # The longest wait, in seconds
LOGIN_ATTACK_FAILURES = 20   # From this many failed logins on an account, every address waits
LOGIN_DEVICE_ATTACK_FAILURES = 100  # From this many, a browser with the account's device cookie waits too
_failed_logins: dict[str, list[float]] = {}  # "account:<hash>" and "account:<hash>|<address>" → failure times


def _account_key(account: str) -> str:
    """The store's key for an account: a hash of its email, trimmed and lower-cased, so that every spelling of the
    email counts on the same account and a key is the same size whatever the email."""
    return "account:" + hashlib.sha256(account.strip().lower().encode("utf-8")).hexdigest()


def _recent_failures(key: str, now: float) -> list[float]:
    return [t for t in _failed_logins.get(key, ()) if now - t < LOGIN_FAILURE_WINDOW]


def check_login_wait(account: str, address: str, known_device: bool = False):
    """Raises 429, with Retry-After, when an attempt on this account from this address comes before its wait is over.
    known_device: the attempt comes from a browser that has logged in to this account before."""
    with _limits_lock:
        now = time.time()
        key = _account_key(account)
        failures = _recent_failures(key, now)
        if len(failures) < LOGIN_FREE_FAILURES:
            return
        under_attack = len(failures) >= (LOGIN_DEVICE_ATTACK_FAILURES if known_device else LOGIN_ATTACK_FAILURES)
        if not under_attack and not _recent_failures(f"{key}|{address}", now):
            return
        wait = min(2 ** (len(failures) - LOGIN_FREE_FAILURES), LOGIN_MAX_WAIT)
        remaining = failures[-1] + wait - now
    if remaining > 0:
        seconds = math.ceil(remaining)
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed logins on this account. Try again in {seconds} second{'s' * (seconds != 1)}.",
            headers={"Retry-After": str(seconds)},
        )


def record_failed_login(account: str, address: str) -> float:
    """Remember a failed login on this account from this address. Returns the time it was recorded at."""
    with _limits_lock:
        now = time.time()
        _drop_old_keys(_failed_logins, LOGIN_FAILURE_WINDOW, now)
        account_key = _account_key(account)
        for key in (account_key, f"{account_key}|{address}"):
            _failed_logins[key] = [*_recent_failures(key, now), now]
        return now


def start_login_attempt(account: str, address: str, known_device: bool = False) -> float:
    """check_login_wait, then count the attempt as a failed login, in one step. Returns the time it was counted at,
    which login_succeeded takes once the password is found correct."""
    with _limits_lock:
        check_login_wait(account, address, known_device)
        return record_failed_login(account, address)


def login_succeeded(account: str, address: str, started: float):
    """Take back the failed login that start_login_attempt counted at `started`."""
    account_key = _account_key(account)
    with _limits_lock:
        for key in (account_key, f"{account_key}|{address}"):
            times = _failed_logins.get(key, [])
            if started in times:
                times.remove(started)
            if not times:
                _failed_logins.pop(key, None)


# ─── Device cookie ───────────────────────────────────────────
# A login gives the browser a cookie that says it has logged in to this account: the account's id, when it was
# given, and an HMAC of both and of the account's password hash, made with the server's secret, so that setting a
# new password ends every cookie given before it. It is HttpOnly and SameSite=Strict, sent only to /api/auth, kept
# for a year, and cleared at logout.

DEVICE_COOKIE = "ravel_device"
DEVICE_COOKIE_PATH = "/api/auth"
DEVICE_MAX_AGE = 365 * 24 * 3600  # Seconds


def _device_mac(user: User, issued: int) -> str:
    message = f"ravel-device:{user.id}:{issued}:{user.password_hash}"
    return hmac.new(JWT_SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()


def _device_cookie_options(request: Request) -> dict:
    """Secure when the request came over HTTPS."""
    return {"path": DEVICE_COOKIE_PATH, "httponly": True, "samesite": "strict", "secure": request.url.scheme == "https"}


def give_device_cookie(response: Response, request: Request, user: User):
    """Give the browser the device cookie of this account."""
    issued = int(time.time())
    value = f"{user.id}.{issued}.{_device_mac(user, issued)}"
    response.set_cookie(DEVICE_COOKIE, value, max_age=DEVICE_MAX_AGE, **_device_cookie_options(request))


def clear_device_cookie(response: Response, request: Request):
    response.delete_cookie(DEVICE_COOKIE, **_device_cookie_options(request))


def known_device(request: Request, user: User) -> bool:
    """Whether the request carries a device cookie, still in date, that this server made for this account since its
    password was last set. A cookie in any other form counts as no cookie."""
    parts = request.cookies.get(DEVICE_COOKIE, "").split(".")
    if len(parts) != 3 or parts[0] != user.id or not re.fullmatch(r"[1-9][0-9]{0,11}", parts[1]):
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", parts[2]):
        return False
    issued = int(parts[1])
    return 0 <= time.time() - issued < DEVICE_MAX_AGE and hmac.compare_digest(parts[2], _device_mac(user, issued))


# ─── FastAPI Dependencies ────────────────────────────────────
# These are used as `Depends()` in route handlers to enforce auth.

def _extract_token(request: Request) -> str | None:
    """Pull the JWT from the Authorization header, the only place it is read from.

    A browser never attaches that header by itself, so a page on another site can't act as a logged-in user."""
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header[7:]  # Strip "Bearer " to get just the token
    return None


def token_claims(request: Request) -> dict:
    """The claims of the request's token, checked without the database. Raises 401 when there is no token, or none
    this server signed that is still in date. Routes check it before they take a database place, so a request
    without a valid token takes none, and one with a token counts against its account's places."""
    token = _extract_token(request)
    if token:
        try:
            claims = decode_jwt(token)
        except HTTPException:
            pass
        else:
            request.state.account_id = claims["sub"]  # Whose database places the request counts against (get_db)
            return claims
    raise HTTPException(status_code=401, detail="Authentication required")


def session_user(db: DBSession, request: Request, claims: dict) -> User:
    """The account the token's session belongs to. Raises 401 unless the session is on record for this account and
    not revoked (e.g. by logging out), and the account is not suspended."""
    session = db.query(SessionModel).filter_by(token_jti=claims["jti"]).first()
    if not session or session.revoked or session.user_id != claims["sub"]:
        raise HTTPException(status_code=401, detail="Authentication required")
    user = db.query(User).filter_by(id=claims["sub"]).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="Authentication required")
    request.state.session_jti = session.token_jti  # The session this request is made in
    return user


def require_auth(
    request: Request,
    claims: dict = Depends(token_claims),
    db: DBSession = Depends(get_db),
) -> User:
    """FastAPI dependency — use this to protect a route.
    Returns the authenticated User, or raises 401 if not logged in.
    Usage: `user: User = Depends(require_auth)`"""
    return session_user(db, request, claims)


def require_admin(
    user: User = Depends(require_auth),
) -> User:
    """FastAPI dependency — use this to restrict a route to admins only.
    Returns the admin User, or raises 403 if they're not an admin.
    Usage: `user: User = Depends(require_admin)`"""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


def require_auth_briefly(request: Request, claims: dict = Depends(token_claims)) -> User:
    """require_auth, in a database session of its own that is closed before the route runs, so that a route that waits
    on the model holds no database connection, nor a place among get_db's, while it waits. The User comes back with
    its columns loaded."""
    return in_session(session_user, request, claims)


MAX_MODEL_REQUESTS = 20  # Requests that wait on the model at once; another is answered 503, with Retry-After
MAX_MODEL_REQUESTS_PER_ACCOUNT = 3  # Of them, from one account
_model_requests: dict[str, int] = {}  # account id -> its requests waiting on the model


@asynccontextmanager
async def model_place(user_id: str):
    """One of MAX_MODEL_REQUESTS places to ask the model, and of the account's MAX_MODEL_REQUESTS_PER_ACCOUNT, held for
    the block, so that requests for the model can't take every worker from the others, nor one account every place.
    Raises 503, with Retry-After, when there is none. Used on the event loop, so the counts need no lock."""
    if _model_requests.get(user_id, 0) >= MAX_MODEL_REQUESTS_PER_ACCOUNT:
        raise HTTPException(
            503, f"You have {MAX_MODEL_REQUESTS_PER_ACCOUNT} prompts waiting for the model. Try again once one is "
            "answered.", headers={"Retry-After": "5"},
        )
    if sum(_model_requests.values()) >= MAX_MODEL_REQUESTS:
        raise HTTPException(503, "The model is busy. Try again in a few seconds.", headers={"Retry-After": "5"})
    _model_requests[user_id] = _model_requests.get(user_id, 0) + 1
    try:
        yield
    finally:
        _model_requests[user_id] -= 1
        if not _model_requests[user_id]:
            del _model_requests[user_id]


def admin_model_request(user: User = Depends(require_auth_briefly)) -> User:
    """FastAPI dependency for a route that asks the model, for admins only. The route takes a model_place."""
    return require_admin(user)


def limit_model_requests(user: User = Depends(require_auth_briefly)) -> User:
    """FastAPI dependency for a route that sends a prompt to the model; the route takes a model_place.
    Returns the authenticated User, or raises 429 once a user who is not an admin has sent the limit for the window."""
    if user.role != "admin":
        check_rate_limit(f"model:{user.id}", MODEL_REQUEST_LIMIT, "Too many requests. Try again in 60 seconds.")
    return user
