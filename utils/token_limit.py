"""Effective LLM token limits (rolling 24h window).

Priority for a logged-in user: their own ``user_profile.token_limit`` when set,
otherwise the config default ``llm_token_limit_default``. Guests (uid is None) use
the fixed ``llm_token_limit_guest``. A value of ``0`` means unlimited. Config
values are read here so the enforcement and the API-reported "effective" value
stay in one place.
"""

from config.get_config import config_data
from data_access.user_profile_db import get_token_limit


def _as_int(value, fallback=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def default_token_limit():
    """Config default for a user without an explicit per-user limit."""
    return _as_int(config_data.get("llm_token_limit_default", 0))


def guest_token_limit():
    """Fixed config limit for guests (anonymous, uid=None)."""
    return _as_int(config_data.get("llm_token_limit_guest", 0))


def resolve_token_limit(stored):
    """Resolve a stored per-user limit (may be None) to the effective limit."""
    if stored is None:
        return default_token_limit()
    return _as_int(stored)


def effective_token_limit(uid):
    """Return the limit enforced for ``uid`` (None => guest)."""
    if not uid:
        return guest_token_limit()
    return resolve_token_limit(get_token_limit(uid))
