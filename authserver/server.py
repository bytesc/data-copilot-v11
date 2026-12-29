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
import re
import sys
import threading
import uuid
from contextlib import asynccontextmanager

# Make the local modules (auth_config/auth_db/auth_security) resolve regardless
# of whether this file is run directly or launched as ``uvicorn server:app``,
# and so they never clash with the main project's ``config`` package.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from urllib.parse import quote

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError

import mailer
import security
from auth_config import config
from db import (
    admin_audit,
    auth_user,
    create_tables,
    email_blacklist,
    email_verification,
    engine,
    refresh_token,
)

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
# Email verification helpers
# --------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _email_cfg():
    return config.get("email_verification") or {}


def _valid_email(email):
    return bool(email) and bool(_EMAIL_RE.match(email))


def _is_blacklisted(conn, email):
    row = conn.execute(
        select(email_blacklist.c.email).where(email_blacklist.c.email == email)
    ).fetchone()
    return row is not None


def _add_blacklist(conn, email, reason):
    """Insert ``email`` into the blacklist; idempotent (an existing row is kept)."""
    if _is_blacklisted(conn, email):
        return
    try:
        conn.execute(
            insert(email_blacklist).values(
                email=email, reason=reason, created_at=_utcnow()
            )
        )
    except IntegrityError:
        # Lost a concurrent insert race; the row already exists.
        pass


def _unsubscribe_url(email):
    base = (_email_cfg().get("unsubscribe_base_url") or "").rstrip("/")
    token = security.sign_unsubscribe_token(email)
    return f"{base}/auth/email/unsubscribe?email={quote(email)}&token={token}"


def _enforce_email_verification(email, code):
    """Consume a valid registration code for ``email`` or raise HTTP 4xx.

    A row carrying ``bypass`` (the ``on_smtp_error: allow`` fallback) authorizes
    registration without a code until it expires. A wrong code increments the
    row's attempt counter; exceeding ``max_verify_attempts`` forces a re-send.
    """
    max_attempts = int(_email_cfg().get("max_verify_attempts", 5))
    with engine.connect() as conn:
        if _is_blacklisted(conn, email):
            raise HTTPException(status_code=403, detail="This email address is unsubscribed")
        row = conn.execute(
            select(email_verification)
            .where(
                email_verification.c.email == email,
                email_verification.c.purpose == "register",
                email_verification.c.consumed == 0,
                email_verification.c.expires_at >= _utcnow(),
            )
            .order_by(email_verification.c.id.desc())
        ).fetchone()
        if row is None:
            raise HTTPException(
                status_code=400, detail="Request an email verification code first"
            )
        if int(row.bypass or 0) == 1:
            conn.execute(
                update(email_verification)
                .where(email_verification.c.id == row.id)
                .values(consumed=1)
            )
            conn.commit()
            return
        if int(row.attempts or 0) >= max_attempts:
            raise HTTPException(
                status_code=400, detail="Too many incorrect codes; request a new one"
            )
        if security.hash_email_code((code or "").strip()) == row.code_hash:
            conn.execute(
                update(email_verification)
                .where(email_verification.c.id == row.id)
                .values(consumed=1)
            )
            conn.commit()
            return
        conn.execute(
            update(email_verification)
            .where(email_verification.c.id == row.id)
            .values(attempts=email_verification.c.attempts + 1)
        )
        conn.commit()
    raise HTTPException(status_code=400, detail="Incorrect verification code")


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
# Reusable fixed-window throttle (email verification sends)
# --------------------------------------------------------------------------

class _SlidingThrottle:
    """Fixed-window counter keyed by an arbitrary string (single-process).

    Counts how many times each key may ``hit`` within a window and hard-caps the
    number of tracked keys, so cycling keys cannot grow the map without bound.
    """

    def __init__(self, max_entries=10000):
        self._lock = threading.Lock()
        self._hits = {}
        self._max_entries = max_entries

    def _sweep(self, now, window):
        for key in [k for k, (_, start) in self._hits.items() if now - start > window]:
            self._hits.pop(key, None)

    def _evict_oldest(self):
        while len(self._hits) >= self._max_entries:
            oldest = min(self._hits, key=lambda k: self._hits[k][1])
            self._hits.pop(oldest, None)

    def hit(self, key, limit, window, detail):
        if limit <= 0:
            return
        now = datetime.now(timezone.utc).timestamp()
        with self._lock:
            self._sweep(now, window)
            self._evict_oldest()
            count, start = self._hits.get(key, (0, now))
            if count >= limit:
                raise HTTPException(status_code=429, detail=detail)
            self._hits[key] = (count + 1, start)


# Separate maps so a burst against one email cannot exhaust another's quota.
_email_send_email_throttle = _SlidingThrottle()
_email_send_ip_throttle = _SlidingThrottle()

# Password-reset send throttles: kept apart from the registration maps so a
# burst of reset requests cannot consume the registration email/IP quota (and
# vice versa).
_reset_send_email_throttle = _SlidingThrottle()
_reset_send_ip_throttle = _SlidingThrottle()


# --------------------------------------------------------------------------
# Request models
# --------------------------------------------------------------------------

class RegisterInput(BaseModel):
    username: str
    email: str
    password: str
    email_code: str = ""


class SendCodeInput(BaseModel):
    email: str
    # Optional: when supplied the verification mail greets the user by name.
    username: str = ""


class ForgotPasswordInput(BaseModel):
    email: str


class ResetPasswordInput(BaseModel):
    email: str
    code: str
    new_password: str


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


class BlacklistInput(BaseModel):
    email: str
    reason: str = ""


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
    # Only when the feature is switched on does registration require (and
    # consume) an email verification code; otherwise behaviour is unchanged.
    if _email_cfg().get("enabled"):
        _enforce_email_verification(email, payload.email_code)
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


@app.post("/auth/email/verification-code")
def send_verification_code(payload: SendCodeInput, request: Request):
    """Send a registration verification code to an email address.

    Only active when ``email_verification.enabled`` is true; otherwise the route
    reports 404 and registration behaves exactly as before.
    """
    cfg = _email_cfg()
    if not cfg.get("enabled"):
        raise HTTPException(status_code=404, detail="Email verification is disabled")
    client_ip = _client_ip(request)
    email = (payload.email or "").strip()
    if not _valid_email(email):
        raise HTTPException(status_code=400, detail="A valid email is required")
    limit = int(cfg.get("max_send_per_email", 5))
    window = int(cfg.get("send_window_seconds", 3600))
    _email_send_email_throttle.hit(
        f"email:{email}", limit, window,
        "Too many verification codes requested for this email; try again later",
    )
    _email_send_ip_throttle.hit(
        f"ip:{client_ip}", max(limit, 1) * 10, window,
        "Too many verification requests from this client; try again later",
    )
    with engine.connect() as conn:
        if _is_blacklisted(conn, email):
            raise HTTPException(status_code=403, detail="This email address is unsubscribed")
        if _get_user(conn, email=email) is not None:
            raise HTTPException(status_code=409, detail="Email already registered")
    code = security.generate_numeric_code(int(cfg.get("code_length", 6)))
    ttl = int(cfg.get("code_ttl_seconds", 600))
    username = (payload.username or "").strip()
    bypass = 0
    try:
        mailer.send_verification_code(
            email, code, _unsubscribe_url(email), ttl, username
        )
    except Exception as exc:
        print(f"[WARNING] verification email to {email!r} failed: {exc}", flush=True)
        if cfg.get("on_smtp_error") == "block":
            raise HTTPException(
                status_code=502,
                detail="Mail service unavailable; registration is temporarily disabled",
            )
        # on_smtp_error == "allow": fall back to disabled for this address.
        bypass = 1
    with engine.connect() as conn:
        # Supersede any earlier unconsumed code for this address.
        conn.execute(
            update(email_verification)
            .where(
                email_verification.c.email == email,
                email_verification.c.purpose == "register",
                email_verification.c.consumed == 0,
            )
            .values(consumed=1)
        )
        conn.execute(
            insert(email_verification).values(
                email=email,
                purpose="register",
                code_hash=security.hash_email_code(code),
                expires_at=_utcnow() + timedelta(seconds=ttl),
                attempts=0,
                consumed=0,
                bypass=bypass,
                created_at=_utcnow(),
            )
        )
        conn.commit()
    return {
        "sent": bypass == 0,
        "verification_required": bypass == 0,
        "expires_in": ttl,
    }


@app.get("/auth/email/unsubscribe")
def unsubscribe(email: str = Query(""), token: str = Query("")):
    """One-click unsubscribe: add the address to the blacklist."""
    if not _email_cfg().get("enabled"):
        raise HTTPException(status_code=404, detail="Email verification is disabled")
    address = (email or "").strip()
    if not address or not security.verify_unsubscribe_token(address, token):
        raise HTTPException(status_code=400, detail="Invalid unsubscribe link")
    with engine.connect() as conn:
        _add_blacklist(conn, address, "unsubscribe")
        conn.commit()
    return HTMLResponse(
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>已退订</title></head>"
        "<body style='font-family:sans-serif;padding:2rem'>"
        "<h2>已退订</h2>"
        "<p>该邮箱已加入退订名单，将不再收到验证邮件。</p>"
        "</body></html>"
    )


@app.get("/auth/email/status")
def email_status():
    """Capability discovery for the SPA (served on via the main backend).

    Exposes ONLY whether email verification is enabled and the code lifetime;
    never any SMTP host/credential. Always 200 so callers read a plain boolean.
    The main backend relays this into ``/api/config`` so the frontend knows
    whether to render the verification-code UI.
    """
    cfg = _email_cfg()
    return {
        "email_verification": {
            "enabled": bool(cfg.get("enabled")),
            "code_ttl_seconds": int(cfg.get("code_ttl_seconds", 600)),
        }
    }


# ---- Password reset by email (self-service; master switch = email_verification) ----


@app.post("/auth/password/forgot")
def password_forgot(payload: ForgotPasswordInput, request: Request):
    """Email a password-reset code. Only active when the master switch is on.

    Anti-enumeration: the response is IDENTICAL whether or not an account exists
    (or the account is disabled / the address is blacklisted / the SMTP send
    fails). ``on_smtp_error`` is deliberately ignored here: returning 502 for an
    existing-but-unsendable account would itself leak which addresses are
    registered. Failures are logged only.
    """
    cfg = _email_cfg()
    if not cfg.get("enabled"):
        raise HTTPException(status_code=404, detail="Email service is disabled")
    client_ip = _client_ip(request)
    email = (payload.email or "").strip()
    if not _valid_email(email):
        raise HTTPException(status_code=400, detail="A valid email is required")
    limit = int(cfg.get("max_send_per_email", 5))
    window = int(cfg.get("send_window_seconds", 3600))
    _reset_send_email_throttle.hit(
        f"reset-email:{email}", limit, window,
        "Too many reset codes requested for this email; try again later",
    )
    _reset_send_ip_throttle.hit(
        f"reset-ip:{client_ip}", max(limit, 1) * 10, window,
        "Too many reset requests from this client; try again later",
    )
    ttl = int(cfg.get("code_ttl_seconds", 600))
    # Decide silently whether to actually send; never reveal the outcome.
    with engine.connect() as conn:
        if _is_blacklisted(conn, email):
            return {"sent": True, "expires_in": ttl}
        user = _get_user(conn, email=email)
        if user is None or (user.status or "active") != "active":
            return {"sent": True, "expires_in": ttl}
    code = security.generate_numeric_code(int(cfg.get("code_length", 6)))
    sent = True
    try:
        mailer.send_password_reset_code(email, code, ttl, user.username)
    except Exception as exc:
        sent = False
        print(f"[WARNING] password reset email to {email!r} failed: {exc}", flush=True)
    if sent:
        with engine.connect() as conn:
            # Supersede any earlier unconsumed reset code for this address.
            conn.execute(
                update(email_verification)
                .where(
                    email_verification.c.email == email,
                    email_verification.c.purpose == "reset",
                    email_verification.c.consumed == 0,
                )
                .values(consumed=1)
            )
            # Never a ``bypass`` row: a reset must always require the code.
            conn.execute(
                insert(email_verification).values(
                    email=email,
                    purpose="reset",
                    code_hash=security.hash_email_code(code),
                    expires_at=_utcnow() + timedelta(seconds=ttl),
                    attempts=0,
                    consumed=0,
                    bypass=0,
                    created_at=_utcnow(),
                )
            )
            conn.commit()
    return {"sent": True, "expires_in": ttl}


@app.post("/auth/password/reset")
def password_reset(payload: ResetPasswordInput):
    """Consume a reset code and set a new password. Master-switch gated.

    Any failure (no code, expired, wrong code, unknown/disabled account) returns
    the SAME generic error so the endpoint cannot be used to enumerate accounts.
    On success the password is changed, all refresh tokens are revoked and the
    token version is bumped, so every existing session is logged out; the caller
    re-authenticates afterwards (this endpoint does not issue tokens).
    """
    cfg = _email_cfg()
    if not cfg.get("enabled"):
        raise HTTPException(status_code=404, detail="Email service is disabled")
    _validate_password(payload.new_password)
    email = (payload.email or "").strip()
    generic = HTTPException(status_code=400, detail="Invalid or expired code")
    if not _valid_email(email):
        raise generic
    max_attempts = int(cfg.get("max_verify_attempts", 5))
    with engine.connect() as conn:
        row = conn.execute(
            select(email_verification)
            .where(
                email_verification.c.email == email,
                email_verification.c.purpose == "reset",
                email_verification.c.consumed == 0,
                email_verification.c.expires_at >= _utcnow(),
            )
            .order_by(email_verification.c.id.desc())
        ).fetchone()
        if row is None:
            raise generic
        if int(row.attempts or 0) >= max_attempts:
            raise HTTPException(
                status_code=400, detail="Too many incorrect codes; request a new one"
            )
        if security.hash_email_code((payload.code or "").strip()) != row.code_hash:
            conn.execute(
                update(email_verification)
                .where(email_verification.c.id == row.id)
                .values(attempts=email_verification.c.attempts + 1)
            )
            conn.commit()
            raise generic
        user = _get_user(conn, email=email)
        if user is None or (user.status or "active") != "active":
            raise generic
        # Atomically claim the row (single use): a concurrent request presenting
        # the same code matches 0 rows and is rejected.
        claimed = conn.execute(
            update(email_verification)
            .where(
                email_verification.c.id == row.id,
                email_verification.c.consumed == 0,
            )
            .values(consumed=1)
        )
        if claimed.rowcount != 1:
            raise generic
        uid = user.uid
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
        _audit(conn, uid, "password_reset", uid)
        conn.commit()
    return {"reset": True}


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


# ---- Internal: email blacklist management (service token or admin JWT) ----

@app.get("/auth/internal/email-blacklist")
def internal_list_blacklist(
    query: str = Query(""),
    limit: int = Query(200),
    _cred=Depends(require_internal),
):
    effective_limit = max(0, limit or 0)
    if effective_limit == 0:
        return {"emails": []}
    stmt = select(email_blacklist)
    needle = (query or "").strip().lower()
    if needle:
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(
            func.lower(email_blacklist.c.email).like(f"%{escaped}%", escape="\\")
        )
    stmt = stmt.order_by(email_blacklist.c.created_at.desc()).limit(effective_limit)
    with engine.connect() as conn:
        rows = conn.execute(stmt).fetchall()
    return {
        "emails": [
            {"email": r.email, "reason": r.reason, "created_at": _iso(r.created_at)}
            for r in rows
        ]
    }


@app.post("/auth/internal/email-blacklist")
def internal_add_blacklist(payload: BlacklistInput, _cred=Depends(require_internal)):
    email = (payload.email or "").strip()
    if not _valid_email(email):
        raise HTTPException(status_code=400, detail="A valid email is required")
    reason = (payload.reason or "").strip() or "admin"
    with engine.connect() as conn:
        _add_blacklist(conn, email, reason)
        _audit(conn, _cred.get("actor"), "blacklist_add", None, {"email": email})
        conn.commit()
        row = conn.execute(
            select(email_blacklist).where(email_blacklist.c.email == email)
        ).fetchone()
    return {
        "email": email,
        "reason": row.reason if row is not None else reason,
        "created_at": _iso(row.created_at) if row is not None else None,
    }


@app.delete("/auth/internal/email-blacklist/{email}")
def internal_delete_blacklist(email: str, _cred=Depends(require_internal)):
    address = (email or "").strip()
    with engine.connect() as conn:
        result = conn.execute(
            delete(email_blacklist).where(email_blacklist.c.email == address)
        )
        _audit(conn, _cred.get("actor"), "blacklist_remove", None, {"email": address})
        conn.commit()
    return {"removed": bool(result.rowcount), "email": address}


if __name__ == "__main__":
    import uvicorn

    server = config["server"]
    uvicorn.run(
        app,
        host=server.get("host", "0.0.0.0"),
        port=int(server["port"]),
        loop="asyncio",
    )
