"""Self-service profile endpoints (general user info in the system database).

Identity fields (username/email/password) live in the auth database and are
managed by authserver; these endpoints only touch the local ``user_profile``
row keyed by the caller's uid taken from the verified token.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from data_access.llm_log import get_user_token_usage
from data_access.user_profile_db import ensure_profile, update_profile
from utils.auth import Principal, require_user
from utils.token_limit import resolve_token_limit

router = APIRouter()


class ProfileUpdate(BaseModel):
    display_name: Optional[str] = None
    description: Optional[str] = None
    gender: Optional[str] = None
    birthday: Optional[str] = None
    avatar: Optional[str] = None


@router.get("/api/profile/")
def get_my_profile(principal: Principal = Depends(require_user)):
    profile = ensure_profile(principal.uid) or {}
    # Attach the caller's own real LLM usage (read-only aggregate from llm_log)
    # so the profile page can show total and last-24h token consumption.
    usage = get_user_token_usage(principal.uid)
    # Effective per-user limit (their own token_limit when set, else config default).
    limit = resolve_token_limit(profile.get("token_limit"))
    return {**profile, **usage, "token_limit_effective": limit}


@router.put("/api/profile/")
def update_my_profile(entry: ProfileUpdate, principal: Principal = Depends(require_user)):
    updates = {
        key: value
        for key, value in entry.model_dump().items()
        if value is not None
    }
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    return update_profile(principal.uid, updates)
