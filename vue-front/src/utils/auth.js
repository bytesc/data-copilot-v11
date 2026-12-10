import { reactive } from 'vue'

// Tokens live in localStorage (per project decision). The authserver issues
// RS256 tokens; this module talks to /auth/* through the ORIGINAL fetch (not the
// global envelope interceptor) so the payloads are never wrapped in {meta,data}
// and a 401 refresh never recurses through the interceptor.
const ACCESS_KEY = 'data-copilot-access'
const REFRESH_KEY = 'data-copilot-refresh'
const USER_KEY = 'data-copilot-user'

const rawFetch = (input, init) => {
  const native = (typeof window !== 'undefined' && window.__nativeFetch) || fetch
  return native(input, init)
}

export const authState = reactive({
  accessToken: '',
  refreshToken: '',
  user: null,
  ready: false,
})

function storageGet(key) {
  try {
    return localStorage.getItem(key)
  } catch (_) {
    return null
  }
}

function storageSet(key, value) {
  try {
    localStorage.setItem(key, value)
  } catch (_) {
    /* ignore */
  }
}

function storageRemove(key) {
  try {
    localStorage.removeItem(key)
  } catch (_) {
    /* ignore */
  }
}

// ---------------------------------------------------------------------------
// Access-token lifetime (proactive refresh)
// ---------------------------------------------------------------------------
// The access token lives only 15 minutes (authserver ``access_ttl``). Without a
// proactive refresh, a tab that sits idle past that deadline keeps a dead token:
// any request that requires auth then 401s, and — worse — ``/api/config`` is
// public, so it answers 200 with ``is_admin=false`` / ``enable_edit=false`` and
// the admin-only navigation silently disappears until the page is reloaded. We
// therefore refresh slightly BEFORE expiry and again whenever the tab is brought
// back to the foreground.
const REFRESH_SKEW_SECONDS = 60

let _proactiveTimer = null

// Decode a JWT payload WITHOUT verifying the signature. The frontend only reads
// ``exp`` from its own token; the backend still verifies every request.
function decodeJwtPayload(token) {
  try {
    const part = String(token || '').split('.')[1]
    if (!part) return null
    const base64 = part.replace(/-/g, '+').replace(/_/g, '/')
    const padded = base64 + '='.repeat((4 - (base64.length % 4)) % 4)
    const json = decodeURIComponent(
      atob(padded)
        .split('')
        .map((c) => '%' + ('00' + c.charCodeAt(0).toString(16)).slice(-2))
        .join(''),
    )
    return JSON.parse(json)
  } catch (_) {
    return null
  }
}

function accessTokenExpiryMs() {
  const payload = decodeJwtPayload(authState.accessToken)
  const exp = payload ? Number(payload.exp) : NaN
  return Number.isFinite(exp) ? exp * 1000 : 0
}

// True when there is no token, or it is within ``skewSeconds`` of expiry. A
// token without an ``exp`` claim (unexpected) is treated as still usable.
export function isAccessTokenExpiring(skewSeconds = REFRESH_SKEW_SECONDS) {
  if (!authState.accessToken) return true
  const expMs = accessTokenExpiryMs()
  if (!expMs) return false
  return Date.now() >= expMs - skewSeconds * 1000
}

// Refresh now when the access token is missing or at/near expiry. Returns true
// when the caller can rely on a usable access token, false when there is no
// session (guest) or the refresh was rejected.
export async function ensureFreshToken() {
  if (!authState.refreshToken) return false
  if (isAccessTokenExpiring()) return refreshSession()
  return true
}

// (Re)arm a one-shot timer that refreshes the access token just before it
// expires, so a long-idle tab never presents an expired token to the backend.
export function scheduleProactiveRefresh() {
  if (_proactiveTimer) {
    clearTimeout(_proactiveTimer)
    _proactiveTimer = null
  }
  if (!authState.refreshToken || !authState.accessToken) return
  const expMs = accessTokenExpiryMs()
  if (!expMs) return
  const delayMs = expMs - Date.now() - REFRESH_SKEW_SECONDS * 1000
  // setTimeout is 32-bit; cap very long delays and re-arm when it fires. A
  // non-positive delay means the token is already due — refresh on the next tick.
  const wait = delayMs > 0 ? Math.min(delayMs, 2147483647) : 0
  _proactiveTimer = setTimeout(() => {
    refreshSession()
  }, wait)
}

function cancelProactiveRefresh() {
  if (_proactiveTimer) {
    clearTimeout(_proactiveTimer)
    _proactiveTimer = null
  }
}

// When the tab comes back to the foreground / regains focus after being idle
// (e.g. left for 15+ minutes), the token may already be expired: refresh it so
// the next request — including the ``/api/config`` fetch — uses a valid token.
function installVisibilityRefresh() {
  if (typeof window === 'undefined' || typeof document === 'undefined') return
  if (window.__authVisibilityRefreshInstalled) return
  window.__authVisibilityRefreshInstalled = true

  const refreshIfStale = () => {
    if (!authState.refreshToken) return
    if (isAccessTokenExpiring()) refreshSession()
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') refreshIfStale()
  })
  window.addEventListener('focus', refreshIfStale)
  window.addEventListener('online', refreshIfStale)
}

export function loadSession() {
  authState.accessToken = storageGet(ACCESS_KEY) || ''
  authState.refreshToken = storageGet(REFRESH_KEY) || ''
  try {
    authState.user = JSON.parse(storageGet(USER_KEY) || 'null')
  } catch (_) {
    authState.user = null
  }
  authState.ready = true
  installVisibilityRefresh()
  scheduleProactiveRefresh()
  return authState
}

function persist() {
  storageSet(ACCESS_KEY, authState.accessToken || '')
  storageSet(REFRESH_KEY, authState.refreshToken || '')
  storageSet(USER_KEY, JSON.stringify(authState.user || null))
}

export function setSession(data) {
  authState.accessToken = data?.access_token || ''
  authState.refreshToken = data?.refresh_token || ''
  authState.user = data?.user || null
  persist()
  scheduleProactiveRefresh()
}

export function clearSession() {
  authState.accessToken = ''
  authState.refreshToken = ''
  authState.user = null
  storageRemove(ACCESS_KEY)
  storageRemove(REFRESH_KEY)
  storageRemove(USER_KEY)
  cancelProactiveRefresh()
}

export function getAccessToken() {
  return authState.accessToken
}

export function getRefreshToken() {
  return authState.refreshToken
}

export function isAuthenticated() {
  return !!authState.accessToken
}

export function isAdmin() {
  return !!authState.user && authState.user.role === 'admin'
}

export function mustChangePassword() {
  return !!(authState.user && authState.user.must_change_password)
}

async function authPost(path, body, extraHeaders) {
  const res = await rawFetch(`/auth${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(extraHeaders || {}) },
    body: JSON.stringify(body || {}),
  })
  let payload = null
  try {
    payload = await res.json()
  } catch (_) {
    /* empty body */
  }
  if (!res.ok) {
    const error = new Error(payload?.detail || `Auth error ${res.status}`)
    error.status = res.status
    throw error
  }
  return payload
}

export async function login(identifier, password) {
  const data = await authPost('/login', { username: identifier, password })
  setSession(data)
  return data
}

export async function register(username, email, password) {
  const data = await authPost('/register', { username, email, password })
  setSession(data)
  return data
}

let _refreshPromise = null

// The session is cleared ONLY when the auth server definitively rejects the
// refresh token (HTTP 401: invalid/expired/revoked, or account unavailable).
// Any other failure — network error, front.py proxy 502, unexpected status —
// is transient: the tokens are kept (the access token is likely still valid),
// so a momentary authserver outage must not log every user out. Callers see
// `false` either way and can retry on the next 401.
export async function refreshSession() {
  if (!authState.refreshToken) return false
  if (_refreshPromise) return _refreshPromise
  _refreshPromise = (async () => {
    try {
      const data = await authPost('/refresh', { refresh_token: authState.refreshToken })
      setSession(data)
      return true
    } catch (err) {
      if (err?.status === 401) {
        clearSession()
      } else {
        console.warn(
          `[auth] refresh failed (status: ${err?.status ?? 'network'}); session kept:`,
          err?.message || err,
        )
      }
      return false
    } finally {
      _refreshPromise = null
    }
  })()
  return _refreshPromise
}

export async function logout() {
  const refreshToken = authState.refreshToken
  clearSession()
  if (refreshToken) {
    try {
      await authPost('/logout', { refresh_token: refreshToken })
    } catch (_) {
      /* best effort */
    }
  }
}

export async function changePassword(oldPassword, newPassword) {
  const res = await rawFetch('/auth/change-password', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${authState.accessToken}`,
    },
    body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
  })
  let payload = null
  try {
    payload = await res.json()
  } catch (_) {
    /* ignore */
  }
  if (!res.ok) {
    throw new Error(payload?.detail || `Auth error ${res.status}`)
  }
  return true
}

export { rawFetch }
