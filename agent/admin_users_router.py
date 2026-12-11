"""Admin user management (aggregated across the auth and system databases).

Identity fields (username/email/password/role/status) are owned by authserver;
general profile fields live locally in ``user_profile``. Because the two
databases may sit on different hosts, they cannot be joined — this router merges
them in application code, keyed by uid, and presents a single admin API.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from data_access.llm_log import (
    get_guest_token_usage,
    get_user_token_totals,
    get_user_token_usage,
)
from data_access.user_profile_db import (
    delete_profile,
    get_profile,
    get_profiles,
    update_profile,
)
from utils import auth_client
from utils.auth import Principal, require_admin
from utils.auth_client import AuthServiceError
from utils.token_limit import resolve_token_limit

router = APIRouter(dependencies=[Depends(require_admin)])

# ``role`` is intentionally NOT updatable: an account's identity (user/admin) is
# fixed at creation and cannot be switched afterwards.
_IDENTITY_FIELDS = ("username", "email", "status")
_PROFILE_FIELDS = ("display_name", "description", "gender", "birthday", "avatar", "token_limit")
# Real LLM usage aggregated from llm_log, keyed by uid (read-only, never stored
# back into user_profile).
_USAGE_FIELDS = ("total_tokens", "last_24h_tokens")


class AdminCreateUser(BaseModel):
    username: str
    email: str
    password: str
    role: str = "user"
    display_name: Optional[str] = None
    description: Optional[str] = None
    gender: Optional[str] = None
    birthday: Optional[str] = None
    avatar: Optional[str] = None
    token_limit: Optional[int] = Field(None, ge=0)


class AdminUserUpdate(BaseModel):
    username: Optional[str] = None
    email: Optional[str] = None
    status: Optional[str] = None
    display_name: Optional[str] = None
    description: Optional[str] = None
    gender: Optional[str] = None
    birthday: Optional[str] = None
    avatar: Optional[str] = None
    token_limit: Optional[int] = Field(None, ge=0)


class PasswordReset(BaseModel):
    password: str


class StatusChange(BaseModel):
    status: str


def _merge(user, profiles=None, usage_map=None):
    if not user:
        return user
    uid = user.get("uid")
    if profiles is not None:
        profile = profiles.get(uid) or {}
    else:
        profile = get_profile(uid) or {}
    merged = dict(user)
    for field in _PROFILE_FIELDS:
        merged[field] = profile.get(field)
    # Effective rolling-24h token limit: the stored per-user value when set, else
    # the config default. Computed from the already-fetched profile (no extra
    # query), so the batch list stays N+1-free.
    merged["token_limit_effective"] = resolve_token_limit(profile.get("token_limit"))
    # Token usage is a read-only aggregate from llm_log. The list endpoint passes
    # a pre-fetched ``{uid: usage}`` map (possibly empty) so users with no rows do
    # not trigger a per-user lookup; single-user endpoints look it up directly.
    if usage_map is not None:
        usage = usage_map.get(uid) or {}
    else:
        usage = get_user_token_usage(uid)
    for field in _USAGE_FIELDS:
        merged[field] = int((usage or {}).get(field) or 0)
    return merged


def _service_http_error(exc: AuthServiceError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/api/admin/users/")
async def list_users(
    query: str = Query(""),
    role: str = Query(""),
    limit: int = Query(200),
):
    try:
        users = await auth_client.list_users(query=query, role=role, limit=limit)
    except AuthServiceError as exc:
        raise _service_http_error(exc)
    # Fetch every profile in ONE batch query (no per-user N+1), and run the
    # blocking DB work in a threadpool so a large user list cannot stall the
    # event loop for concurrent requests (including SSE streams).
    uids = [u.get("uid") for u in users]
    profiles = await run_in_threadpool(get_profiles, uids)
    usage_map = await run_in_threadpool(get_user_token_totals, uids)
    # Combined token usage for all guest (uid=NULL) anonymous sessions, shown as
    # a summary above the per-user list.
    guest = await run_in_threadpool(get_guest_token_usage)
    return {"users": [_merge(u, profiles, usage_map) for u in users], "guest": guest}


@router.get("/api/admin/users/{uid}")
async def get_user(uid: str):
    try:
        user = await auth_client.get_user(uid)
    except AuthServiceError as exc:
        raise _service_http_error(exc)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return _merge(user)


@router.post("/api/admin/users/")
async def create_user(entry: AdminCreateUser):
    try:
        user = await auth_client.create_user(
            entry.username, entry.email, entry.password, entry.role
        )
    except AuthServiceError as exc:
        raise _service_http_error(exc)
    profile = {
        field: getattr(entry, field)
        for field in _PROFILE_FIELDS
        if getattr(entry, field, None) is not None
    }
    if profile:
        update_profile(user.get("uid"), profile)
    return _merge(user)


@router.patch("/api/admin/users/{uid}")
async def update_user(uid: str, entry: AdminUserUpdate,
                      principal: Principal = Depends(require_admin)):
    dump = entry.model_dump()
    identity = {k: v for k, v in dump.items() if k in _IDENTITY_FIELDS and v is not None}
    profile = {k: v for k, v in dump.items() if k in _PROFILE_FIELDS and v is not None}
    if not identity and not profile:
        raise HTTPException(status_code=400, detail="No fields to update")
    # The dedicated endpoints already forbid an admin from disabling their own
    # account (set_status) or deleting it (delete_user). This general update can
    # also carry a ``status`` field, so without the same guard it bypasses that
    # protection and lets the sole admin lock themselves out.
    if uid == principal.uid and identity.get("status") == "disabled":
        raise HTTPException(
            status_code=403, detail="Admins cannot disable their own account"
        )
    user = None
    if identity:
        try:
            user = await auth_client.update_user(uid, identity)
        except AuthServiceError as exc:
            raise _service_http_error(exc)
    if profile:
        update_profile(uid, profile)
    if user is None:
        try:
            user = await auth_client.get_user(uid)
        except AuthServiceError as exc:
            raise _service_http_error(exc)
    return _merge(user)


@router.delete("/api/admin/users/{uid}")
async def delete_user(uid: str, principal: Principal = Depends(require_admin)):
    if uid == principal.uid:
        raise HTTPException(status_code=403, detail="Admins cannot delete their own account")
    try:
        await auth_client.delete_user(uid)
    except AuthServiceError as exc:
        raise _service_http_error(exc)
    delete_profile(uid)
    return {"deleted": True, "uid": uid}


@router.post("/api/admin/users/{uid}/password")
async def reset_password(uid: str, entry: PasswordReset):
    try:
        await auth_client.reset_password(uid, entry.password)
    except AuthServiceError as exc:
        raise _service_http_error(exc)
    return {"reset": True, "uid": uid}


@router.post("/api/admin/users/{uid}/status")
async def set_status(uid: str, entry: StatusChange,
                     principal: Principal = Depends(require_admin)):
    if uid == principal.uid and entry.status == "disabled":
        raise HTTPException(
            status_code=403, detail="Admins cannot disable their own account"
        )
    try:
        user = await auth_client.set_status(uid, entry.status)
    except AuthServiceError as exc:
        raise _service_http_error(exc)
    return _merge(user)
