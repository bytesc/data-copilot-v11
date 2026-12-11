"""authserver: standalone permission service.

Signs RS256 JWTs with a private key it never shares, stores sensitive identity
data (username / email / password hash) only, and exposes:
  - public self-service auth (register/login/refresh/logout/me)
  - a JWKS endpoint so resource servers verify tokens with the public key alone
  - internal identity management for the main backend (aggregated admin API)
"""

import hmac
import json
import os
import sys
import threading
import uuid
from contextlib import asynccontextmanager

# Make the local modules (auth_config/auth_db/auth_security) resolve regardless
# of whether this file is run directly or launched as ``uvicorn server:app``,
# and so they never clash with the main project's ``config`` package.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import datetime, timezone
from typing import List, Optional

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError

import security
from auth_config import config
from db import admin_audit, auth_user, create_tables, engine, refresh_token

VALID_ROLES = {"user", "admin"}
VALID_STATUSES = {"active", "disabled"}
MIN_PASSWORD_LENGTH = 8


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def _public_user(row):
    d = dict(row._mapping) if hasattr(row, "_mapping") else dict(row)
    d.pop("password_hash", None)
    if "must_change_password" in d:
        d["must_change_password"] = int(d.get("must_change_password") or 0)
    if "token_version" in d:
        d["token_version"] = int(d.get("token_version") or 1)
    for key in ("created_at", "updated_at", "pw_changed_at"):
        if key in d:
            d[key] = _iso(d[key])
    return d


def _get_user(conn, *, uid=None, username=None, email=None):
    if uid is not None:
        return conn.execute(select(auth_user).where(auth_user.c.uid == uid)).fetchone()
    if username is not None:
        return conn.execute(
            select(auth_user).where(auth_user.c.username == username)
        ).fetchone()
    if email is not None:
        return conn.execute(select(auth_user).where(auth_user.c.email == email)).fetchone()
    return None


def _audit(conn, actor_uid, action, target_uid=None, detail=None):
    try:
        conn.execute(
            insert(admin_audit).values(
                actor_uid=actor_uid,
                action=action,
                target_uid=target_uid,
                # ``detail`` may carry non-JSON-serializable values (e.g. the
                # ``updated_at`` datetime added to an update payload); ``default=str``
                # keeps the audit row instead of silently dropping it.
                detail=json.dumps(detail or {}, ensure_ascii=False, default=str),
                created_at=_utcnow(),
            )
        )
    except Exception as exc:  # audit must never break the operation
        print(f"[WARNING] audit write failed: {exc}", flush=True)


def _issue_tokens(conn, user_row):
    """Create an access + refresh token for a user row; store the refresh hash."""
    uid = user_row.uid
    access = security.create_access_token(
        uid, user_row.username, user_row.role, user_row.token_version
    )
    raw_refresh, jti, token_hash = security.create_refresh_token()
    conn.execute(
        insert(refresh_token).values(
            jti=jti,
            uid=uid,
            token_hash=token_hash,
            expires_at=security.refresh_expiry().replace(tzinfo=None),
            revoked=0,
            created_at=_utcnow(),
        )
    )
    conn.commit()
    return access, raw_refresh


def _revoke_all_refresh(conn, uid):
    conn.execute(
        update(refresh_token).where(refresh_token.c.uid == uid).values(revoked=1)
    )


def _bump_token_version(conn, uid):
    conn.execute(
        update(auth_user)
        .where(auth_user.c.uid == uid)
        .values(token_version=auth_user.c.token_version + 1, updated_at=_utcnow())
    )


def _is_sole_active_admin(conn, uid):
    """True when ``uid`` is the only active administrator account.

    Guards the destructive internal operations (delete / disable) against
    removing the last account able to administer the deployment: deleting or
    disabling the sole active admin would leave nobody able to manage users.
    (A fresh ``bootstrap_admin`` is only created at startup when NO admin row
    exists at all, so this cannot silently lock the deployment out mid-run.)
    """
    row = _get_user(conn, uid=uid)
    if row is None or row.role != "admin" or (row.status or "active") != "active":
        return False
    active_admins = conn.execute(
        select(func.count()).select_from(auth_user).where(
            auth_user.c.role == "admin",
            auth_user.c.status == "active",
        )
    ).scalar()
    return int(active_admins or 0) <= 1


def _token_response(conn, user_row):
    access, refresh = _issue_tokens(conn, user_row)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": security.access_ttl(),
        "user": _public_user(user_row),
    }


def _service_token():
    path = config.get("service_token_path")
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return handle.read().strip() or None
        except OSError:
            return None
    return None


def _client_ip(request):
    """Client address used to key the per-client registration throttle.

    When ``trust_proxy`` is true (this service sits behind a trusted reverse
    proxy such as front.py or nginx), the real client address is taken from the
    RIGHT-most entry of ``X-Forwarded-For``: both front.py and the Docker nginx
    APPEND the peer they saw to the header, so the right-most hop is the one the
    trusted proxy wrote and any earlier entries are client-supplied and must not
    be trusted. Without ``trust_proxy`` the header is ignored entirely and the TCP
    peer is used, so a directly exposed service cannot be spoofed.

    Falls back to ``"unknown"`` when neither is available.
    """
    if config.get("trust_proxy"):
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
            if hops:
                return hops[-1]
    return request.client.host if request.client else "unknown"


# --------------------------------------------------------------------------
# Login throttle (in-memory; single-process service)
# --------------------------------------------------------------------------

_throttle_lock = threading.Lock()
_throttle = {}  # username -> (fail_count, first_failure_ts)
# Hard cap on tracked usernames so an attacker cycling random usernames cannot
# grow the in-memory map without bound (a slow memory leak). Entries are swept
# once their lockout window elapses; when every entry is still live the oldest
# are evicted to make room.
_THROTTLE_MAX_ENTRIES = 10000


def _throttle_sweep(now, window):
    """Drop entries whose lockout window has elapsed. Caller holds the lock."""
    for name in [n for n, (_, first) in _throttle.items() if now - first > window]:
        _throttle.pop(name, None)


def _throttle_evict_oldest():
    """Evict the oldest entry when the map is at capacity. Caller holds the lock."""
    while len(_throttle) >= _THROTTLE_MAX_ENTRIES:
        oldest = min(_throttle, key=lambda name: _throttle[name][1])
        _throttle.pop(oldest, None)


def _throttle_check(username):
    max_failures = int(config.get("login_max_failures", 8))
    window = int(config.get("login_lockout_seconds", 300))
    if max_failures <= 0:
        return
    now = datetime.now(timezone.utc).timestamp()
    with _throttle_lock:
        entry = _throttle.get(username)
        if not entry:
            return
        count, first = entry
        if now - first > window:
            _throttle.pop(username, None)
            return
        if count >= max_failures:
            raise HTTPException(
                status_code=429,
                detail="Too many failed login attempts; try again later",
            )


def _throttle_fail(username):
    max_failures = int(config.get("login_max_failures", 8))
    if max_failures <= 0:
        # Throttling is disabled: do not accumulate entries that are never read.
        return
    window = int(config.get("login_lockout_seconds", 300))
    now = datetime.now(timezone.utc).timestamp()
    with _throttle_lock:
        _throttle_sweep(now, window)
        _throttle_evict_oldest()
        count, first = _throttle.get(username, (0, now))
        _throttle[username] = (count + 1, first)


def _throttle_reset(username):
    with _throttle_lock:
        _throttle.pop(username, None)


# --------------------------------------------------------------------------
# Registration throttle (in-memory; single-process service)
# --------------------------------------------------------------------------

_register_lock = threading.Lock()
_register_hits = {}  # client_ip -> (count, window_start_ts)
# Same hard cap as the login throttle so cycling client IPs cannot grow the map
# without bound (a slow memory leak). Swept once the window elapses; when every
# entry is still live, the oldest is evicted to make room.
_REGISTER_MAX_ENTRIES = 10000


def _register_sweep(now, window):
    """Drop entries whose window has elapsed. Caller holds the lock."""
    for ip in [k for k, (_, start) in _register_hits.items() if now - start > window]:
        _register_hits.pop(ip, None)


def _register_evict_oldest():
    """Evict the oldest entry when the map is at capacity. Caller holds the lock."""
    while len(_register_hits) >= _REGISTER_MAX_ENTRIES:
        oldest = min(_register_hits, key=lambda ip: _register_hits[ip][1])
        _register_hits.pop(oldest, None)


def _register_throttle(client_ip):
    """Reject registration once ``client_ip`` exceeds the window budget.

    Counts every attempt (success or failure) against a fixed window keyed by the
    TCP peer address (``request.client.host``), mirroring the login throttle's
    robustness. ``register_max_requests`` <= 0 disables the cap (and accumulates
    nothing).
    """
    limit = int(config.get("register_max_requests", 20))
    if limit <= 0:
        return
    window = int(config.get("register_window_seconds", 3600))
    now = datetime.now(timezone.utc).timestamp()
    with _register_lock:
        _register_sweep(now, window)
        _register_evict_oldest()
        count, start = _register_hits.get(client_ip, (0, now))
        if count >= limit:
            raise HTTPException(
                status_code=429,
                detail="Too many registration attempts; try again later",
            )
        _register_hits[client_ip] = (count + 1, start)


# --------------------------------------------------------------------------
# Request models
# --------------------------------------------------------------------------

class RegisterInput(BaseModel):
    username: str
    email: str
    password: str


class LoginInput(BaseModel):
    username: str
    password: str


class RefreshInput(BaseModel):
    refresh_token: str


class CreateUserInput(BaseModel):
    username: str
    email: str
    password: str
    role: str = "user"


class UpdateUserInput(BaseModel):
    # ``role`` is deliberately absent: identity is fixed at creation.
    username: Optional[str] = None
    email: Optional[str] = None
    status: Optional[str] = None


class PasswordInput(BaseModel):
    password: str


class StatusInput(BaseModel):
    status: str


class ChangePasswordInput(BaseModel):
    old_password: str
    new_password: str


# --------------------------------------------------------------------------
# Auth dependencies
# --------------------------------------------------------------------------

def _bearer(authorization):
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return None


def current_claims(authorization: Optional[str] = Header(None)):
    token = _bearer(authorization)
    if not token:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    try:
        return security.decode_access_token(token)
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")


def require_internal(
    authorization: Optional[str] = Header(None),
    x_service_token: Optional[str] = Header(None),
):
    """Allow either the shared service token or an admin JWT."""
    expected = _service_token()
    if expected and x_service_token and hmac.compare_digest(x_service_token, expected):
        return {"actor": "service"}
    claims = None
    token = _bearer(authorization)
    if token:
        try:
            claims = security.decode_access_token(token)
        except jwt.PyJWTError:
            claims = None
    if claims and claims.get("role") == "admin":
        return {"actor": claims.get("sub")}
    raise HTTPException(status_code=401, detail="Service or admin credential required")


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    create_tables()
    _bootstrap_admin()
    yield


app = FastAPI(title="Data-Copilot Auth Server", lifespan=lifespan)


def _bootstrap_admin():
    bootstrap = config.get("bootstrap_admin")
    if not isinstance(bootstrap, dict):
        return
    username = (bootstrap.get("username") or "").strip()
    password = bootstrap.get("password") or ""
    email = (bootstrap.get("email") or "").strip()
    if not username or not password:
        return
    with engine.connect() as conn:
        existing_admin = conn.execute(
            select(auth_user).where(auth_user.c.role == "admin")
        ).fetchone()
        if existing_admin:
            return
        if _get_user(conn, username=username) is not None:
            return
        conn.execute(
            insert(auth_user).values(
                uid=str(uuid.uuid4()),
                username=username,
                email=email or f"{username}@example.com",
                password_hash=security.hash_password(password),
                role="admin",
                status="active",
                token_version=1,
                must_change_password=1,
                created_at=_utcnow(),
                updated_at=_utcnow(),
            )
        )
        conn.commit()
    print(f"[authserver] bootstrap admin '{username}' created", flush=True)


def _validate_password(password):
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at least {MIN_PASSWORD_LENGTH} characters",
        )


# ---- Public auth ----

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/auth/.well-known/jwks.json")
def jwks():
    return JSONResponse(content=security.public_jwks())


@app.post("/auth/register")
def register(payload: RegisterInput, request: Request):
    # Count every attempt against a per-client-IP window before doing any work,
    # so a client cannot mass-create accounts. The client address is resolved by
    # ``_client_ip``: behind a trusted proxy it uses the proxy-provided real
    # address (otherwise every client would share the proxy's quota), and when
    # exposed directly it uses the unspoofable TCP peer.
    client_ip = _client_ip(request)
    _register_throttle(client_ip)
    username = (payload.username or "").strip()
    email = (payload.email or "").strip()
    if not username or not email:
        raise HTTPException(status_code=400, detail="username and email are required")
    _validate_password(payload.password)
    try:
        with engine.connect() as conn:
            if _get_user(conn, username=username) is not None:
                raise HTTPException(status_code=409, detail="Username already taken")
            if _get_user(conn, email=email) is not None:
                raise HTTPException(status_code=409, detail="Email already registered")
            uid = str(uuid.uuid4())
            conn.execute(
                insert(auth_user).values(
                    uid=uid,
                    username=username,
                    email=email,
                    password_hash=security.hash_password(payload.password),
                    role="user",
                    status="active",
                    token_version=1,
                    must_change_password=0,
                    created_at=_utcnow(),
                    updated_at=_utcnow(),
                )
            )
            conn.commit()
            row = _get_user(conn, uid=uid)
            return _token_response(conn, row)
    except IntegrityError:
        # Lost the check-then-insert race against a concurrent registration for
        # the same username/email; report the same 409 the pre-checks give.
        raise HTTPException(status_code=409, detail="Username or email already taken")


@app.post("/auth/login")
def login(payload: LoginInput):
    identifier = (payload.username or "").strip()
    _throttle_check(identifier)
    with engine.connect() as conn:
        row = _get_user(conn, username=identifier) or _get_user(conn, email=identifier)
        if row is None or not security.verify_password(row.password_hash, payload.password):
            _throttle_fail(identifier)
            raise HTTPException(status_code=401, detail="Invalid username or password")
        if (row.status or "active") != "active":
            raise HTTPException(status_code=403, detail="Account is disabled")
        _throttle_reset(identifier)
        return _token_response(conn, row)


@app.post("/auth/refresh")
def refresh(payload: RefreshInput):
    token_hash = security.hash_refresh_token(payload.refresh_token or "")
    with engine.connect() as conn:
        row = conn.execute(
            select(refresh_token).where(refresh_token.c.token_hash == token_hash)
        ).fetchone()
        if row is None or int(row.revoked or 0) == 1:
            raise HTTPException(status_code=401, detail="Invalid refresh token")
        if row.expires_at is not None and row.expires_at < _utcnow():
            raise HTTPException(status_code=401, detail="Refresh token expired")
        user = _get_user(conn, uid=row.uid)
        if user is None or (user.status or "active") != "active":
            raise HTTPException(status_code=401, detail="Account is unavailable")
        # Rotate: atomically claim the refresh token (single use). The
        # conditional UPDATE only matches while ``revoked = 0`` and takes the
        # row's exclusive lock, so two concurrent requests presenting the same
        # token cannot both rotate it: the first commits revoked=1, the second
        # blocks on the lock and then matches 0 rows (the value is already 1),
        # so ``rowcount`` is 0 and it is rejected below. A plain SELECT-then-
        # UPDATE (as before) let both pass the read check and each issue a new
        # token pair, defeating rotation/revocation.
        claimed = conn.execute(
            update(refresh_token)
            .where(refresh_token.c.jti == row.jti, refresh_token.c.revoked == 0)
            .values(revoked=1)
        )
        if claimed.rowcount != 1:
            raise HTTPException(status_code=401, detail="Invalid refresh token")
        access = security.create_access_token(
            user.uid, user.username, user.role, user.token_version
        )
        raw_refresh, jti, new_hash = security.create_refresh_token()
        conn.execute(
            insert(refresh_token).values(
                jti=jti,
                uid=user.uid,
                token_hash=new_hash,
                expires_at=security.refresh_expiry().replace(tzinfo=None),
                revoked=0,
                created_at=_utcnow(),
            )
        )
        conn.commit()
    return {
        "access_token": access,
        "refresh_token": raw_refresh,
        "token_type": "Bearer",
        "expires_in": security.access_ttl(),
        "user": _public_user(user),
    }


@app.post("/auth/logout")
def logout(payload: RefreshInput):
    token_hash = security.hash_refresh_token(payload.refresh_token or "")
    with engine.connect() as conn:
        conn.execute(
            update(refresh_token)
            .where(refresh_token.c.token_hash == token_hash)
            .values(revoked=1)
        )
        conn.commit()
    return {"logged_out": True}


@app.get("/auth/me")
def me(claims: dict = Depends(current_claims)):
    with engine.connect() as conn:
        row = _get_user(conn, uid=claims.get("sub"))
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")
    return {"user": _public_user(row)}


@app.post("/auth/change-password")
def change_password(payload: ChangePasswordInput, claims: dict = Depends(current_claims)):
    _validate_password(payload.new_password)
    uid = claims.get("sub")
    with engine.connect() as conn:
        row = _get_user(conn, uid=uid)
        if row is None:
            raise HTTPException(status_code=404, detail="User not found")
        if not security.verify_password(row.password_hash, payload.old_password):
            raise HTTPException(status_code=401, detail="Current password is incorrect")
        conn.execute(
            update(auth_user)
            .where(auth_user.c.uid == uid)
            .values(
                password_hash=security.hash_password(payload.new_password),
                must_change_password=0,
                pw_changed_at=_utcnow(),
                token_version=auth_user.c.token_version + 1,
                updated_at=_utcnow(),
            )
        )
        _revoke_all_refresh(conn, uid)
        conn.commit()
    return {"changed": True}


# ---- Internal (main backend aggregation; service token or admin JWT) ----

@app.get("/auth/internal/users")
def internal_list_users(
    query: str = Query("", alias="query"),
    role: str = Query(""),
    limit: int = Query(200),
    _cred=Depends(require_internal),
):
    # Filter and paginate in SQL instead of loading every user and slicing in
    # Python. Limit semantics match the previous behaviour: a non-positive limit
    # (or None) returns no rows.
    effective_limit = max(0, limit or 0)
    if effective_limit == 0:
        return {"users": []}

    stmt = select(auth_user)
    needle = (query or "").strip().lower()
    if needle:
        # Escape LIKE wildcards so the search stays a literal substring match
        # (the previous implementation used Python ``in``).
        escaped = (
            needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            or_(
                func.lower(auth_user.c.username).like(pattern, escape="\\"),
                func.lower(auth_user.c.email).like(pattern, escape="\\"),
                func.lower(auth_user.c.uid).like(pattern, escape="\\"),
            )
        )
    if role:
        stmt = stmt.where(auth_user.c.role == role)
    stmt = stmt.order_by(auth_user.c.username).limit(effective_limit)

    with engine.connect() as conn:
        rows = conn.execute(stmt).fetchall()
    return {"users": [_public_user(r) for r in rows]}


@app.get("/auth/internal/users/{uid}")
def internal_get_user(uid: str, _cred=Depends(require_internal)):
    with engine.connect() as conn:
        row = _get_user(conn, uid=uid)
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")
    return {"user": _public_user(row)}


@app.get("/auth/internal/token-state/{uid}")
def internal_token_state(uid: str, _cred=Depends(require_internal)):
    with engine.connect() as conn:
        row = _get_user(conn, uid=uid)
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")
    return {
        "uid": uid,
        "token_version": int(row.token_version or 1),
        "status": row.status or "active",
    }


@app.post("/auth/internal/users")
def internal_create_user(payload: CreateUserInput, _cred=Depends(require_internal)):
    username = (payload.username or "").strip()
    email = (payload.email or "").strip()
    if not username or not email:
        raise HTTPException(status_code=400, detail="username and email are required")
    _validate_password(payload.password)
    if payload.role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="role must be 'user' or 'admin'")
    try:
        with engine.connect() as conn:
            if _get_user(conn, username=username) is not None:
                raise HTTPException(status_code=409, detail="Username already taken")
            if _get_user(conn, email=email) is not None:
                raise HTTPException(status_code=409, detail="Email already registered")
            uid = str(uuid.uuid4())
            conn.execute(
                insert(auth_user).values(
                    uid=uid,
                    username=username,
                    email=email,
                    password_hash=security.hash_password(payload.password),
                    role=payload.role,
                    status="active",
                    token_version=1,
                    must_change_password=1,
                    created_at=_utcnow(),
                    updated_at=_utcnow(),
                )
            )
            _audit(conn, _cred.get("actor"), "create_user", uid, {"role": payload.role})
            conn.commit()
            row = _get_user(conn, uid=uid)
    except IntegrityError:
        # Concurrent create for the same username/email; map the unique-constraint
        # violation to 409 instead of letting it surface as a 500.
        raise HTTPException(status_code=409, detail="Username or email already taken")
    return {"user": _public_user(row)}


@app.patch("/auth/internal/users/{uid}")
def internal_update_user(uid: str, payload: UpdateUserInput, _cred=Depends(require_internal)):
    updates = {}
    try:
        with engine.connect() as conn:
            row = _get_user(conn, uid=uid)
            if row is None:
                raise HTTPException(status_code=404, detail="User not found")
            if payload.username is not None:
                username = payload.username.strip()
                if not username:
                    raise HTTPException(status_code=400, detail="username cannot be empty")
                clash = _get_user(conn, username=username)
                if clash is not None and clash.uid != uid:
                    raise HTTPException(status_code=409, detail="Username already taken")
                updates["username"] = username
            if payload.email is not None:
                email = payload.email.strip()
                if not email:
                    raise HTTPException(status_code=400, detail="email cannot be empty")
                clash = _get_user(conn, email=email)
                if clash is not None and clash.uid != uid:
                    raise HTTPException(status_code=409, detail="Email already registered")
                updates["email"] = email
            if payload.status is not None:
                if payload.status not in VALID_STATUSES:
                    raise HTTPException(status_code=400, detail="status must be 'active' or 'disabled'")
                updates["status"] = payload.status
            if not updates:
                raise HTTPException(status_code=400, detail="No fields to update")
            if updates.get("status") == "disabled" and _is_sole_active_admin(conn, uid):
                raise HTTPException(
                    status_code=403,
                    detail="Cannot disable the last active administrator",
                )
            updates["updated_at"] = _utcnow()
            conn.execute(update(auth_user).where(auth_user.c.uid == uid).values(**updates))
            # Status changes invalidate existing access tokens.
            if "status" in updates:
                _bump_token_version(conn, uid)
            if updates.get("status") == "disabled":
                _revoke_all_refresh(conn, uid)
            _audit(conn, _cred.get("actor"), "update_user", uid, updates)
            conn.commit()
            row = _get_user(conn, uid=uid)
    except IntegrityError:
        # Concurrent update took the same username/email; map the unique-constraint
        # violation to 409 instead of letting it surface as a 500.
        raise HTTPException(status_code=409, detail="Username or email already taken")
    return {"user": _public_user(row)}


@app.delete("/auth/internal/users/{uid}")
def internal_delete_user(uid: str, _cred=Depends(require_internal)):
    with engine.connect() as conn:
        row = _get_user(conn, uid=uid)
        if row is None:
            raise HTTPException(status_code=404, detail="User not found")
        if _is_sole_active_admin(conn, uid):
            raise HTTPException(
                status_code=403,
                detail="Cannot delete the last active administrator",
            )
        conn.execute(delete(refresh_token).where(refresh_token.c.uid == uid))
        conn.execute(delete(auth_user).where(auth_user.c.uid == uid))
        _audit(conn, _cred.get("actor"), "delete_user", uid)
        conn.commit()
    return {"deleted": True, "uid": uid}


@app.post("/auth/internal/users/{uid}/password")
def internal_reset_password(uid: str, payload: PasswordInput, _cred=Depends(require_internal)):
    _validate_password(payload.password)
    with engine.connect() as conn:
        row = _get_user(conn, uid=uid)
        if row is None:
            raise HTTPException(status_code=404, detail="User not found")
        conn.execute(
            update(auth_user)
            .where(auth_user.c.uid == uid)
            .values(
                password_hash=security.hash_password(payload.password),
                must_change_password=1,
                pw_changed_at=_utcnow(),
                token_version=auth_user.c.token_version + 1,
                updated_at=_utcnow(),
            )
        )
        _revoke_all_refresh(conn, uid)
        _audit(conn, _cred.get("actor"), "reset_password", uid)
        conn.commit()
    return {"reset": True, "uid": uid}


@app.post("/auth/internal/users/{uid}/status")
def internal_set_status(uid: str, payload: StatusInput, _cred=Depends(require_internal)):
    if payload.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail="status must be 'active' or 'disabled'")
    with engine.connect() as conn:
        row = _get_user(conn, uid=uid)
        if row is None:
            raise HTTPException(status_code=404, detail="User not found")
        if payload.status == "disabled" and _is_sole_active_admin(conn, uid):
            raise HTTPException(
                status_code=403,
                detail="Cannot disable the last active administrator",
            )
        conn.execute(
            update(auth_user)
            .where(auth_user.c.uid == uid)
            .values(
                status=payload.status,
                token_version=auth_user.c.token_version + 1,
                updated_at=_utcnow(),
            )
        )
        if payload.status == "disabled":
            _revoke_all_refresh(conn, uid)
        _audit(conn, _cred.get("actor"), "set_status", uid, {"status": payload.status})
        conn.commit()
        row = _get_user(conn, uid=uid)
    return {"user": _public_user(row)}


if __name__ == "__main__":
    import uvicorn

    server = config["server"]
    uvicorn.run(
        app,
        host=server.get("host", "0.0.0.0"),
        port=int(server.get("port", 9001)),
        loop="asyncio",
    )
