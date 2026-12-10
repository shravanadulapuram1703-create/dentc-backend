"""Authentication service: credential verification + token lifecycle.

Multi-step logic that doesn't belong in a route handler, so it lives here. Tokens
are JWTs; the refresh-token whitelist and access-token blacklist live in Redis
(degrading gracefully when Redis is off — see ``integrations.redis_store``).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.password_policy import validate_password
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    LockedError,
    UnauthorizedError,
)
from app.core.security import (
    REFRESH_TOKEN_TYPE,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.db.models import Tenant, User
from app.integrations import redis_store
from app.schemas.auth import SignupRequest, TokenResponse


def _access_ttl_seconds() -> int:
    return settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60


def _refresh_ttl_seconds() -> int:
    return settings.REFRESH_TOKEN_EXPIRE_DAYS * 86_400


def _lockout_key(username: str) -> str:
    return f"login:fail:{(username or '').strip().lower()}"


def _assert_not_locked(username: str) -> None:
    """Raise 423 if this identifier has too many recent failed attempts.

    Redis-backed; when Redis is unavailable the counter reads 0 → no lockout
    (degrade open so an outage never blocks all logins).
    """
    if redis_store.get_counter(_lockout_key(username)) >= settings.LOGIN_MAX_FAILED_ATTEMPTS:
        raise LockedError(
            "Account temporarily locked due to too many failed attempts. "
            "Try again later or reset your password.",
            code="account_locked",
        )


def _register_failed_attempt(username: str) -> None:
    redis_store.incr_counter(_lockout_key(username), settings.LOGIN_LOCKOUT_MINUTES * 60)


def authenticate(db: Session, username: str, password: str) -> User:
    _assert_not_locked(username)
    user = db.execute(
        select(User).where(or_(User.username == username, User.email == username))
    ).scalar_one_or_none()
    if user is None or not verify_password(password, user.password_hash):
        _register_failed_attempt(username)
        raise UnauthorizedError("Invalid credentials", code="invalid_credentials")
    if not user.is_active:
        # Distinct from bad credentials: the account exists but is disabled (403).
        raise ForbiddenError("This account is disabled", code="account_disabled")
    return user


def verify_user_credentials(db: Session, username: str, password: str) -> User:
    """Verify a username/password pair WITHOUT issuing tokens or touching the
    lockout counter — used for over-the-shoulder actions (PN-2 progress-note
    signing). Raises 401 on bad credentials or a disabled account."""
    user = db.execute(
        select(User).where(or_(User.username == username, User.email == username))
    ).scalar_one_or_none()
    if user is None or not verify_password(password, user.password_hash):
        raise UnauthorizedError("Invalid credentials", code="invalid_credentials")
    if not user.is_active:
        raise UnauthorizedError("This account is disabled", code="account_disabled")
    return user


def _absolute_max_seconds() -> int:
    return settings.SESSION_ABSOLUTE_MAX_HOURS * 3600


def _idle_backstop_seconds() -> int:
    """Oldest a refresh token may be when presented. An active client renews
    about once per access-token lifetime, so anything older means nobody used
    the session for at least the idle timeout."""
    return _access_ttl_seconds() + settings.SESSION_IDLE_TIMEOUT_MINUTES * 60


def issue_tokens(user: User, auth_time: int | None = None) -> TokenResponse:
    """Mint an access/refresh pair. ``auth_time`` is the epoch second the user
    actually authenticated; it rides on every rotated refresh token so the
    absolute session limit counts from the login, never from the last renewal."""
    now = int(datetime.now(timezone.utc).timestamp())
    auth_time = auth_time or now
    session_end = auth_time + _absolute_max_seconds()
    claims = {"tenant_id": user.tenant_id, "role": user.role, "auth_time": auth_time}
    access, _ = create_access_token(user.id, claims)
    # The refresh token never outlives the session it belongs to.
    # (-5 s: the token reads the clock again when it is minted, and its ``exp``
    # must still land at or before the session end.)
    refresh_ttl = max(1, min(_refresh_ttl_seconds(), session_end - now - 5))
    refresh, refresh_jti = create_refresh_token(
        user.id,
        {"tenant_id": user.tenant_id, "auth_time": auth_time},
        expires_delta=timedelta(seconds=refresh_ttl),
    )
    redis_store.store_refresh_token(user.id, refresh_jti, refresh_ttl)
    return TokenResponse(
        access_token=access,
        refresh_token=refresh,
        expires_in=_access_ttl_seconds(),
        idle_timeout_seconds=settings.SESSION_IDLE_TIMEOUT_MINUTES * 60,
        idle_warning_seconds=settings.SESSION_IDLE_WARNING_SECONDS,
        session_expires_at=datetime.fromtimestamp(session_end, tz=timezone.utc),
    )


def login(db: Session, username: str, password: str) -> TokenResponse:
    user = authenticate(db, username, password)
    redis_store.cache_delete(_lockout_key(username))  # reset lockout on success
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    return issue_tokens(user)


def signup(db: Session, data: SignupRequest) -> TokenResponse:
    """Self-service registration: provision a NEW tenant + its admin user.

    Joining an existing practice is intentionally NOT supported here (that path
    is invite-only via ``POST /users``), which avoids the tenant-assignment
    security gate of injecting unauthenticated callers into an existing tenant.
    """
    validate_password(data.password)  # PWD-RBAC-3
    if db.execute(select(Tenant.id).where(Tenant.code == data.practice_code)).scalar_one_or_none():
        raise ConflictError("A practice with this code already exists", code="tenant_exists")
    if db.execute(
        select(User.id).where(or_(User.email == data.email, User.username == data.username))
    ).scalar_one_or_none():
        raise ConflictError("Email or username already in use", code="user_exists")

    tenant = Tenant(name=data.practice_name, code=data.practice_code, is_active=True)
    db.add(tenant)
    db.flush()  # assign tenant.id without a second round-trip

    user = User(
        tenant_id=tenant.id,
        email=data.email,
        username=data.username,
        password_hash=hash_password(data.password),
        first_name=data.first_name,
        last_name=data.last_name,
        role="admin",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return issue_tokens(user)


def refresh(db: Session, refresh_token: str) -> TokenResponse:
    payload = decode_token(refresh_token, expected_type=REFRESH_TOKEN_TYPE)
    user_id = payload.get("sub")
    jti = payload.get("jti", "")
    if not redis_store.is_refresh_token_valid(user_id, jti):
        raise UnauthorizedError("Refresh token revoked or expired", code="invalid_refresh")
    now = int(datetime.now(timezone.utc).timestamp())
    issued_at = int(payload.get("iat") or now)
    # Tokens minted before session policy existed carry no auth_time; their
    # issue time is the best available stand-in for the login.
    auth_time = int(payload.get("auth_time") or issued_at)
    if now - auth_time > _absolute_max_seconds():
        redis_store.revoke_refresh_token(user_id, jti)
        raise UnauthorizedError(
            "Session reached its maximum length; please sign in again",
            code="session_expired",
        )
    if now - issued_at > _idle_backstop_seconds():
        redis_store.revoke_refresh_token(user_id, jti)
        raise UnauthorizedError(
            "Signed out after a period of inactivity; please sign in again",
            code="session_idle_timeout",
        )
    user = db.get(User, int(user_id)) if user_id else None
    if user is None or not user.is_active:
        raise UnauthorizedError("User not found or inactive", code="invalid_user")
    # Rotate: retire the presented refresh token (after a short grace, so a
    # second tab racing on the same token is not logged out), mint a new pair.
    redis_store.revoke_refresh_token(user_id, jti, settings.REFRESH_REUSE_GRACE_SECONDS)
    return issue_tokens(user, auth_time=auth_time)


def logout(access_payload: dict, refresh_token: str | None = None) -> None:
    jti = access_payload.get("jti")
    exp = access_payload.get("exp")
    if jti and exp:
        remaining = int(exp - datetime.now(timezone.utc).timestamp())
        redis_store.blacklist_access_token(jti, max(remaining, 0))
    if refresh_token:
        try:
            r = decode_token(refresh_token, expected_type=REFRESH_TOKEN_TYPE)
            redis_store.revoke_refresh_token(r.get("sub"), r.get("jti", ""))
        except UnauthorizedError:
            pass
