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

export function loadSession() {
  authState.accessToken = storageGet(ACCESS_KEY) || ''
  authState.refreshToken = storageGet(REFRESH_KEY) || ''
  try {
    authState.user = JSON.parse(storageGet(USER_KEY) || 'null')
  } catch (_) {
    authState.user = null
  }
  authState.ready = true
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
}

export function clearSession() {
  authState.accessToken = ''
  authState.refreshToken = ''
  authState.user = null
  storageRemove(ACCESS_KEY)
  storageRemove(REFRESH_KEY)
  storageRemove(USER_KEY)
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
