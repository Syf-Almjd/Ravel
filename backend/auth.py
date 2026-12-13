"""
Ravel — Authentication Routes
Handles user registration, login, logout, and profile updates.
All routes are prefixed with /api/auth.
"""

import ipaddress
import logging
import re  # For email validation regex
import uuid  # For generating unique user IDs
from datetime import UTC, datetime

import bcrypt  # For secure password hashing (industry standard)
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session as DBSession

from admin import read_setting
from database import Session as SessionModel
from database import User, get_db
from middleware import (
    check_rate_limit,
    clear_device_cookie,
    create_jwt,
    give_device_cookie,
    known_device,
    login_succeeded,
    require_auth,
    start_login_attempt,
)

# This groups all auth routes under /api/auth/*
router = APIRouter(prefix="/api/auth", tags=["auth"])


# ─── Request/Response Models ─────────────────────────────────
# These define what data the API expects and returns.
# Pydantic automatically validates the data types.

MAX_EMAIL_CHARS = 254  # The longest an email address can be; a longer one is answered 422


class RegisterRequest(BaseModel):
    email: str = Field(max_length=MAX_EMAIL_CHARS)
    password: str
    display_name: str


class LoginRequest(BaseModel):
    email: str = Field(max_length=MAX_EMAIL_CHARS)
    password: str


class UpdateProfileRequest(BaseModel):
    display_name: str | None = None
    avatar_initials: str | None = None
    current_password: str | None = None      # Required if changing password
    new_password: str | None = None


class UserResponse(BaseModel):
    """What we send back when someone asks about a user."""
    id: str
    email: str
    display_name: str
    role: str                          # "admin" or "user"
    avatar_initials: str | None       # e.g. "SA" for "Saif Almajd"
    is_active: bool                    # False = banned/suspended
    created_at: str
    last_login: str | None


class AuthResponse(BaseModel):
    """What we send back after login/register — the user info + their auth token."""
    user: UserResponse
    token: str                         # JWT token for future API calls


# ─── Helpers ─────────────────────────────────────────────────
# Internal utility functions used by the route handlers below.

def _hash_password(password: str) -> str:
    """Hash a password using bcrypt with 12 rounds of salting.
    This is one-way — you can't reverse it to get the original password."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(12)).decode("utf-8")


MAX_PASSWORD_BYTES = 72  # bcrypt reads no more than this


def _verify_password(password: str, hashed: str) -> bool:
    """Check if a plain password matches the stored hash. Returns True if correct.

    A password over 72 bytes is refused at registration, so it is never correct and is not passed to bcrypt."""
    candidate = password.encode("utf-8")
    if len(candidate) > MAX_PASSWORD_BYTES:
        return False
    return bcrypt.checkpw(candidate, hashed.encode("utf-8"))


def _validate_email(email: str) -> bool:
    """Basic email format check using regex. Returns True if it looks like an email."""
    pattern = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
    return bool(re.match(pattern, email))


def _validate_password(password: str) -> tuple[bool, str]:
    """Check if a password meets the requirements. Returns (is_valid, error_message).

    bcrypt reads the first 72 bytes of a password, so a longer one is refused instead of being cut short."""
    if len(password) < 8:
        return False, "Password must be at least 8 characters"
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return False, "Password must be at most 72 bytes"
    return True, ""


# What a login for an unknown email is checked against, so that it takes as long as one for a known email.
_NO_ACCOUNT_HASH = bcrypt.hashpw(b"no account", bcrypt.gensalt(12)).decode("utf-8")


def client_address(request: Request) -> str:
    """The address the request came from, as the server (or the proxy it trusts) reports it, which the limits per
    address count. An IPv6 address counts as its /64 network, the block one network is usually given, so that the
    limits apply to the whole block; an IPv4 address written as IPv6 (::ffff:a.b.c.d) counts as that IPv4 address."""
    host = request.client.host if request.client else "unknown"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host
    if ip.version == 4:
        return str(ip)
    if ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return str(ipaddress.ip_network((ip, 64), strict=False))


def login_attempt(body: LoginRequest, request: Request) -> LoginRequest:
    """FastAPI dependency: the login's body, once it is valid, counted against the address's attempts a minute (429
    past them). The route takes it before a database place, so an attempt past the limit takes none."""
    check_rate_limit(client_address(request))
    return body


def register_attempt(body: RegisterRequest, request: Request) -> RegisterRequest:
    """FastAPI dependency: the registration's body, once it is valid, counted like a login attempt."""
    check_rate_limit(client_address(request))
    return body


def ensure_admin(db: DBSession, email: str | None, password: str | None) -> bool:
    """Make the admin account the deployment names (RAVEL_ADMIN_EMAIL and RAVEL_ADMIN_PASSWORD), if it isn't there.

    This is the only way an account starts as an admin; registering never makes one. An account that already
    has this email is left as it is; when it is not an admin, a warning is logged. Returns True when the account
    was made, and False when neither setting is set or the account is there.
    Raises ValueError when only one of the two is set, when they would not pass registration, or when the email
    belongs to an account that is not an admin and there is no admin, so that the server does not start without one."""
    if not email and not password:
        return False
    if not email or not password:
        missing = "RAVEL_ADMIN_PASSWORD" if email else "RAVEL_ADMIN_EMAIL"
        raise ValueError(f"{missing} is not set: set both RAVEL_ADMIN_EMAIL and RAVEL_ADMIN_PASSWORD, or neither")
    email = email.lower().strip()
    valid, message = _validate_password(password)
    if not _validate_email(email) or not valid:
        raise ValueError(f"RAVEL_ADMIN_EMAIL and RAVEL_ADMIN_PASSWORD: {message or 'invalid email address'}")
    existing = db.query(User).filter_by(email=email).first()
    if existing:
        if existing.role != "admin":
            if not db.query(User).filter_by(role="admin").first():
                raise ValueError(
                    "RAVEL_ADMIN_EMAIL names an account that is not an admin, and there is no admin account: "
                    "set RAVEL_ADMIN_EMAIL to an email no account has, then start the server again"
                )
            logging.getLogger("ravel").warning(
                "RAVEL_ADMIN_EMAIL names an existing account that is not an admin. It is left as it is: "
                "no account is made an admin from RAVEL_ADMIN_EMAIL."
            )
        return False
    db.add(User(
        id=str(uuid.uuid4()),
        email=email,
        password_hash=_hash_password(password),
        display_name="Admin",
        role="admin",
        avatar_initials="A",
        created_at=datetime.now(UTC),
    ))
    db.commit()
    return True


def _user_to_response(user: User) -> UserResponse:
    """Convert a database User object into a safe API response (removes password hash, etc.)."""
    return UserResponse(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        avatar_initials=user.avatar_initials,
        is_active=user.is_active,
        created_at=user.created_at.isoformat() if user.created_at else "",
        last_login=user.last_login.isoformat() if user.last_login else None,
    )


# ─── Routes ──────────────────────────────────────────────────

@router.post("/register", response_model=AuthResponse)
def register(
    request: Request,
    response: Response,
    body: RegisterRequest = Depends(register_attempt),  # Limits how many registrations an address makes
    db: DBSession = Depends(get_db),
):
    """Create a new account, always with the role "user". The admin account comes from the deployment."""
    # An admin can close registration; then every request is answered the same way
    if not read_setting(db, "registration_enabled"):
        raise HTTPException(403, "Registration is closed on this server")

    # Make sure the email looks valid
    if not _validate_email(body.email):
        raise HTTPException(400, "Invalid email address")

    # Make sure the password is strong enough
    valid, msg = _validate_password(body.password)
    if not valid:
        raise HTTPException(400, msg)

    # Display name can't be empty
    if not body.display_name or len(body.display_name.strip()) < 1:
        raise HTTPException(400, "Display name is required")

    # Check if someone already registered with this email
    existing = db.query(User).filter_by(email=body.email.lower().strip()).first()
    if existing:
        raise HTTPException(409, "An account with this email already exists")

    # Build the user object
    display_name = body.display_name.strip()
    # Generate avatar initials from first letters of first/last name (e.g. "Saif Al" → "SA")
    initials = "".join([n[0].upper() for n in display_name.split()[:2]]) if display_name else "U"

    user = User(
        id=str(uuid.uuid4()),              # Random unique ID
        email=body.email.lower().strip(),
        password_hash=_hash_password(body.password),  # Never store plain passwords!
        display_name=display_name,
        role="user",
        avatar_initials=initials[:2],
        created_at=datetime.now(UTC),
        last_login=datetime.now(UTC),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:  # The same email registered at the same moment, by another request
        db.rollback()
        raise HTTPException(409, "An account with this email already exists") from None
    db.refresh(user)  # Reload to get the auto-generated fields

    # Create a JWT token so the user stays logged in
    token, jti, exp = create_jwt(user.id, user.role)

    # Save the session to database so we can revoke it later if needed
    session = SessionModel(token_jti=jti, user_id=user.id, expires_at=exp)
    db.add(session)
    db.commit()
    give_device_cookie(response, request, user)

    return AuthResponse(
        user=_user_to_response(user),
        token=token,
    )


@router.post("/login", response_model=AuthResponse)
def login(
    request: Request,
    response: Response,
    body: LoginRequest = Depends(login_attempt),
    db: DBSession = Depends(get_db),
):
    """Authenticate with email and password. Returns a JWT token on success, and gives the browser the account's
    device cookie."""
    # Limit the attempts made from one address, and make an account wait between attempts after failed logins;
    # a browser that has logged in to this account before is not held by failures from other addresses
    email = body.email.lower().strip()
    address = client_address(request)
    user = db.query(User).filter_by(email=email).first()
    started = start_login_attempt(email, address, known_device=user is not None and known_device(request, user))

    # Check the password against the stored hash; the attempt counts as a failed login until it is found correct.
    # An unknown email is checked against a stand-in hash, so that both answers take the same time.
    password_ok = _verify_password(body.password, user.password_hash if user else _NO_ACCOUNT_HASH)
    if not user or not password_ok:
        raise HTTPException(401, "Invalid email or password")  # Vague message to avoid leaking info
    login_succeeded(email, address, started)

    # Check if the account was suspended by an admin
    if not user.is_active:
        raise HTTPException(403, "Account has been suspended")

    # Update the last login timestamp
    user.last_login = datetime.now(UTC)
    db.commit()

    # Generate a fresh JWT token for this session
    token, jti, exp = create_jwt(user.id, user.role)

    # Save the session so we can track/revoke it
    session = SessionModel(token_jti=jti, user_id=user.id, expires_at=exp)
    db.add(session)
    db.commit()
    give_device_cookie(response, request, user)

    return AuthResponse(
        user=_user_to_response(user),
        token=token,
    )


@router.post("/logout")
def logout(request: Request, response: Response, user: User = Depends(require_auth), db: DBSession = Depends(get_db)):
    """Log out by revoking this session, so its token can't be used again, and clear the browser's device cookie.
    Answers 500 when the session could not be revoked."""
    try:
        revoked = db.query(SessionModel).filter_by(token_jti=request.state.session_jti).update({SessionModel.revoked: True})
        db.commit()
    except SQLAlchemyError:
        revoked = 0  # Nothing was committed; the request's database session is closed, and so rolled back, after it
    if revoked != 1:
        raise HTTPException(500, "Logging out failed: the session could not be ended. Try again.")
    clear_device_cookie(response, request)
    return {"message": "Logged out successfully"}


@router.get("/me", response_model=UserResponse)
def get_profile(user: User = Depends(require_auth)):
    """Return the profile of the currently logged-in user."""
    return _user_to_response(user)


@router.put("/me", response_model=UserResponse)
def update_profile(
    body: UpdateProfileRequest,
    request: Request,
    response: Response,
    user: User = Depends(require_auth),
    db: DBSession = Depends(get_db),
):
    """Update the current user's display name, avatar initials, or password.

    A new password ends every other session of the account and every device cookie given before it; the session
    that made the change stays, and its browser is given a new device cookie."""
    # Update display name if provided
    if body.display_name:
        user.display_name = body.display_name.strip()
        initials = "".join([n[0].upper() for n in user.display_name.split()[:2]])
        user.avatar_initials = initials[:2]

    # Update avatar initials if provided
    if body.avatar_initials:
        user.avatar_initials = body.avatar_initials[:2].upper()

    # Change password — requires the current password as verification
    if body.new_password:
        if not body.current_password:
            raise HTTPException(400, "Current password is required to set a new password")
        # The same limits as a login: per address, and a wait on the account after failed checks
        address = client_address(request)
        check_rate_limit(address)
        started = start_login_attempt(user.email, address, known_device=known_device(request, user))
        if not _verify_password(body.current_password, user.password_hash):
            raise HTTPException(400, "Current password is incorrect")
        login_succeeded(user.email, address, started)
        valid, msg = _validate_password(body.new_password)
        if not valid:
            raise HTTPException(400, msg)
        user.password_hash = _hash_password(body.new_password)
        db.query(SessionModel).filter(
            SessionModel.user_id == user.id, SessionModel.token_jti != request.state.session_jti
        ).update({SessionModel.revoked: True})

    db.commit()
    db.refresh(user)
    if body.new_password:
        give_device_cookie(response, request, user)

    return _user_to_response(user)
