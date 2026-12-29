import os
os.environ['MPLBACKEND'] = 'Agg'

import asyncio
import contextvars
import io
import json
import math
import mimetypes
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from urllib.parse import quote
from decimal import Decimal
from typing import List, Optional, Dict, Any
import httpx
import pandas as pd
import sqlalchemy
import uvicorn
from fastapi import Depends, FastAPI, Request, Form
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi import File, UploadFile, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse


from agent.plain_chat import get_plain_chat, get_plain_chat_stream
from agent.data_comment import get_llm_data_comment

from data_access.insert_data_from_csv import process_csv_to_database
from data_access.db_conn import engine
from utils.get_config import config_data
from utils.image_ingest import ingest_uploaded_images
from utils.column_ddl import build_column_comment_sql, build_table_comment_sql
from utils.sql_safety import quote_ident as _sql_quote_ident
from utils.auth import (
    Principal,
    allow_guest,
    auth_base_url,
    auth_enabled,
    auth_timeout,
    email_verification_status,
    is_edit_path,
    is_login_gated_path,
    require_viewer,
    require_viewer_or_guest,
    resolve_principal,
    startup_auth_check,
)
from utils.request_context import set_current_is_admin, set_current_uid

from agent.agent import stream_generate_and_execute_events, get_db
from utils.process_file import process_file_content
from agent.utils.llm_access.LLM import (
    list_model_configs,
    get_current_model_id,
    get_current_reasoning_effort,
    get_current_style,
    apply_request_selection,
    set_current_session_id,
    set_current_phase,
)
from data_access.session_log import record_session_operation, create_session_log_table
from data_access.observe_log import (
    create_observe_log_tables,
    list_sessions, reconstruct_conversation_history,
    delete_session, restore_session, get_session_owner
)
from utils.perf_log import perf_api, perf_context
from utils.sse_guard import guarded_stream
from data_access.report_log import create_report_log_table, get_generated_files, get_generated_file_counts
from data_access.llm_log import (
    create_llm_log_table,
    get_guest_token_usage,
    get_user_token_usage,
    get_session_token_totals,
)
from utils.token_limit import effective_token_limit
from data_access.web_access_log import (
    create_web_access_log_table, list_web_access_logs, get_web_access_log
)
_ENABLE_BASE_KNOWLEDGE = config_data.get('enable_base_knowledge', True)
_ENABLE_EDIT = config_data.get('enable_edit', True)
_ENABLE_LLM_TOKEN_LIMIT = config_data.get('enable_llm_token_limit', False)

if not config_data.get('enable_code_sandbox', True):
    print("[SECURITY WARNING] enable_code_sandbox is FALSE: LLM-generated code runs in the main process with no sandbox (no isolation/limits/guard).", flush=True)

# Endpoints that call the LLM, and therefore count against the token limit.
# Only these are gated; every other API is unaffected. Prefixes are
# matched so sub-paths (e.g. /api/generate-document/stream/unified/) are covered.
_LLM_ENDPOINT_PREFIXES = (
    "/api/think/stream/",
    "/api/action/stream/",
    "/api/act/stream/",
    "/api/observe/stream/",
    "/api/generate-and-execute/stream/",
    "/api/plain-chat/stream/",
    "/api/generate-document/stream/",
    "/api/generate-document/generate-yaml-outline/",
    "/upload-txt/",
)


def _is_llm_endpoint(path):
    return any(path.startswith(prefix) for prefix in _LLM_ENDPOINT_PREFIXES)


# Endpoints that persist the conversation/logs against a ``session_id``. A request
# without one used to run normally but write no history: the session and operation
# writers early-return on an empty id, while the llm_log writer still records the
# call with a NULL session_id (used for guest token accounting). Reject it up front
# instead of silently dropping the history. ``/api/generate-document/yaml-to-prompt/``
# is deliberately excluded: it only builds a prompt and never touches a session.
_SESSION_REQUIRED_PREFIXES = (
    "/api/think/stream/",
    "/api/action/stream/",
    "/api/act/stream/",
    "/api/observe/stream/",
    "/api/generate-and-execute/stream/",
    "/api/plain-chat/stream/",
    "/api/exe-sql/",
    "/api/generate-document/stream/",
    "/api/generate-document/generate-yaml-outline/",
    "/api/generate-document/finalize/",
)


def _requires_session_id(path):
    return any(path.startswith(prefix) for prefix in _SESSION_REQUIRED_PREFIXES)


# JSON POST endpoints that define their OWN request body instead of the {meta,
# data} envelope. The doc-workspace save handler accepts a plain
# ``{"content": "..."}`` body (or the already-unwrapped ``{"data": {...}}`` form),
# so these paths are exempt from envelope unwrapping: a direct API caller that
# follows the handler's contract is not rejected with 400 ``envelope_required``.
_RAW_JSON_BODY_PREFIXES = (
    "/api/doc-workspace/save/",
)


def _is_raw_json_body(path):
    return any(path.startswith(prefix) for prefix in _RAW_JSON_BODY_PREFIXES)


# Requests under /auth/ are transparently reverse-proxied to the standalone
# authserver (see the ``proxy_auth`` route below). The SPA never talks to the
# auth service directly: it only ever reaches this backend, and the backend
# forwards /auth/* (login / register / refresh / logout / me / change-password /
# jwks) to authserver. These requests carry the authserver's own plain-JSON
# bodies, so they must bypass the {meta, data} envelope rewrite below, exactly
# like ``_RAW_JSON_BODY_PREFIXES``.
_AUTH_PROXY_PREFIX = "/auth/"


def _is_auth_proxy_path(path):
    return path.startswith(_AUTH_PROXY_PREFIX)


def _require_edit_enabled():
    if not _ENABLE_EDIT:
        raise HTTPException(status_code=403, detail="Editing is disabled by configuration")


def _quote_ident(name):
    """Quote a MySQL identifier with backticks, doubling embedded backticks.

    Only use on identifiers that have already been validated against the real
    schema (see ``_require_table``); the doubling then guarantees the name
    cannot break out of the identifier quoting. Delegates to the shared
    ``utils.sql_safety.quote_ident`` and maps its ``ValueError`` to HTTP 400 so
    the endpoint behaviour is unchanged.
    """
    try:
        return _sql_quote_ident(name)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid SQL identifier")


def _require_table(inspector, table_name):
    """Return ``table_name`` only when it names a real table (whitelist)."""
    if not isinstance(table_name, str) or table_name not in inspector.get_table_names():
        raise HTTPException(status_code=404, detail=f"Table '{table_name}' not found")
    return table_name


def _content_disposition(filename):
    """Build a header-safe ``Content-Disposition`` value for a download.

    ``filename`` may be derived from a database identifier, so any character
    that could break the header (``"`` / CR / LF / backslash / non-ASCII) is
    stripped from the legacy quoted ASCII fallback and percent-encoded in the
    RFC 5987 ``filename*`` parameter. This prevents header injection while
    still conveying the real (possibly non-ASCII) name to capable clients.
    """
    name = str(filename)
    ascii_fallback = re.sub(r'[^A-Za-z0-9._-]', '_', name).strip('_') or "download"
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


from data_access.base_knowledge_db import create_base_knowledge_table
from data_access.db_query_guide_db import create_db_query_guide_table
from data_access.guide_db import create_guide_table
from data_access.brief_info_db import create_brief_info_table, init_brief_info
from data_access.user_profile_db import create_user_profile_table

create_session_log_table()
create_observe_log_tables()
create_report_log_table()
create_llm_log_table()
create_web_access_log_table()
create_db_query_guide_table()
create_brief_info_table()
create_user_profile_table()
init_brief_info()
if _ENABLE_BASE_KNOWLEDGE:
    create_base_knowledge_table()
    create_guide_table()

# Probe the authserver once at startup when auth is enabled. With allow_guest
# (default) an unreachable authserver is logged as [ERROR] and startup continues
# so guest chat still works; with allow_guest=false it aborts, since the whole
# app needs a valid token. Without this, a missing/unreachable authserver
# surfaced only as silent 401s later (see utils.auth.startup_auth_check).
startup_auth_check()


app = FastAPI()


def _apply_meta(meta):
    if not isinstance(meta, dict):
        return
    apply_request_selection(
        meta.get("model"),
        meta.get("reasoning_effort"),
        meta.get("style"),
        meta.get("use_images"),
    )


def _apply_meta_json(raw):
    if not raw:
        return
    try:
        _apply_meta(json.loads(raw))
    except (TypeError, ValueError):
        pass


def _phase_from_path(path):
    """Return the LLM phase for an API path: '/api/<phase>/...' -> '<phase>'.

    Used to expose the current phase to the image downsampling policy
    (``image_downsample``), which distinguishes the observe phase from the rest.
    Unknown/non-API paths yield an empty string, treated as "not observe".
    """
    parts = [p for p in (path or "").split("/") if p]
    if len(parts) >= 2 and parts[0] == "api":
        return parts[1]
    return ""


def _json_scalar(value):
    """Coerce a DataFrame cell into a type json.dumps(allow_nan=False) accepts.

    Starlette's JSONResponse uses plain ``json.dumps`` without a ``default``
    hook and with ``allow_nan=False``, so numpy scalars, datetimes, NaN/NaT and
    pandas NA all raise. Normalize them to native Python values (dates become
    ISO strings, missing/non-finite values become None).
    """
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (list, tuple, dict)):
        return value
    # numpy scalars (np.int64/np.float64/np.bool_/np.datetime64 ...) -> python natives
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            pass
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (str, int, float, bool)):
        return value
    # Last-resort guard so an unexpected cell type can never raise on serialization.
    return str(value)


def _dataframe_to_records(df):
    """Convert a DataFrame to a JSON-serializable list of records."""
    if not isinstance(df, pd.DataFrame):
        return df
    return [
        {k: _json_scalar(v) for k, v in record.items()}
        for record in df.to_dict(orient="records")
    ]


@app.middleware("http")
async def unified_request_envelope(request: Request, call_next):
    """解析 {meta, data} 信封（JSON POST/PUT/PATCH 必填）。

    携带信封的请求（``{"meta": {...}, "data": ...}``）会被解包：meta 用于本次
    LLM 调用（模型/Depth/Style/图片），data 作为新主体转发给原接口。

    信封是 JSON 请求体的强制格式：缺少 ``meta``(对象) 或 ``data`` 字段的 JSON
    POST/PUT/PATCH 请求一律返回 400 ``envelope_required``，不再兼容旧的普通
    JSON 主体。这样图片摄取（``ingest_uploaded_images``）、模型选择与请求体
    校验对所有调用方行为一致：不会再出现"普通 JSON 带 uploaded 图片被静默跳过、
    原始 base64 直接入库"的情况。

    非 JSON 请求不受影响：GET/DELETE 无请求体；multipart 上传的模型选项仍通过
    ``meta`` 表单字段传入（目前仅 /upload-txt/ 读取）。
    """
    # Expose the request's LLM phase (from its path) to the image downsampling
    # policy; must be set before call_next so it propagates to the endpoint's
    # (streaming) LLM calls, like the model/Depth/Style selection above.
    set_current_phase(_phase_from_path(request.url.path))
    # Record the REAL caller's uid for downstream writes (session / observe /
    # report / llm / web-access logs). Anonymous/guest requests get None. An admin
    # who reopens another user's session is stamped as the admin; the session row
    # keeps its own owner separately (its uid column is never rewritten). The
    # principal is resolved once (cached on request.state by the auth middleware
    # that runs first) and in a threadpool so a JWKS cache miss cannot block the
    # event loop.
    _principal = await run_in_threadpool(resolve_principal, request, False)
    set_current_uid(_principal.uid if _principal else None)
    # Actual caller identity for attribution: token usage (llm_log) and
    # operation/web-access/report logs are stamped with the REAL caller, never the
    # resumed session's owner. Admin-ness is exposed so the session writers may
    # let an admin continue another user's conversation (the session row's uid is
    # never rewritten, so the session stays attributed to its original owner).
    set_current_is_admin(_principal.is_admin if _principal else False)
    content_type = request.headers.get("content-type", "").lower()
    if (
        request.method in ("POST", "PUT", "PATCH")
        and content_type.startswith("application/json")
        and not _is_raw_json_body(request.url.path)
        and not _is_auth_proxy_path(request.url.path)
    ):
        body = await request.body()
        try:
            payload = json.loads(body) if body else None
        except (TypeError, ValueError):
            payload = None
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("meta"), dict)
            or "data" not in payload
        ):
            return JSONResponse(
                status_code=400,
                content={
                    "error": (
                        "A {meta, data} request envelope is required for JSON "
                        "POST/PUT/PATCH requests."
                    ),
                    "code": "envelope_required",
                    "hint": (
                        'Wrap the body as {"meta": {...}, "data": {...}}. Model '
                        "options (model/reasoning_effort/style/use_images) go in "
                        "meta; the endpoint arguments go in data."
                    ),
                },
            )
        _apply_meta(payload["meta"])
        data = payload["data"]
        if isinstance(data, dict):
            _resume_session_id = data.get("session_id")
            # These endpoints persist against session_id, so a missing/blank id
            # would let the chat run but silently write nothing. Reject it here,
            # matching the envelope_required 400, so the caller is not misled.
            if _requires_session_id(request.url.path) and not (
                isinstance(_resume_session_id, str) and _resume_session_id.strip()
            ):
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": "session_id is required for this endpoint",
                        "code": "session_id_required",
                    },
                )
            set_current_session_id(_resume_session_id)
            # NOTE: the caller's uid is intentionally NOT rewritten to the resumed
            # session's owner. Token usage (llm_log) and audit logs follow the
            # actual caller; the session row keeps its original owner because its
            # uid column is never rewritten. Admins may continue another user's
            # session via the admin allowance in observe_log._owner_matches.
        if isinstance(data, dict) and isinstance(data.get("conversation_history"), list):
            data["conversation_history"] = ingest_uploaded_images(data["conversation_history"])
        inner = json.dumps(data, ensure_ascii=False).encode("utf-8")
        request._body = inner
        headers = [
            (k, v) for k, v in request.scope["headers"]
            if k.lower() != b"content-length"
        ]
        headers.append((b"content-length", str(len(inner)).encode()))
        request.scope["headers"] = headers
        # ``request.headers`` was read at the top of this middleware, which
        # cached a ``Headers`` built from the *old* scope. Rebuild it so the
        # rewritten content-length is visible downstream, and drop any cached
        # parsed JSON so the new body is re-parsed.
        request._headers = Headers(scope=request.scope)
        if hasattr(request, "_json"):
            del request._json
    return await call_next(request)


@app.middleware("http")
async def limit_multipart_upload_size(request: Request, call_next):
    """Reject oversized multipart uploads before the body is parsed.

    Starlette's multipart parser spools uploads to disk, so a very large body is
    a DoS vector even though each handler also caps its own read. When the client
    provides a Content-Length, fail fast with HTTP 413 above the configured cap.
    """
    if request.method in ("POST", "PUT", "PATCH"):
        content_type = request.headers.get("content-type", "").lower()
        if content_type.startswith("multipart/form-data"):
            content_length = request.headers.get("content-length")
            if content_length is not None:
                try:
                    too_large = int(content_length) > MAX_MULTIPART_BYTES
                except (TypeError, ValueError):
                    too_large = False
                if too_large:
                    return JSONResponse(
                        status_code=413,
                        content={
                            "error": "Uploaded file exceeds the maximum allowed "
                            f"size of {MAX_MULTIPART_BYTES // (1024 * 1024)} MB"
                        },
                    )
    return await call_next(request)


@app.middleware("http")
async def enforce_llm_token_limit(request: Request, call_next):
    """Reject LLM endpoints once the caller's rolling-24h token budget is used up.

    The check runs ONCE per API request, before any work is done. A logged-in
    caller is measured against their effective limit (their own
    ``user_profile.token_limit`` when set, else ``llm_token_limit_default``); a
    guest against ``llm_token_limit_guest`` (the COMBINED guest usage, since
    guests share uid=NULL). The usage value is that caller's
    ``llm_log.total_tokens`` over the trailing 24 hours. Internal LLM calls of the
    same request (multiple calls, retries) still count toward the total but are
    never re-checked. Only endpoints that call the LLM are gated; non-LLM
    endpoints, and all requests when the feature is off, the limit is 0
    (unlimited), or ``enable_llm_log`` is false, pass through untouched.
    """
    if (
        _ENABLE_LLM_TOKEN_LIMIT
        and config_data.get("enable_llm_log", True)
        and request.method == "POST"
        and _is_llm_endpoint(request.url.path)
    ):
        principal = await run_in_threadpool(resolve_principal, request, False)
        uid = principal.uid if principal else None
        limit = await run_in_threadpool(effective_token_limit, uid)
        if limit > 0:
            if uid is None:
                used = (await run_in_threadpool(get_guest_token_usage)).get(
                    "last_24h_tokens", 0
                )
            else:
                used = (await run_in_threadpool(get_user_token_usage, uid)).get(
                    "last_24h_tokens", 0
                )
            if used >= limit:
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": (
                            "LLM token limit reached "
                            f"({used}/{limit} tokens in the last 24 hours). "
                            "Please try again later."
                        ),
                        "code": "llm_token_limit",
                    },
                )
    return await call_next(request)


@app.middleware("http")
async def enforce_auth_policy(request: Request, call_next):
    """Apply the authentication / authorization policy.

    - Edit-class interfaces always require ``role == admin`` (and a valid token).
    - When ``allow_guest`` is false, every chat/query/upload API also requires a
      login (guests are rejected with 401). ``/api/config`` and ``/api/models/``
      stay public so the SPA can boot and redirect to the login screen.
    - When auth is disabled entirely, the middleware is a no-op (legacy behavior).

    The admin branch uses the revocation check (``token_version``/``status``) so a
    disabled admin loses access within the cached TTL rather than at token expiry.
    """
    if auth_enabled():
        path = request.url.path
        # Resolve (and cache on request.state) the principal once. The edit path
        # needs the revocation check; the login gate does not. The envelope
        # middleware that runs next reuses this cached result instead of
        # verifying the token a second time.
        edit_path = is_edit_path(path)
        principal = await run_in_threadpool(resolve_principal, request, edit_path)
        if edit_path:
            if principal is None:
                return JSONResponse(
                    status_code=401,
                    content={"error": "Authentication required", "code": "unauthorized"},
                )
            if not principal.is_admin:
                return JSONResponse(
                    status_code=403,
                    content={"error": "Admin privilege required", "code": "forbidden"},
                )
        elif not allow_guest() and is_login_gated_path(path):
            if principal is None:
                return JSONResponse(
                    status_code=401,
                    content={"error": "Login required", "code": "login_required"},
                )
    return await call_next(request)


import logging
import traceback

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logging.error(f"Unhandled exception: {exc}\n{traceback.format_exc()}")
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error", "detail": str(exc)}
    )

# 创建线程池，处理同步任务（DB 查询 / 文件解析 / 文档导出 / 工具调用）。
# 这些任务以 I/O 等待为主，原值 10 在高并发下会被长查询占满并阻塞其他请求，
# 因此放大到 32；可通过此常量按机器规格调整。
executor = ThreadPoolExecutor(max_workers=32)


def _run_in_llm_context(func, *args):
    """把请求上下文（模型/Depth/Style）带入线程池中的 LLM 调用。

    必须在事件循环中调用：``contextvars.copy_context()`` 只会在事件循环任务里
    快照到本次请求的上下文；若在 executor 线程内调用，拷贝到的是该线程的空上
    下文，请求级模型/Depth/Style 选择会丢失。此函数返回一个无参可调用对象，
    在 worker 线程中通过 ``ctx.run`` 进入快照上下文执行 ``func``。
    """
    ctx = contextvars.copy_context()
    return lambda: ctx.run(func, *args)


# Upload size caps (bytes). ``UploadFile.read()`` materializes the whole body in
# memory, so every upload endpoint reads through ``_read_upload_limited``, which
# stops at the cap and rejects larger requests with HTTP 413.
MAX_CSV_UPLOAD_BYTES = 50 * 1024 * 1024      # /upload-csv/
MAX_DOC_UPLOAD_BYTES = 20 * 1024 * 1024      # /upload-txt/
MAX_COMMENT_CSV_BYTES = 5 * 1024 * 1024      # comment CSV import
# Highest per-endpoint cap; used as an early Content-Length guard so oversized
# multipart bodies are rejected before the parser spools them to disk.
MAX_MULTIPART_BYTES = max(
    MAX_CSV_UPLOAD_BYTES, MAX_DOC_UPLOAD_BYTES, MAX_COMMENT_CSV_BYTES
)


async def _read_upload_limited(file: UploadFile, max_bytes: int) -> bytes:
    """Read an UploadFile in bounded chunks, rejecting bodies over ``max_bytes``.

    A single ``await file.read()`` materializes the entire upload in memory, so
    an oversized file could exhaust memory. This reads at most ``max_bytes + 1``
    bytes across fixed-size chunks and raises HTTP 413 as soon as the cap is
    exceeded.
    """
    chunk_size = 1024 * 1024  # 1 MiB
    buffer = bytearray()
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=(
                    "Uploaded file exceeds the maximum allowed size of "
                    f"{max_bytes // (1024 * 1024)} MB"
                ),
            )
    return bytes(buffer)


STATIC_FOLDER = "tmp_imgs"
STATIC_PATH = f"/{STATIC_FOLDER}"
STATIC_DIR = os.path.realpath(STATIC_FOLDER)


@app.get(f"/{STATIC_FOLDER}/{{filename}}")
def read_static_file(request: Request, filename: str, download: str = None):
    safe_name = os.path.basename(filename.replace("\\", "/"))
    filepath = os.path.realpath(os.path.join(STATIC_FOLDER, safe_name))
    if not filepath.startswith(STATIC_DIR + os.sep) or not os.path.isfile(filepath):
        return JSONResponse(status_code=404, content={"error": "File not found"})
    content_type, _ = mimetypes.guess_type(filepath)
    if content_type is None:
        content_type = "application/octet-stream"
    headers = {}
    if download is not None:
        headers["Content-Disposition"] = _content_disposition(safe_name)
    with open(filepath, "rb") as file:
        file_content = file.read()
    return Response(content=file_content, media_type=content_type, headers=headers)


# --------------------------------------------------------------------------
# /auth/* transparent proxy -> authserver
# --------------------------------------------------------------------------
# The authserver is never exposed to the browser: the SPA's /auth/* calls land
# here and are forwarded verbatim to auth.base_url (its own host/port from
# config.yaml; the Docker backend image rewrites the loopback host to
# host.docker.internal at build time). The response is passed through with its
# original status code and body, so the frontend auth module (which reads the
# raw status and ``detail``) keeps working unchanged.
#
# Hop-by-hop / body-framing headers are dropped (httpx already decodes the
# body), and X-Forwarded-For is forwarded UNCHANGED: the trusted edge (front.py
# / the Docker nginx) appends the real client address, and authserver keys its
# registration throttle on the RIGHT-most XFF entry, so this proxy must NOT
# append its own peer (that would collapse every client onto the edge proxy's
# address).
_AUTH_PROXY_HOP_HEADERS = {
    "host", "connection", "keep-alive", "proxy-authenticate",
    "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade",
    "content-encoding", "content-length",
}


@app.api_route(
    "/auth/{auth_path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"],
)
async def proxy_auth(auth_path: str, request: Request):
    base_url = auth_base_url()
    if not base_url:
        return JSONResponse(
            status_code=503,
            content={"error": "Auth service is not configured"},
        )
    target = f"{base_url.rstrip('/')}/auth/{auth_path}"
    query = request.url.query
    if query:
        target = f"{target}?{query}"
    headers = {
        k: v for k, v in request.headers.items()
        if k.lower() not in _AUTH_PROXY_HOP_HEADERS
    }
    body = await request.body()
    try:
        async with httpx.AsyncClient(
            timeout=auth_timeout(), follow_redirects=False
        ) as client:
            resp = await client.request(
                request.method, target, headers=headers, content=body
            )
    except httpx.HTTPError:
        return JSONResponse(
            status_code=502,
            content={"error": "Auth service unreachable"},
        )
    out_headers = {
        k: v for k, v in resp.headers.items()
        if k.lower() not in _AUTH_PROXY_HOP_HEADERS
    }
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        headers=out_headers,
    )


class AgentInput(BaseModel):
    question: str
    tables: Optional[List[str]] = None
    session_id: Optional[str] = None
    selected_fields: Optional[Dict[str, Any]] = None
    selected_functions: Optional[List[str]] = None


class ReviewInput(BaseModel):
    question: str
    ans: str
    code: str
    session_id: Optional[str] = None

# print(get_db())


@app.get("/api/config")
async def get_config(request: Request):
    # ``enable_edit`` is the EFFECTIVE value for the caller.
    #   - auth ON : deployment toggle AND an admin principal. Anonymous/non-admin
    #               callers see false so the frontend hides edit navigation.
    #   - auth OFF: revert to the original behavior — edit is governed only by
    #               the ``enable_edit`` deployment toggle (everyone is a guest).
    # Resolve the principal WITH the revocation check so a disabled/demoted
    # admin stops being reflected as is_admin (and stops seeing enable_edit)
    # within the cached TTL, instead of keeping the edit navigation until the
    # access token expires. This reuses the middleware-cached principal and
    # upgrades it in place; it runs in a threadpool so a JWKS/token-state cache
    # miss cannot block the event loop.
    principal = await run_in_threadpool(resolve_principal, request, True)
    is_admin = bool(principal and principal.is_admin)
    # Email-verification capability comes from the authserver (single source of
    # truth): the backend fetches it over HTTP and relays it so the SPA knows
    # whether to render the registration verification-code UI. Fail-safe OFF.
    email_verification = await run_in_threadpool(email_verification_status)
    if auth_enabled():
        effective_edit = _ENABLE_EDIT and is_admin
        role = principal.role if principal else "anonymous"
    else:
        effective_edit = _ENABLE_EDIT
        role = "guest"
    return JSONResponse(content={
        "enable_mcp": config_data.get("enable_mcp", True),
        "enable_base_knowledge": config_data.get("enable_base_knowledge", True),
        "enable_web_search": config_data.get("enable_web_search", True),
        "enable_fetch_url": config_data.get("enable_fetch_url", True),
        "enable_target_knowledge": config_data.get("enable_target_knowledge", False),
        "enable_edit": effective_edit,
        "enable_auth": auth_enabled(),
        "allow_guest": allow_guest(),
        "email_verification": email_verification,
        "role": role,
        "is_admin": is_admin,
        "username": principal.username if principal else "",
        "models": list_model_configs(),
        "current_model": get_current_model_id(),
        "current_reasoning_effort": get_current_reasoning_effort(),
        "current_style": get_current_style(),
        "max_steps": config_data.get("max_steps", 0),
    })


@app.get("/api/models/")
async def get_models():
    return JSONResponse(content={
        "models": list_model_configs(),
        "current_model": get_current_model_id(),
        "current_reasoning_effort": get_current_reasoning_effort(),
        "current_style": get_current_style(),
    })


def _history_owner(principal: Principal):
    """Session ownership filter for *list* queries: None for admin (all); else the
    caller's uid.

    Used only by the login-only list/detail/mutation endpoints (they depend on
    ``require_viewer``), which reject guests with 401 while authentication is on.
    When ``enable_auth`` is false the synthetic guest principal has ``uid=None``,
    which also means "no owner filter" (every uid-less session is visible),
    matching the legacy single-user behaviour.

    The by-id read endpoints do NOT use this helper; they use
    ``require_viewer_or_guest`` plus ``_can_read_session`` so a guest that knows a
    session id can open a guest (uid-less) session without being able to read a
    logged-in user's conversation.
    """
    return None if principal.is_admin else principal.uid


def _can_read_session(principal: Principal, session_uid) -> bool:
    """Whether ``principal`` may read a single session owned by ``session_uid``.

    - admin: any session;
    - logged-in user: only their own (uid match);
    - guest (``uid`` is None): only guest-owned sessions (``uid IS NULL``), so a
      guest cannot read a logged-in user's conversation even if they obtain its
      ``session_id``. Guests have no way to enumerate ids: the list endpoints
      stay login-only.
    """
    if principal.is_admin:
        return True
    if principal.uid is None:
        return session_uid is None
    return session_uid == principal.uid


@app.get("/api/sessions/")
def get_sessions(request: Request, limit: int = 50, include_deleted: bool = False,
                 principal: Principal = Depends(require_viewer)):
    # Effective visibility is per role:
    #   - admin: every session across all owners; soft-deleted sessions are
    #            included only when the caller asks (``include_deleted``);
    #   - user : only their OWN sessions, and never soft-deleted ones.
    if principal.is_admin:
        sessions = list_sessions(limit, include_deleted=include_deleted, owner_uid=None)
    else:
        sessions = list_sessions(limit, include_deleted=False, owner_uid=principal.uid)
    session_ids = [s.get("session_id") for s in sessions]
    counts = get_generated_file_counts(session_ids)
    token_totals = get_session_token_totals(session_ids)
    for s in sessions:
        sid = s.get("session_id")
        s["generated_file_count"] = counts.get(sid, 0)
        # Real LLM usage aggregated from llm_log.
        usage = token_totals.get(sid) or {}
        s["prompt_tokens"] = usage.get("prompt_tokens", 0)
        s["completion_tokens"] = usage.get("completion_tokens", 0)
        s["total_tokens"] = usage.get("total_tokens", 0)
    return JSONResponse(content={"sessions": sessions})


@app.get("/api/web-access-logs/")
def get_web_access_logs(request: Request, limit: int = 100,
                        access_type: str = "", session_id: str = "",
                        principal: Principal = Depends(require_viewer)):
    logs = list_web_access_logs(
        limit,
        access_type=access_type or None,
        session_id=session_id or None,
        owner_uid=_history_owner(principal),
    )
    return JSONResponse(content={"logs": logs})


@app.get("/api/web-access-log/{log_id}")
def get_web_access_log_detail(log_id: int,
                              principal: Principal = Depends(require_viewer)):
    log = get_web_access_log(log_id, owner_uid=_history_owner(principal))
    if log is None:
        raise HTTPException(status_code=404, detail="Web access log not found")
    return JSONResponse(content={"log": log})


@app.get("/api/db-overview/")
async def get_db_overview(request: Request):
    _require_edit_enabled()
    def _get_overview():
        import pandas as pd
        from sqlalchemy import text, inspect
        from sqlalchemy.exc import SQLAlchemyError
        inspector = inspect(engine)
        table_names = inspector.get_table_names()
        tables = []
        for table_name in table_names:
            try:
                table_comment = inspector.get_table_comment(table_name)
                columns = inspector.get_columns(table_name)
                cols = []
                for col in columns:
                    cols.append({"name": col["name"], "comment": col.get("comment", "") or ""})
                rows = []
                try:
                    with engine.connect() as conn:
                        df = pd.read_sql(text(f"SELECT * FROM {_quote_ident(table_name)} LIMIT 5"), conn)
                        for _, row in df.iterrows():
                            rows.append({k: str(v) if v is not None else "" for k, v in row.items()})
                except Exception:
                    pass
                tables.append({
                    "name": table_name,
                    "comment": (table_comment or {}).get("text", "") or "",
                    "columns": cols,
                    "rows": rows,
                })
            except SQLAlchemyError as e:
                tables.append({
                    "name": table_name,
                    "comment": "",
                    "columns": [],
                    "rows": [],
                })
        return {"tables": tables}
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(executor, _get_overview)
    return JSONResponse(content=result)


class CommentUpdate(BaseModel):
    comment: str


@app.delete("/api/table/{table_name}")
async def drop_table(table_name: str):
    _require_edit_enabled()
    def _drop():
        from sqlalchemy import inspect, text
        inspector = inspect(engine)
        safe_table = _require_table(inspector, table_name)
        with engine.connect() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {_quote_ident(safe_table)}"))
            conn.commit()
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(executor, _drop)
    return {"deleted": True, "table": table_name}


@app.get("/api/table-names/")
async def list_table_names():
    def _list():
        from sqlalchemy import inspect
        inspector = inspect(engine)
        return inspector.get_table_names()
    loop = asyncio.get_event_loop()
    names = await loop.run_in_executor(executor, _list)
    return {"tables": names}


@app.get("/api/table/{table_name}/export-data-csv")
async def export_table_data_csv(table_name: str):
    _require_edit_enabled()
    def _export():
        from sqlalchemy import inspect, text
        inspector = inspect(engine)
        safe_table = _require_table(inspector, table_name)
        df = pd.read_sql(text(f"SELECT * FROM {_quote_ident(safe_table)}"), engine)
        buf = io.BytesIO()
        df.to_csv(buf, index=False, encoding="utf-8-sig")
        buf.seek(0)
        return buf.getvalue()
    loop = asyncio.get_event_loop()
    csv_bytes = await loop.run_in_executor(executor, _export)
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": _content_disposition(f"{table_name}_data.csv")}
    )


@app.get("/api/comment-manage/")
async def get_comment_manage():
    _require_edit_enabled()
    def _get():
        from sqlalchemy import inspect, text
        from sqlalchemy.exc import SQLAlchemyError
        from sqlalchemy.types import TypeEngine
        inspector = inspect(engine)
        table_names = inspector.get_table_names()
        tables = []
        for table_name in table_names:
            try:
                table_comment = inspector.get_table_comment(table_name)
                columns = inspector.get_columns(table_name)
                cols = []
                for col in columns:
                    col_type = col["type"]
                    if isinstance(col_type, TypeEngine):
                        col_type_str = str(col_type)
                    else:
                        col_type_str = str(col_type)
                    nullable = col.get("nullable", True)
                    default = col.get("default")
                    cols.append({
                        "name": col["name"],
                        "type": col_type_str,
                        "nullable": nullable,
                        "default": str(default) if default is not None else None,
                        "comment": col.get("comment", "") or "",
                    })
                tables.append({
                    "name": table_name,
                    "comment": (table_comment or {}).get("text", "") or "",
                    "columns": cols,
                })
            except SQLAlchemyError as e:
                tables.append({"name": table_name, "comment": "", "columns": []})
        return {"tables": tables}
    loop = asyncio.get_event_loop()
    return JSONResponse(content=await loop.run_in_executor(executor, _get))


@app.get("/api/comment-manage/{table_name}/export-csv")
async def export_comments_csv(table_name: str):
    _require_edit_enabled()
    def _export():
        from sqlalchemy import inspect
        from sqlalchemy.exc import SQLAlchemyError
        inspector = inspect(engine)
        safe_table = _require_table(inspector, table_name)
        table_comment = inspector.get_table_comment(safe_table)
        table_comment_text = (table_comment or {}).get("text", "") or ""
        columns = inspector.get_columns(safe_table)
        rows = []
        rows.append({"column_name": "__table_comment__", "comment": table_comment_text})
        for col in columns:
            rows.append({"column_name": col["name"], "comment": col.get("comment", "") or ""})
        df = pd.DataFrame(rows)
        buf = io.BytesIO()
        df.to_csv(buf, index=False, encoding="utf-8-sig")
        buf.seek(0)
        return buf.getvalue()
    loop = asyncio.get_event_loop()
    csv_bytes = await loop.run_in_executor(executor, _export)
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": _content_disposition(f"{table_name}_comments.csv")}
    )


@app.post("/api/comment-manage/{table_name}/import-csv")
async def import_comments_csv(table_name: str, file: UploadFile = File(...)):
    _require_edit_enabled()
    if not file.filename or not file.filename.lower().endswith('.csv'):
        raise HTTPException(status_code=400, detail="Only CSV files are supported")
    content = await _read_upload_limited(file, MAX_COMMENT_CSV_BYTES)
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    def _import(bytes_content):
        from sqlalchemy import inspect
        from sqlalchemy.exc import SQLAlchemyError
        try:
            inspector = inspect(engine)
            if table_name not in inspector.get_table_names():
                return {"success": False, "error": f"Table '{table_name}' not found"}
            df = pd.read_csv(io.BytesIO(bytes_content))
            if "column_name" not in df.columns or "comment" not in df.columns:
                return {"success": False, "error": "CSV must contain 'column_name' and 'comment' columns"}
            columns_info = {c["name"]: c for c in inspector.get_columns(table_name)}
            errors = []
            for i, row in df.iterrows():
                line_no = i + 2
                col_name = str(row["column_name"]).strip()
                if not col_name:
                    continue
                if col_name not in columns_info and col_name != "__table_comment__":
                    errors.append(f"Row {line_no}: Unknown column '{col_name}'")
            if errors:
                return {"success": False, "error": f"Validation failed:\n" + "\n".join(errors)}
            with engine.connect() as conn:
                for i, row in df.iterrows():
                    col_name = str(row["column_name"]).strip()
                    comment = str(row["comment"]) if pd.notna(row.get("comment")) else ""
                    if not col_name:
                        continue
                    if col_name == "__table_comment__":
                        conn.exec_driver_sql(build_table_comment_sql(conn, table_name, comment))
                    elif col_name in columns_info:
                        conn.exec_driver_sql(build_column_comment_sql(conn, table_name, col_name, comment))
                conn.commit()
            return {
                "success": True,
                "table_comment_updated": True,
                "columns_updated": len(df) - (1 if "__table_comment__" in df["column_name"].values else 0)
            }
        except Exception as e:
            return {"success": False, "error": f"Import failed. The DB reports: {str(e)}"}
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(executor, _import, content)
    return JSONResponse(content=result)


@app.put("/api/comment-manage/{table_name}/table-comment")
async def update_table_comment(table_name: str, entry: CommentUpdate):
    _require_edit_enabled()
    def _update():
        from sqlalchemy import inspect
        inspector = inspect(engine)
        safe_table = _require_table(inspector, table_name)
        with engine.connect() as conn:
            conn.exec_driver_sql(build_table_comment_sql(conn, safe_table, entry.comment))
            conn.commit()
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(executor, _update)
    return {"table": table_name, "comment": entry.comment}


@app.put("/api/comment-manage/{table_name}/column/{column_name}/comment")
async def update_column_comment(table_name: str, column_name: str, entry: CommentUpdate):
    _require_edit_enabled()
    def _update():
        from sqlalchemy import inspect
        inspector = inspect(engine)
        safe_table = _require_table(inspector, table_name)
        columns = inspector.get_columns(safe_table)
        col_info = next((c for c in columns if c["name"] == column_name), None)
        if not col_info:
            raise HTTPException(status_code=404, detail=f"Column '{column_name}' not found in '{table_name}'")
        with engine.connect() as conn:
            conn.exec_driver_sql(build_column_comment_sql(conn, safe_table, col_info["name"], entry.comment))
            conn.commit()
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(executor, _update)
    return {"table": table_name, "column": column_name, "comment": entry.comment}


@app.get("/api/session/{session_id}/history")
def get_session_history(request: Request, session_id: str,
                        principal: Principal = Depends(require_viewer_or_guest)):
    # Read-by-id is reachable without login so a guest can reopen a specific
    # conversation by its session_id. Ownership still applies: a guest may read
    # only uid-less sessions, a user only their own, an admin any (see
    # _can_read_session). A missing session or one the caller may not read
    # returns 404 to avoid leaking existence.
    exists, owner = get_session_owner(session_id)
    if not exists or not _can_read_session(principal, owner):
        return JSONResponse(
            status_code=404,
            content={"error": "Session not found"}
        )
    result = reconstruct_conversation_history(session_id, owner_uid=None)
    if result is None:
        return JSONResponse(
            status_code=404,
            content={"error": "Session not found"}
        )
    return JSONResponse(content=result)


@app.get("/api/session/{session_id}/generated-files")
def get_session_generated_files(request: Request, session_id: str,
                                principal: Principal = Depends(require_viewer_or_guest)):
    # Like the history endpoint, reachable by a guest holding a specific
    # session_id; the ownership check restricts a guest to uid-less sessions.
    if not principal.is_admin:
        exists, owner = get_session_owner(session_id)
        if not exists or not _can_read_session(principal, owner):
            return JSONResponse(status_code=404, content={"error": "Session not found"})
    files = get_generated_files(session_id)
    return JSONResponse(content={"files": files})


@app.get("/api/session/{session_id}/outlines")
def get_session_outlines(request: Request, session_id: str,
                         principal: Principal = Depends(require_viewer_or_guest)):
    # Session-scoped listing of the doc-workspace YAML outlines, so the Document
    # Generation pick step can offer "resume" entries without the user typing a
    # file name. Unlike the by-exact-name read route (public and non-enumerable),
    # this returns only ONE session's files and is reachable only with a session
    # id the caller may read — the same ownership gate as .../history and
    # .../generated-files. It therefore does not enable cross-session
    # enumeration (which remains the reason there is no global listing route).
    if not principal.is_admin:
        exists, owner = get_session_owner(session_id)
        if not exists or not _can_read_session(principal, owner):
            return JSONResponse(status_code=404, content={"error": "Session not found"})
    files = list_session_outlines(session_id)
    return JSONResponse(content={"files": files})


@app.delete("/api/session/{session_id}")
def remove_session(request: Request, session_id: str,
                   principal: Principal = Depends(require_viewer)):
    if not delete_session(session_id, owner_uid=_history_owner(principal)):
        return JSONResponse(
            status_code=404,
            content={"error": "Session not found"}
        )
    return JSONResponse(content={"deleted": True, "session_id": session_id})


@app.post("/api/session/{session_id}/restore")
def restore_deleted_session(request: Request, session_id: str,
                            principal: Principal = Depends(require_viewer)):
    if not restore_session(session_id, owner_uid=_history_owner(principal)):
        return JSONResponse(
            status_code=404,
            content={"error": "Session not found"}
        )
    return JSONResponse(content={"restored": True, "session_id": session_id})


@app.post("/api/exe-sql/")
async def exe_sql(request: Request, user_input: AgentInput):
    if read_engine is None:
        raise HTTPException(
            status_code=503,
            detail="No read-only database is configured (mysql_readonly is missing)",
        )
    loop = asyncio.get_event_loop()
    ans = await loop.run_in_executor(executor, execute_select, read_engine, user_input.question)
    ans_str = await run_in_threadpool(str, ans)
    processed_data = {
        "ans": _dataframe_to_records(ans),
        "type": "success",
        "msg": "处理成功",
        "session_id": user_input.session_id or ""
    }
    await run_in_threadpool(
        record_session_operation,
        user_input.session_id, request.url.path,
        user_input.model_dump_json(), ans_str, "", "success", "处理成功",
    )

    return JSONResponse(content=processed_data)


from agent.tools.copilot.utils.read_db import get_rows_from_all_tables, get_table_comments_dict, execute_select, \
    get_all_comments
from agent.tools.tools_def import engine, read_engine, read_only_engine, llm


@app.post("/api/db-slice/")
async def db_slice(request: Request):
    loop = asyncio.get_event_loop()
    first_five_rows = await loop.run_in_executor(
        executor,
        get_rows_from_all_tables,
        read_only_engine,
        None,
        5
    )
    # 用 _json_scalar 归一化每个单元格：NaN/NaT/numpy 标量/Decimal/datetime
    # 等都无法被 JSONResponse 的 json.dumps(allow_nan=False) 序列化，直接输出会 500。
    first_five_rows_json = {
        table_name: {
            "columns": rows.columns.tolist(),
            "data": [[_json_scalar(item) for item in row] for row in rows.values.tolist()]
        }
        for table_name, rows in first_five_rows.items()
    }

    processed_data = {
        "ans": first_five_rows_json,
        "type": "success",
        "msg": "处理成功"
    }

    return JSONResponse(content=processed_data)


@app.post("/api/db-comments/")
async def db_comments(request: Request):
    loop = asyncio.get_event_loop()
    all_comments = await loop.run_in_executor(executor, get_all_comments, read_only_engine, None)
    comments_json = {}
    for table_name, comments in all_comments.items():
        comments_json[table_name] = {
            "table_comment": comments.get('table_comment', ''),
            "columns": comments.get('columns', {})
        }
    processed_data = {
        "ans": comments_json,
        "type": "success",
        "msg": "Table comments and column comments fetched successfully"
    }
    return JSONResponse(content=processed_data)


@app.post("/api/table-comments/")
async def table_comments(request: Request):
    loop = asyncio.get_event_loop()
    table_comments = await loop.run_in_executor(executor, get_table_comments_dict, read_only_engine, None)
    processed_data = {
        "ans": table_comments,
        "type": "success",
        "msg": "Table comments fetched successfully"
    }
    return JSONResponse(content=processed_data)


@app.post("/upload-csv/")
async def upload_csv(
        file: UploadFile = File(..., description="CSV file"),
        table_name: str = Form("uploaded_data")
):
    _require_edit_enabled()
    if not file.filename or not file.filename.lower().endswith('.csv'):
        raise HTTPException(status_code=400, detail="Only CSV files are supported")
    content = await _read_upload_limited(file, MAX_CSV_UPLOAD_BYTES)
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(executor, process_csv_to_database, content, table_name)
    return JSONResponse(content=result)


@app.post("/upload-txt/")
async def upload_txt(
        file: UploadFile = File(..., description="支持 txt, doc, docx, pdf 文件"),
        table_name: str = Form("uploaded_data"),
        meta: Optional[str] = Form(None)
):
    _require_edit_enabled()
    _apply_meta_json(meta)
    allowed_extensions = {'.txt', '.doc', '.docx', '.pdf'}
    file_extension = os.path.splitext(file.filename or "")[1].lower()

    if file_extension not in allowed_extensions:
        raise HTTPException(
            status_code=400,
            detail="Only txt, doc, docx, pdf files are supported"
        )

    try:
        content = await _read_upload_limited(file, MAX_DOC_UPLOAD_BYTES)
        if len(content) == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")

        loop = asyncio.get_event_loop()
        extracted_text = await loop.run_in_executor(executor, process_file_content, content, file_extension)

        def _timed_data_comment(text, table):
            with perf_context("/upload-txt/"):
                return get_llm_data_comment(text, table)

        comment_applied = await loop.run_in_executor(
            executor,
            _run_in_llm_context(_timed_data_comment, extracted_text, table_name),
        )
        comment_applied = bool(comment_applied)

        preview = extracted_text[:500] + "..." if len(extracted_text) > 500 else extracted_text
        if comment_applied:
            result = {
                "status": "success",
                "success": True,
                "message": f"Comments were generated and applied to table '{table_name}'.",
                "table_name": table_name,
                "comment_applied": True,
                "extracted_text_length": len(extracted_text),
                "preview": preview,
            }
        else:
            error = (
                f"No comments were applied to table '{table_name}'. "
                "Make sure the table exists and that the model returned valid comment JSON."
            )
            result = {
                "status": "error",
                "success": False,
                "error": error,
                "message": error,
                "table_name": table_name,
                "comment_applied": False,
                "extracted_text_length": len(extracted_text),
                "preview": preview,
            }
    except HTTPException:
        # Preserve client errors raised below (413 oversize, 400 empty file,
        # 400 unsupported/unparseable document) instead of collapsing them all
        # into an opaque 500.
        raise
    except Exception as e:
        print(e)
        raise HTTPException(status_code=500, detail=f"File processing error: {str(e)}")
    return JSONResponse(content=result)




def _generate_and_execute_events(question: str, tables: Optional[List[str]], selected_fields: Optional[Dict[str, Any]] = None, selected_functions: Optional[List[str]] = None, session_id: str = "", request_url: str = "", request_json: str = ""):
    # Delegates to the single shared driver in agent.agent used by the act phase
    # too, so the two endpoints no longer keep parallel aggregation/logging code.
    for event in stream_generate_and_execute_events(
        question, tables,
        selected_fields=selected_fields,
        selected_functions=selected_functions,
        session_id=session_id,
        request_url=request_url,
        request_json=request_json,
    ):
        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@perf_api("/api/generate-and-execute/stream/")
def _event_stream_generate_and_execute(question: str, tables: Optional[List[str]], selected_fields: Optional[Dict[str, Any]] = None, selected_functions: Optional[List[str]] = None, session_id: str = "", request_url: str = "", request_json: str = ""):
    # Wrap the stream so an unhandled exception becomes a terminal `error` event
    # (fatal) instead of silently closing the SSE connection.
    yield from guarded_stream(
        "act",
        _generate_and_execute_events,
        question, tables,
        selected_fields=selected_fields,
        selected_functions=selected_functions,
        session_id=session_id,
        request_url=request_url,
        request_json=request_json,
    )



class CodeInput(BaseModel):
    code: str
    session_id: Optional[str] = None


@app.post("/api/generate-and-execute/stream/")
async def generate_and_execute_stream_api(request: Request, user_input: AgentInput):
    return StreamingResponse(
        _event_stream_generate_and_execute(user_input.question, user_input.tables, user_input.selected_fields, user_input.selected_functions, user_input.session_id or "", request.url.path, user_input.model_dump_json()),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )



def _plain_chat_events(question: str, tables=None, selected_fields=None, session_id: str = "", request_url: str = "", request_json: str = ""):
    full_content = ""
    prompt_length = 0
    for chunk in get_plain_chat_stream(question, tables, selected_fields):
        if isinstance(chunk, dict) and "prompt_length" in chunk:
            prompt_length = chunk["prompt_length"]
            continue
        if not chunk:
            continue
        full_content += chunk
        yield f"data: {json.dumps({'type': 'chunk', 'content': chunk}, ensure_ascii=False)}\n\n"
    yield f"data: {json.dumps({'type': 'done', 'content': ''}, ensure_ascii=False)}\n\n"
    record_session_operation(session_id, request_url, request_json, ans=full_content, result_type="success", prompt_length=prompt_length)


@perf_api("/api/plain-chat/stream/")
def _event_stream_plain_chat(question: str, tables=None, selected_fields=None, session_id: str = "", request_url: str = "", request_json: str = ""):
    # Wrap the stream so an unhandled exception becomes a terminal `error` event
    # (fatal) instead of silently closing the SSE connection.
    yield from guarded_stream(
        "plain_chat",
        _plain_chat_events,
        question, tables,
        selected_fields=selected_fields,
        session_id=session_id,
        request_url=request_url,
        request_json=request_json,
    )


@app.post("/api/plain-chat/stream/")
async def plain_chat_stream(request: Request, user_input: AgentInput):
    return StreamingResponse(
        _event_stream_plain_chat(user_input.question, user_input.tables, user_input.selected_fields, user_input.session_id or "", request.url.path, user_input.model_dump_json()),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )


@app.get("/api/tools/functions")
async def list_python_functions():
    def _list():
        from agent.tools.get_function_info import FUNCTION_DICT, FUNCTION_DESCRIPTION, CUSTOM_FUNC_NAMES
        result = []
        for name, func in FUNCTION_DICT.items():
            if name in CUSTOM_FUNC_NAMES:
                continue
            result.append({
                "name": name,
                "description": FUNCTION_DESCRIPTION.get(name, func.__doc__ or ""),
                "doc": func.__doc__ or ""
            })
        return result
    loop = asyncio.get_event_loop()
    return JSONResponse(content=await loop.run_in_executor(executor, _list))


@app.get("/api/tools/custom-functions")
async def list_custom_functions():
    def _list():
        from agent.tools.get_function_info import FUNCTION_DICT, FUNCTION_DESCRIPTION, CUSTOM_FUNC_NAMES
        result = []
        for name, func in FUNCTION_DICT.items():
            if name not in CUSTOM_FUNC_NAMES:
                continue
            result.append({
                "name": name,
                "description": FUNCTION_DESCRIPTION.get(name, func.__doc__ or ""),
                "doc": func.__doc__ or ""
            })
        return result
    loop = asyncio.get_event_loop()
    return JSONResponse(content=await loop.run_in_executor(executor, _list))


@app.get("/api/tools/mcp")
async def list_mcp_tools():
    from agent.tools.mcp_client import load_mcp_servers, MCPClient

    try:
        servers = load_mcp_servers()
    except Exception as e:
        print(f"[WARNING] Failed to load MCP servers: {e}")
        return JSONResponse(content=[])
    results = []

    async def _fetch(srv):
        name = srv.get("name", "")
        desc = srv.get("description", "")
        url = srv.get("url", "")
        info = {"server_name": name, "server_description": desc, "url": url, "tools": [], "error": None}
        try:
            loop = asyncio.get_event_loop()
            def _run():
                with MCPClient(srv) as client:
                    return client.list_tools()
            tools = await asyncio.wait_for(
                loop.run_in_executor(executor, _run),
                timeout=35
            )
            for t in tools:
                params = t.get("inputSchema", {}).get("properties", {})
                param_names = list(params.keys()) if params else []
                info["tools"].append({
                    "name": t.get("name", ""),
                    "description": t.get("description", ""),
                    "parameters": param_names
                })
        except asyncio.TimeoutError:
            info["error"] = "Connection timed out after 35 seconds"
        except Exception as e:
            info["error"] = str(e)
        results.append(info)

    await asyncio.gather(*[_fetch(srv) for srv in servers])
    return JSONResponse(content=results)


from agent.think import router as think_router
from agent.act import router as act_router
from agent.observe import router as observe_router
from agent.action import router as action_router
from agent.document_generator import router as document_router, list_session_outlines
from agent.sys_knowledge_router import router as sys_knowledge_router
from agent.profile_router import router as profile_router
from agent.admin_users_router import router as admin_users_router
app.include_router(think_router)
app.include_router(act_router)
app.include_router(observe_router)
app.include_router(action_router)
app.include_router(document_router)
app.include_router(sys_knowledge_router)
app.include_router(profile_router)
app.include_router(admin_users_router)


def _check_mcp_servers():
    if not config_data.get("enable_mcp", True):
        return
    try:
        from agent.tools.mcp_client import load_mcp_servers
        servers = load_mcp_servers()
    except Exception as e:
        # MCP is optional; a missing/invalid config must never block startup.
        print(f"[WARNING] Skipping MCP server check: {e}")
        return
    if not servers:
        return
    import socket
    for srv in servers:
        name = srv.get("name", "?")
        transport = srv.get("transport", "stdio")
        if transport != "sse":
            continue
        url = srv.get("url", "")
        if not url:
            continue
        host, port = _parse_host_port(url)
        if host and port:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(2)
            try:
                s.connect((host, port))
                s.close()
            except Exception:
                print(f"[WARNING] MCP server '{name}' ({url}) is not running")


def _parse_host_port(url: str):
    from urllib.parse import urlparse
    parsed = urlparse(url)
    if parsed.hostname and parsed.port:
        return parsed.hostname, parsed.port
    if parsed.hostname and parsed.scheme == "http":
        return parsed.hostname, 80
    if parsed.hostname and parsed.scheme == "https":
        return parsed.hostname, 443
    return None, None


_check_mcp_servers()

if __name__ == "__main__":
    try:
        uvicorn.run(app, host=config_data['server_host'], port=config_data['server_port'], loop="asyncio")
    finally:
        executor.shutdown(wait=True)