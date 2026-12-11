import json
from datetime import datetime, timedelta

from sqlalchemy import (
    Table, Column, Integer, String, DateTime, MetaData, insert, select, func, case
)
from sqlalchemy.dialects.mysql import LONGTEXT

from config.get_config import config_data
from data_access.sys_db_conn import sys_engine
from utils.db_schema import ensure_column
from utils.request_context import get_current_uid


metadata = MetaData()

llm_log = Table(
    "llm_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("session_id", String(255), comment="会话ID（可能为空）"),
    Column("uid", String(36), index=True, comment="所属用户uid(游客/旧数据为NULL)"),
    Column("input", LONGTEXT, comment="输入消息(JSON字符串，已去除图片base64)"),
    Column("output", LONGTEXT, comment="输出文本"),
    Column("prompt_tokens", Integer, comment="prompt token数"),
    Column("completion_tokens", Integer, comment="completion token数"),
    Column("total_tokens", Integer, comment="总token数"),
    Column("reasoning_tokens", Integer, comment="reasoning token数"),
    Column("first_token_ms", Integer, comment="首字符响应延迟(ms)，非流式为NULL"),
    Column("duration_ms", Integer, comment="本次调用总耗时(ms)"),
    Column("created_at", DateTime, index=True, comment="记录时间"),
)

# Index on created_at (auto name "ix_llm_log_created_at") so the sliding-window
# token sum for the TPH limit does not full-scan this large LONGTEXT table.
_CREATED_AT_INDEX = "ix_llm_log_created_at"

# Sliding window length for the token-per-hour limit.
TPH_WINDOW_MINUTES = 60


def create_llm_log_table():
    if sys_engine is None:
        return
    metadata.create_all(sys_engine)
    ensure_column(sys_engine, "llm_log", "uid", "VARCHAR(36) COMMENT 'owner uid' AFTER session_id")
    _ensure_created_at_index()


def _ensure_created_at_index():
    """Add the created_at index to an already-existing llm_log table.

    ``metadata.create_all`` only creates the index on a fresh table; it does not
    alter a table that already exists, so deploy the index explicitly. Idempotent.
    """
    import pymysql
    url = sys_engine.url
    try:
        conn = pymysql.connect(
            host=url.host, port=url.port, user=url.username,
            password=url.password, database=url.database
        )
        cursor = conn.cursor()
        cursor.execute(f"SHOW INDEX FROM llm_log WHERE Key_name = '{_CREATED_AT_INDEX}'")
        if cursor.fetchone() is None:
            cursor.execute(f"ALTER TABLE llm_log ADD INDEX {_CREATED_AT_INDEX} (created_at)")
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[WARNING] Failed to ensure index on llm_log.created_at: {e}")


def get_session_token_totals(session_ids):
    """Return {session_id: {"prompt_tokens", "completion_tokens", "total_tokens"}}.

    Aggregates the real LLM usage recorded per call in ``llm_log`` for the given
    sessions, used to show accurate token counts in the History page instead of
    the character-length estimate stored in ``observe_session_log.total_tokens``.
    Best-effort: returns ``{}`` when the table/engine is unavailable.
    """
    session_ids = [s for s in (session_ids or []) if s]
    if sys_engine is None or not session_ids:
        return {}
    try:
        with sys_engine.connect() as conn:
            result = conn.execute(
                select(
                    llm_log.c.session_id,
                    func.coalesce(func.sum(llm_log.c.prompt_tokens), 0).label("prompt_tokens"),
                    func.coalesce(func.sum(llm_log.c.completion_tokens), 0).label("completion_tokens"),
                    func.coalesce(func.sum(llm_log.c.total_tokens), 0).label("total_tokens"),
                )
                .where(llm_log.c.session_id.in_(session_ids))
                .group_by(llm_log.c.session_id)
            ).fetchall()
        return {
            row.session_id: {
                "prompt_tokens": int(row.prompt_tokens or 0),
                "completion_tokens": int(row.completion_tokens or 0),
                "total_tokens": int(row.total_tokens or 0),
            }
            for row in result
        }
    except Exception as e:
        print(f"统计会话token用量失败: {e}")
        return {}


# Rolling window (hours) for the per-user "recent usage" figure shown in the
# admin user list and on the profile page.
USAGE_WINDOW_HOURS = 24


def _usage_window_start(now=None):
    """Return the start of the rolling usage window (``USAGE_WINDOW_HOURS`` ago).

    Rows are written with ``datetime.now()`` (server local time), so the window
    is computed from the same local clock. This is a true sliding window: it
    does not reset at midnight.
    """
    now = now or datetime.now()
    return now - timedelta(hours=USAGE_WINDOW_HOURS)


def get_user_token_totals(uids, window_start=None):
    """Return ``{uid: {"total_tokens", "last_24h_tokens"}}`` for the given uids.

    ``total_tokens`` is the lifetime sum of every recorded LLM call owned by the
    uid; ``last_24h_tokens`` is the portion recorded in the trailing
    ``USAGE_WINDOW_HOURS`` window. Batch (one query) so the admin user list
    avoids an N+1. Best-effort: returns ``{}`` when the system database/llm_log
    is unavailable.
    """
    wanted = [u for u in dict.fromkeys(uids or []) if u]
    if sys_engine is None or not wanted:
        return {}
    since = window_start or _usage_window_start()
    try:
        with sys_engine.connect() as conn:
            result = conn.execute(
                select(
                    llm_log.c.uid,
                    func.coalesce(func.sum(llm_log.c.total_tokens), 0).label("total_tokens"),
                    func.coalesce(
                        func.sum(
                            case(
                                (llm_log.c.created_at >= since, llm_log.c.total_tokens),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("last_24h_tokens"),
                )
                .where(llm_log.c.uid.in_(wanted))
                .group_by(llm_log.c.uid)
            ).fetchall()
        return {
            row.uid: {
                "total_tokens": int(row.total_tokens or 0),
                "last_24h_tokens": int(row.last_24h_tokens or 0),
            }
            for row in result
        }
    except Exception as e:
        print(f"统计用户token用量失败: {e}")
        return {}


def get_user_token_usage(uid, window_start=None):
    """Return ``{"total_tokens", "last_24h_tokens"}`` for one uid (zeros if none)."""
    if not uid:
        return {"total_tokens": 0, "last_24h_tokens": 0}
    totals = get_user_token_totals([uid], window_start=window_start)
    return totals.get(uid) or {"total_tokens": 0, "last_24h_tokens": 0}


def get_guest_token_usage(window_start=None):
    """Return ``{"total_tokens", "last_24h_tokens"}`` for guest rows (``uid IS NULL``).

    Guests (anonymous sessions) have no uid, so this is a single combined figure
    for all anonymous usage, not a per-visitor breakdown. Used by the admin user
    list summary. Best-effort: zeros when the engine/table is unavailable.
    """
    if sys_engine is None:
        return {"total_tokens": 0, "last_24h_tokens": 0}
    since = window_start or _usage_window_start()
    try:
        with sys_engine.connect() as conn:
            row = conn.execute(
                select(
                    func.coalesce(func.sum(llm_log.c.total_tokens), 0).label("total_tokens"),
                    func.coalesce(
                        func.sum(
                            case(
                                (llm_log.c.created_at >= since, llm_log.c.total_tokens),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("last_24h_tokens"),
                )
                .where(llm_log.c.uid.is_(None))
            ).fetchone()
        return {
            "total_tokens": int(row.total_tokens or 0),
            "last_24h_tokens": int(row.last_24h_tokens or 0),
        }
    except Exception as e:
        print(f"统计游客token用量失败: {e}")
        return {"total_tokens": 0, "last_24h_tokens": 0}


def get_total_tokens_last_hour(window_minutes=TPH_WINDOW_MINUTES):
    """Sum ``total_tokens`` over the trailing sliding window (default 60 min).

    Used by the hourly token cap: the caller compares this against the configured
    limit at API entry. Fail-open: returns 0 on any error (or when the system
    database/llm_log is unavailable) so a metrics outage never blocks requests.
    """
    if sys_engine is None:
        return 0
    since = datetime.now() - timedelta(minutes=window_minutes)
    try:
        with sys_engine.connect() as conn:
            total = conn.execute(
                select(func.coalesce(func.sum(llm_log.c.total_tokens), 0)).where(
                    llm_log.c.created_at >= since
                )
            ).scalar()
        return int(total or 0)
    except Exception as e:
        print(f"查询LLM token用量失败: {e}")
        return 0


def sanitize_messages(messages):
    """Return a copy of the chat messages with image payloads removed.

    Multimodal content is a list of parts; ``image_url`` parts carry the
    base64 data URL (or a URL) and are dropped, while the accompanying ``text``
    parts (which hold the image file names) are kept. Plain string content is
    returned unchanged.
    """
    sanitized = []
    for message in messages or []:
        if not isinstance(message, dict):
            sanitized.append(message)
            continue
        content = message.get("content")
        if isinstance(content, list):
            kept = [
                part for part in content
                if not (isinstance(part, dict) and part.get("type") == "image_url")
            ]
            sanitized.append({**message, "content": kept})
        else:
            sanitized.append(message)
    return sanitized


def messages_to_json(messages):
    try:
        return json.dumps(sanitize_messages(messages), ensure_ascii=False)
    except (TypeError, ValueError):
        return ""


def _usage_value(usage, name):
    if usage is None:
        return None
    if isinstance(usage, dict):
        return usage.get(name)
    return getattr(usage, name, None)


def _extract_reasoning_tokens(usage):
    details = _usage_value(usage, "completion_tokens_details")
    if details is None:
        return None
    if isinstance(details, dict):
        return details.get("reasoning_tokens")
    return getattr(details, "reasoning_tokens", None)


def record_llm_call(session_id=None, input_json="", output="", usage=None,
                    first_token_ms=None, duration_ms=None):
    """Record one LLM call. Best-effort: never raises into the LLM path."""
    if sys_engine is None or not config_data.get("enable_llm_log", True):
        return
    try:
        with sys_engine.connect() as conn:
            conn.execute(
                insert(llm_log).values(
                    session_id=session_id or None,
                    uid=get_current_uid(),
                    input=input_json or "",
                    output=output or "",
                    prompt_tokens=_usage_value(usage, "prompt_tokens"),
                    completion_tokens=_usage_value(usage, "completion_tokens"),
                    total_tokens=_usage_value(usage, "total_tokens"),
                    reasoning_tokens=_extract_reasoning_tokens(usage),
                    first_token_ms=first_token_ms,
                    duration_ms=duration_ms,
                    created_at=datetime.now(),
                )
            )
            conn.commit()
    except Exception as e:
        print(f"记录LLM调用日志失败: {e}")
