"""Server-to-server client for authserver's internal identity API.

The main backend never connects to the auth database directly; it manages
identity fields through these calls, authenticated with the shared service
token. Only used by the aggregated admin user-management endpoints.
"""

import httpx

from utils.auth import auth_base_url, auth_timeout, service_token


class AuthServiceError(Exception):
    def __init__(self, message, status_code=502):
        super().__init__(message)
        self.status_code = status_code


async def _request(method, path, json=None):
    base = auth_base_url()
    token = service_token()
    if not base or not token:
        raise AuthServiceError(
            "Auth service is not configured (auth.base_url / service token missing)",
            status_code=503,
        )
    url = f"{base.rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=auth_timeout()) as client:
            resp = await client.request(
                method, url, json=json,
                headers={"X-Service-Token": token},
            )
    except httpx.HTTPError as exc:
        raise AuthServiceError(f"Auth service unreachable: {exc}", status_code=502)
    if resp.status_code >= 400:
        detail = None
        try:
            payload = resp.json()
            detail = payload.get("detail") if isinstance(payload, dict) else None
        except Exception:
            detail = resp.text
        # Surface client errors (400/404/409) as-is; mask 5xx as 502.
        status = resp.status_code if resp.status_code < 500 else 502
        raise AuthServiceError(detail or f"Auth service error {resp.status_code}", status)
    if not resp.content:
        return {}
    try:
        return resp.json()
    except Exception:
        return {}


async def list_users(query="", role="", limit=200):
    params = httpx.QueryParams({"limit": limit})
    if query:
        params = params.set("query", query)
    if role:
        params = params.set("role", role)
    base = auth_base_url()
    token = service_token()
    if not base or not token:
        raise AuthServiceError("Auth service is not configured", status_code=503)
    url = f"{base.rstrip('/')}/auth/internal/users"
    try:
        async with httpx.AsyncClient(timeout=auth_timeout()) as client:
            resp = await client.get(
                url, params=dict(params),
                headers={"X-Service-Token": token},
            )
    except httpx.HTTPError as exc:
        raise AuthServiceError(f"Auth service unreachable: {exc}", status_code=502)
    if resp.status_code >= 400:
        raise AuthServiceError(f"Auth service error {resp.status_code}", 502)
    return resp.json().get("users", [])


async def get_user(uid):
    data = await _request("GET", f"/auth/internal/users/{uid}")
    return data.get("user")


async def create_user(username, email, password, role="user"):
    data = await _request(
        "POST", "/auth/internal/users",
        {"username": username, "email": email, "password": password, "role": role},
    )
    return data.get("user")


async def update_user(uid, fields):
    data = await _request("PATCH", f"/auth/internal/users/{uid}", fields)
    return data.get("user")


async def delete_user(uid):
    return await _request("DELETE", f"/auth/internal/users/{uid}")


async def reset_password(uid, password):
    return await _request("POST", f"/auth/internal/users/{uid}/password", {"password": password})


async def set_status(uid, status):
    data = await _request("POST", f"/auth/internal/users/{uid}/status", {"status": status})
    return data.get("user")


async def set_role(uid, role):
    data = await _request("POST", f"/auth/internal/users/{uid}/role", {"role": role})
    return data.get("user")
