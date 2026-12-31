"""General (non-sensitive) user profile stored in the system database.

Holds display_name / description / gender / birthday / avatar keyed by ``uid``.
The uid is the same value as ``auth_user.uid`` in the separate auth database;
there is no cross-database foreign key (the two databases may even live on
different hosts), so linkage is purely application-level.
"""

from datetime import datetime

from sqlalchemy import (
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.mysql import LONGTEXT

from data_access.sys_db_conn import sys_engine
from utils.db_schema import ensure_column

metadata = MetaData()

user_profile = Table(
    "user_profile", metadata,
    Column("uid", String(36), primary_key=True,
           comment="全局用户ID(与auth库auth_user.uid同值)"),
    # ``description`` is stored at ARBITRARY length (LONGTEXT): an overlong value
    # is stored instead of failing the write (MySQL strict mode rejects an
    # overlong VARCHAR with a DataError, which surfaced as a 500).
    Column("display_name", String(64), comment="显示名"),
    Column("description", LONGTEXT, comment="描述"),
    Column("gender", String(16), comment="性别"),
    Column("birthday", String(32), comment="生日"),
    Column("avatar", String(512), comment="头像URL"),
    Column("token_limit", Integer, nullable=True,
           comment="近24小时token限额; NULL=用config默认, 0=不限"),
    Column("created_at", DateTime, comment="创建时间"),
    Column("updated_at", DateTime, comment="更新时间"),
)

_EDITABLE_FIELDS = ("display_name", "description", "gender", "birthday", "avatar", "token_limit")


def create_user_profile_table():
    if sys_engine is None:
        return
    metadata.create_all(sys_engine)
    # Existing deployments predate the token_limit column; add it idempotently.
    ensure_column(
        sys_engine, "user_profile", "token_limit",
        "INT NULL COMMENT 'near-24h token limit; NULL=config default, 0=unlimited'",
    )


def _serialize(row):
    if row is None:
        return None
    data = dict(row._mapping)
    for key in ("created_at", "updated_at"):
        value = data.get(key)
        if isinstance(value, datetime):
            data[key] = value.isoformat()
    return data


def get_profile(uid):
    if sys_engine is None or not uid:
        return None
    with sys_engine.connect() as conn:
        row = conn.execute(
            select(user_profile).where(user_profile.c.uid == uid)
        ).fetchone()
    return _serialize(row)


def get_token_limit(uid):
    """Return the stored per-user token limit, or ``None`` when unset/inherit.

    ``None`` means "use the config default"; an int (including 0 = unlimited) is
    the explicit per-user value. Best-effort: ``None`` when unavailable.
    """
    if sys_engine is None or not uid:
        return None
    with sys_engine.connect() as conn:
        row = conn.execute(
            select(user_profile.c.token_limit).where(user_profile.c.uid == uid)
        ).fetchone()
    if row is None:
        return None
    return row[0]


def get_profiles(uids):
    """Batch-fetch profiles for many uids in a single query.

    Returns ``{uid: profile}``. The admin user list needs the profile of every
    listed user; fetching them one by one (``get_profile`` in a loop) was an N+1
    that issued one SELECT and one pool checkout per user. This collapses it to
    one ``WHERE uid IN (...)`` query.
    """
    if sys_engine is None:
        return {}
    wanted = [uid for uid in dict.fromkeys(uids or []) if uid]
    if not wanted:
        return {}
    with sys_engine.connect() as conn:
        rows = conn.execute(
            select(user_profile).where(user_profile.c.uid.in_(wanted))
        ).fetchall()
    profiles = {}
    for row in rows:
        data = _serialize(row)
        if data and data.get("uid"):
            profiles[data["uid"]] = data
    return profiles


def ensure_profile(uid):
    """Return the profile row, creating an empty one on first access."""
    if sys_engine is None or not uid:
        return None
    profile = get_profile(uid)
    if profile is not None:
        return profile
    now = datetime.now()
    try:
        with sys_engine.connect() as conn:
            conn.execute(
                insert(user_profile).values(uid=uid, created_at=now, updated_at=now)
            )
            conn.commit()
    except Exception:
        # A concurrent request may have created it; fall through to the read.
        pass
    return get_profile(uid) or {
        "uid": uid,
        "display_name": None,
        "description": None,
        "gender": None,
        "birthday": None,
        "avatar": None,
    }


def update_profile(uid, updates):
    if sys_engine is None or not uid:
        return None
    cleaned = {k: v for k, v in (updates or {}).items() if k in _EDITABLE_FIELDS}
    if not cleaned:
        return get_profile(uid)
    ensure_profile(uid)
    cleaned["updated_at"] = datetime.now()
    with sys_engine.connect() as conn:
        conn.execute(
            update(user_profile).where(user_profile.c.uid == uid).values(**cleaned)
        )
        conn.commit()
    return get_profile(uid)


def upsert_profile(uid, values=None):
    """Idempotent create-or-update, used by the admin aggregation path."""
    if sys_engine is None or not uid:
        return None
    ensure_profile(uid)
    return update_profile(uid, values or {}) if values else get_profile(uid)


def delete_profile(uid):
    if sys_engine is None or not uid:
        return False
    with sys_engine.connect() as conn:
        conn.execute(delete(user_profile).where(user_profile.c.uid == uid))
        conn.commit()
    return True
