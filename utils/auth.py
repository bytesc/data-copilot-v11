"""Authentication / authorization helpers for the main backend.

Tokens are issued by the standalone authserver (RS256, asymmetric). This process
only ever holds the PUBLIC key, fetched from the authserver JWKS endpoint, and
verifies signatures locally. The auth database credentials are never available
here by design.

The main backend is a resource server: it decides, per endpoint, whether a
request is anonymous (chat), authenticated (profile), or admin-only (all edit
interfaces + user management).
"""

import os
import threading
import time
from dataclasses import dataclass
from typing import Optional

import httpx
import jwt
from fastapi import Header, HTTPException

from utils.get_config import config_data

try:  # PyJWT >= 2.6
    from jwt import PyJWKClient
except ImportError:  # pragma: no cover
    PyJWKClient = None


_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_AUTH_CFG = config_data.get("auth") if isinstance(config_data.get("auth"), dict) else {}
_ENABLE_AUTH = bool(config_data.get("enable_auth", True))
# When false, guests are not allowed: every chat/API request must be authenticated.
_ALLOW_GUEST = bool(config_data.get("allow_guest", True))
_JWKS_URL = _AUTH_CFG.get("jwks_url")
_ISSUER = _AUTH_CFG.get("issuer")
_AUDIENCE = _AUTH_CFG.get("audience")
_ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "EdDSA"]
_TOKEN_STATE_TTL = 45.0  # seconds to cache uid -> (token_version, status)


def _resolve_path(path):
    if not path:
        return None
    if os.path.isabs(path):
        return path
    return os.path.join(_PROJECT_ROOT, path)


_SERVICE_TOKEN_PATH = _resolve_path(_AUTH_CFG.get("service_token_file"))

if _ENABLE_AUTH and not _JWKS_URL:
    print(
        "[WARNING] enable_auth is true but auth.jwks_url is not configured; "
        "admin-only endpoints will reject every request.",
        flush=True,
    )


@dataclass(frozen=True)
class Principal:
    # uid is None only for the synthetic guest principal used when enable_auth is
    # false (legacy, pre-auth single-user mode): it owns the uid-less sessions.
    uid: Optional[str]
    username: str
    role: str
    token_version: int = 1

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def auth_enabled() -> bool:
    return _ENABLE_AUTH


def allow_guest() -> bool:
    """True when unauthenticated (guest) requests may use chat/read APIs."""
    return _ALLOW_GUEST


def auth_base_url() -> Optional[str]:
    return _AUTH_CFG.get("base_url")


def auth_timeout() -> float:
    try:
        return float(_AUTH_CFG.get("timeout", 5) or 5)
    except (TypeError, ValueError):
        return 5.0


def bearer_token(authorization: Optional[str]) -> Optional[str]:
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        return token or None
    return None


def service_token() -> Optional[str]:
    if not _SERVICE_TOKEN_PATH or not os.path.exists(_SERVICE_TOKEN_PATH):
        return None
    try:
        with open(_SERVICE_TOKEN_PATH, "r", encoding="utf-8") as handle:
            return handle.read().strip() or None
    except OSError:
        return None


# --------------------------------------------------------------------------
# JWKS + token verification
# --------------------------------------------------------------------------

# The JWKS client is built LAZILY (on the first verification request), NOT at
# import time. Building it eagerly meant a backend started while the authserver
# was down could capture a permanently broken client and then reject every token
# with a SILENT 401 until it was restarted. Building lazily lets the first
# request after the authserver becomes reachable do the work, and a transient
# failure is retried on the next request instead of disabling auth for the
# whole process lifetime (see docs/deployment.md).
_jwk_client = None
_jwk_client_lock = threading.Lock()

# Rate-limit the JWKS failure log so a prolonged authserver outage does not
# print one line per rejected request.
_JWKS_LOG_INTERVAL = 30.0
_jwks_log_lock = threading.Lock()
_jwks_last_log = 0.0


def _jwks_log(message):
    """Print a JWKS problem at most once per _JWKS_LOG_INTERVAL seconds."""
    global _jwks_last_log
    now = time.time()
    with _jwks_log_lock:
        if now - _jwks_last_log < _JWKS_LOG_INTERVAL:
            return
        _jwks_last_log = now
    print(f"[authserver] JWKS {message}", flush=True)


def _get_jwk_client():
    """Return the JWKS client, building it on demand (thread-safe)."""
    global _jwk_client
    if _jwk_client is not None:
        return _jwk_client
    if PyJWKClient is None or not _JWKS_URL:
        return None
    with _jwk_client_lock:
        if _jwk_client is None:
            try:
                _jwk_client = PyJWKClient(
                    _JWKS_URL,
                    cache_keys=True,
                    cache_jwk_set=True,
                    lifespan=300,
                    timeout=5,
                )
            except Exception as exc:  # pragma: no cover
                _jwks_log(f"client init failed for {_JWKS_URL}: {exc}")
                return None
    return _jwk_client


def _invalidate_jwk_client(reason):
    """Drop the cached JWKS client so the next request rebuilds/refetches it.

    Called when fetching a signing key fails (authserver down / still starting /
    key rotated): keeping a client that cannot reach the JWKS would make the
    401 permanent for the process lifetime, which is the silent failure this
    lazy (re)building exists to avoid.
    """
    global _jwk_client
    with _jwk_client_lock:
        _jwk_client = None
    _jwks_log(f"unreachable at {_JWKS_URL} ({reason}); will retry")


def _decode(token):
    """Verify signature + claims. Raises jwt.PyJWTError on any failure."""
    client = _get_jwk_client()
    if client is None:
        raise jwt.InvalidTokenError("JWKS client is not configured")
    try:
        signing_key = client.get_signing_key_from_jwt(token)
    except jwt.InvalidTokenError:
        # Malformed/undecodable token: not a JWKS reachability problem, so keep
        # the cached client and just reject this token.
        raise
    except Exception as exc:
        # Anything else (connection refused, timeout, empty/kid-mismatched JWKS)
        # is a JWKS problem: drop the client so the next request retries.
        _invalidate_jwk_client(str(exc) or exc.__class__.__name__)
        raise
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=_ALGORITHMS,
        audience=_AUDIENCE,
        issuer=_ISSUER,
        options={"require": ["exp", "sub"], "verify_aud": bool(_AUDIENCE)},
    )


class AuthStartupError(RuntimeError):
    """Raised at startup when auth is mandatory but the authserver is unreachable."""


def startup_auth_check():
    """Probe the authserver once at startup and surface the result loudly.

    The backend does not otherwise touch the authserver at startup, so a
    missing/unreachable authserver used to show up only as silent 401s later.
    When ``allow_guest`` is true (default) an unreachable authserver is logged
    as ``[ERROR]`` and startup continues (guest chat still works, and JWKS
    verification retries per request). When ``allow_guest`` is false the whole
    app is unusable without auth, so an unreachable authserver aborts startup
    (mirroring the structural-config fail-fast convention).
    """
    if not _ENABLE_AUTH or not _JWKS_URL:
        return
    try:
        reachable = httpx.get(_JWKS_URL, timeout=auth_timeout()).status_code == 200
    except Exception:
        reachable = False
    if reachable:
        return
    detail = (
        f"authserver JWKS is not reachable at startup ({_JWKS_URL}). "
        "Start the authserver BEFORE the backend; token verification retries "
        "automatically once it becomes reachable."
    )
    if not _ALLOW_GUEST:
        print(f"[FATAL] {detail}", flush=True)
        raise AuthStartupError(detail)
    print(f"[ERROR] {detail}", flush=True)


# --------------------------------------------------------------------------
# Revocation check (token_version / status); short-TTL cache, fail-open
# --------------------------------------------------------------------------

_state_lock = threading.Lock()
_state_cache = {}  # uid -> (expires_at, token_version, status, ok)


def _fetch_token_state(uid):
    base_url = _AUTH_CFG.get("base_url")
    token = service_token()
    timeout = float(_AUTH_CFG.get("timeout", 5) or 5)
    if not base_url or not token:
        return None
    url = f"{base_url.rstrip('/')}/auth/internal/token-state/{uid}"
    try:
        resp = httpx.get(url, headers={"X-Service-Token": token}, timeout=timeout)
        if resp.status_code != 200:
            return None
        data = resp.json()
        return int(data.get("token_version", 1)), (data.get("status") or "active")
    except Exception:
        return None


# --------------------------------------------------------------------------
# Email-verification capability (relayed to the SPA through /api/config)
# --------------------------------------------------------------------------

_EMAIL_STATUS_TTL = 60.0  # seconds to cache the authserver's email-verification flag
_email_status_lock = threading.Lock()
_email_status_cache = {"expires_at": 0.0, "value": None}


def _fetch_email_status():
    base_url = auth_base_url()
    if not base_url:
        return None
    url = f"{base_url.rstrip('/')}/auth/email/status"
    try:
        resp = httpx.get(url, timeout=auth_timeout())
        if resp.status_code != 200:
            return None
        data = resp.json().get("email_verification") or {}
        return {
            "enabled": bool(data.get("enabled")),
            "code_ttl_seconds": int(data.get("code_ttl_seconds", 600) or 600),
        }
    except Exception:
        return None


def email_verification_status() -> dict:
    """Return the authserver's email-verification capability.

    Cached briefly so ``/api/config`` does not hit the authserver on every poll.
    Reported OFF (fail-safe) when the authserver is unreachable, not configured,
    or predates the endpoint (404) — matching the "disabled = legacy behaviour"
    contract, so the SPA falls back to the pre-verification UI.
    """
    now = time.time()
    with _email_status_lock:
        cached = _email_status_cache["value"]
        if cached is not None and _email_status_cache["expires_at"] > now:
            return cached
    status = _fetch_email_status() or {"enabled": False, "code_ttl_seconds": 600}
    with _email_status_lock:
        _email_status_cache["value"] = status
        _email_status_cache["expires_at"] = now + _EMAIL_STATUS_TTL
    return status


def token_state_ok(principal: Principal) -> bool:
    """Return False when the user is disabled or the token version is stale.

    Fails OPEN (returns True) when the authserver is unreachable: the signature
    was already verified and access tokens are short-lived, so the worst case is
    bounded by the token TTL rather than an outage locking everyone out.
    """
    if not principal.uid:
        return True
    now = time.time()
    with _state_lock:
        cached = _state_cache.get(principal.uid)
        if cached and cached[0] > now:
            return cached[3]
    state = _fetch_token_state(principal.uid)
    if state is None:
        ok = True
        tv, status = principal.token_version, "active"
    else:
        tv, status = state
        ok = status == "active" and int(tv) == int(principal.token_version)
    with _state_lock:
        # Drop entries whose TTL has elapsed before inserting the new one, so the
        # cache cannot grow without bound over a long-running process (one entry
        # per uid would otherwise accumulate forever).
        for key in [name for name, entry in _state_cache.items() if entry[0] <= now]:
            _state_cache.pop(key, None)
        _state_cache[principal.uid] = (now + _TOKEN_STATE_TTL, tv, status, ok)
    return ok


def authenticate(token: Optional[str], check_revocation: bool = False) -> Optional[Principal]:
    """Return a Principal for a valid token, else None. Never raises."""
    if not _ENABLE_AUTH or not token:
        return None
    try:
        payload = _decode(token)
    except jwt.PyJWTError:
        return None
    except Exception:
        return None
    uid = payload.get("sub")
    if not uid:
        return None
    principal = Principal(
        uid=uid,
        username=payload.get("username") or "",
        role=payload.get("role") or "user",
        token_version=int(payload.get("tv", 1)),
    )
    if check_revocation and not token_state_ok(principal):
        return None
    return principal


_UNSET = object()


def resolve_principal(request, check_revocation: bool = False) -> Optional[Principal]:
    """Authenticate a request's bearer token once, caching on ``request.state``.

    The middleware that runs first (``enforce_auth_policy``) resolves the
    principal and stores it on ``request.scope["state"]``; every later middleware
    and handler built from the same scope reuses that result instead of verifying
    the token again. A cached non-revocation principal is upgraded in place the
    first time a caller needs the revocation check, so at most one extra
    verification ever happens.

    Runs synchronously; callers on the event loop must wrap it in a threadpool so
    a JWKS cache miss cannot block the loop.
    """
    cached = getattr(request.state, "auth_principal", _UNSET)
    if cached is not _UNSET:
        if check_revocation and not getattr(request.state, "auth_revocation_checked", False):
            principal = authenticate(
                bearer_token(request.headers.get("authorization")), True
            )
            request.state.auth_principal = principal
            request.state.auth_revocation_checked = True
            return principal
        return cached
    principal = authenticate(
        bearer_token(request.headers.get("authorization")), check_revocation
    )
    request.state.auth_principal = principal
    if check_revocation:
        request.state.auth_revocation_checked = True
    return principal


# --------------------------------------------------------------------------
# FastAPI dependencies
# --------------------------------------------------------------------------

def get_optional_user(authorization: Optional[str] = Header(None)) -> Optional[Principal]:
    return authenticate(bearer_token(authorization))


def require_user(authorization: Optional[str] = Header(None)) -> Principal:
    principal = authenticate(bearer_token(authorization))
    if principal is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return principal


def require_viewer(authorization: Optional[str] = Header(None)) -> Principal:
    """Dependency for session/history/read endpoints.

    With authentication enabled this is a strict login requirement (guests get
    401), exactly like ``require_user``. When ``enable_auth`` is false the whole
    deployment reverts to the pre-auth behaviour where everyone is a guest; a
    synthetic guest principal (``uid=None``) is returned instead of rejecting
    the request. Sessions are still persisted in that mode, so without this
    fallback the stored history would be written but unreachable. A ``uid=None``
    guest has no owner filter, i.e. it sees every (uid-less) session, matching the
    legacy single-user mode.
    """
    principal = authenticate(bearer_token(authorization))
    if principal is not None:
        return principal
    if not _ENABLE_AUTH:
        return Principal(uid=None, username="", role="guest", token_version=1)
    raise HTTPException(status_code=401, detail="Authentication required")


def require_viewer_or_guest(authorization: Optional[str] = Header(None)) -> Principal:
    """Dependency for the read-by-session-id endpoints (history / files).

    A logged-in caller (admin or user) is returned as-is. An unauthenticated
    caller is admitted ONLY as a guest: when ``allow_guest`` is false guests are
    rejected with 401 (and the auth middleware blocks such paths first);
    otherwise a synthetic guest principal (``uid=None``) is returned so the guest
    can open a specific session by its ``session_id``.

    The *session list* endpoints deliberately keep ``require_viewer`` and stay
    login-only, so a guest cannot enumerate history. The endpoint then applies
    the ownership check (``main._can_read_session``): a guest may read only
    uid-less (guest-owned) sessions, never a logged-in user's conversation.
    """
    principal = authenticate(bearer_token(authorization))
    if principal is not None:
        return principal
    if not _ENABLE_AUTH or _ALLOW_GUEST:
        return Principal(uid=None, username="", role="guest", token_version=1)
    raise HTTPException(status_code=401, detail="Authentication required")


def require_admin(authorization: Optional[str] = Header(None)) -> Principal:
    principal = authenticate(bearer_token(authorization), check_revocation=True)
    if principal is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="Admin privilege required")
    return principal


# --------------------------------------------------------------------------
# Edit-path classification (used by the admin middleware)
# --------------------------------------------------------------------------

# Paths that the current project gates behind ``enable_edit``. With auth on they
# additionally require an admin principal. Kept as prefixes so future sub-routes
# are covered automatically (consistent with the LLM endpoint prefix list).
_EDIT_PATH_PREFIXES = (
    "/api/sys-knowledge/",
    "/api/db-overview/",
    "/api/table/",
    "/api/comment-manage/",
    "/upload-csv/",
    "/upload-txt/",
    "/api/admin/",
)


def is_edit_path(path: str) -> bool:
    return any(path.startswith(prefix) for prefix in _EDIT_PATH_PREFIXES)


# Paths that stay reachable without a token even when ``allow_guest`` is false.
# ``/api/config`` and ``/api/models/`` stay public so the SPA can boot and show
# the login screen. The doc-workspace READ endpoint mirrors the unauthenticated
# static ``/tmp_imgs/`` file serving: it exposes one file only when its EXACT
# name is supplied (the client remembers the names it created), so it never
# enables enumeration and never writes. Only the GET route is listed here;
# ``save``/``outline``/``drafts`` stay login-gated.
#
# The session-scoped outline listing (``GET /api/session/{session_id}/outlines``)
# is deliberately NOT here: it accepts a ``session_id`` instead of an exact file
# name, so it stays under the normal login gate and the caller still has to pass
# the session ownership check (``main._can_read_session``). It lists only that
# one session's files, so the by-design anti-enumeration property of the
# by-exact-name read route is preserved.
_PUBLIC_API_PREFIXES = (
    "/api/config",
    "/api/models/",
    "/api/doc-workspace/file/",
)


def is_login_gated_path(path: str) -> bool:
    """True when the path must be authenticated while ``allow_guest`` is false.

    Covers the chat/query API and uploads; the paths in ``_PUBLIC_API_PREFIXES``
    stay public: ``/api/config`` and ``/api/models/`` so the frontend can render
    and decide to redirect to /login, and the doc-workspace read-by-exact-name
    endpoint which mirrors the unauthenticated ``/tmp_imgs/`` static file serving.
    """
    if path.startswith(_PUBLIC_API_PREFIXES):
        return False
    return (
        path.startswith("/api/")
        or path.startswith("/upload-csv/")
        or path.startswith("/upload-txt/")
    )
