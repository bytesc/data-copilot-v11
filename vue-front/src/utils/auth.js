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
// Access-token lifetime (on-demand refresh)
// ---------------------------------------------------------------------------
// The access token lives only 15 minutes (authserver ``access_ttl``); the role
// shown in the UI is read straight from its claims (see isAdmin below). There is
// NO proactive timer: refresh happens on demand — a request 401s, or the config
// bootstrap finds the token at/near expiry. ``REFRESH_SKEW_SECONDS`` is the
// margin used when deciding "at/near expiry" on those on-demand paths.
const REFRESH_SKEW_SECONDS = 60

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

// Keep every tab/window of this origin on ONE account. The token keys live in
// the shared localStorage, and the ``storage`` event fires in every OTHER tab
// when one of them writes. Re-reading the session here makes a login / logout /
// refresh in any tab apply to all the others, so this browser never holds two
// accounts at once.
function installCrossTabSync() {
  if (typeof window === 'undefined') return
  if (window.__authCrossTabSyncInstalled) return
  window.__authCrossTabSyncInstalled = true
  window.addEventListener('storage', (event) => {
    if (
      event.key !== null &&
      event.key !== ACCESS_KEY &&
      event.key !== REFRESH_KEY &&
      event.key !== USER_KEY
    ) {
      return
    }
    loadSession()
    // Another tab just signed in while this one sat on the login page: move it
    // off /login so only the newest account stays active.
    if (authState.accessToken && window.location.pathname.startsWith('/login')) {
      window.location.assign('/')
    }
  })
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
  installCrossTabSync()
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
  // Role is read straight from the signed access-token claims, so the admin UI
  // no longer depends on ``/api/config`` (which answers as "anonymous" whenever
  // the token is missing/stale and would hide the admin navigation).
  const claims = decodeJwtPayload(authState.accessToken)
  return !!claims && claims.role === 'admin'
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

export async function register(username, email, password, emailCode = '') {
  const payload = { username, email, password }
  if (emailCode) payload.email_code = emailCode
  const data = await authPost('/register', payload)
  setSession(data)
  return data
}

// Request a registration verification code. Returns the authserver payload
// ``{sent, verification_required, expires_in}``; when the mail service is down
// and the deployment falls back to disabled, ``verification_required`` is false
// and registration proceeds without a code. The optional ``username`` lets the
// mail greet the recipient by name.
export async function sendEmailCode(email, username = '') {
  return authPost('/email/verification-code', { email, username })
}

// Request a password-reset code. The authserver always answers the same generic
// payload regardless of whether the account exists (anti-enumeration), so the
// caller must not branch on it beyond "a code was requested".
export async function requestPasswordReset(email) {
  return authPost('/password/forgot', { email })
}

// Consume a reset code and set a new password. On success the authserver revokes
// every session for the account and does NOT issue tokens, so the caller returns
// to /login. Unknown/expired/wrong codes all surface as the same error.
export async function resetPassword(email, code, newPassword) {
  return authPost('/password/reset', {
    email,
    code,
    new_password: newPassword,
  })
}

let _refreshPromise = null

// Adopt the tokens a sibling tab already wrote to the shared localStorage.
// Multiple tabs share ONE refresh token; because rotation is single-use, the
// tab that refreshed first rotated it and every other tab now holds a dead
// token. Re-reading the shared store lets the losers catch up instead of being
// logged out.
function adoptStoredSession() {
  authState.accessToken = storageGet(ACCESS_KEY) || ''
  authState.refreshToken = storageGet(REFRESH_KEY) || ''
  try {
    authState.user = JSON.parse(storageGet(USER_KEY) || 'null')
  } catch (_) {
    authState.user = null
  }
}

async function sessionStillValid(accessToken) {
  if (!accessToken) return false
  try {
    const res = await rawFetch('/auth/me', {
      headers: { Authorization: `Bearer ${accessToken}` },
    })
    return res.ok
  } catch (_) {
    // Network error: cannot disprove the session, so keep it (fail-open).
    return true
  }
}

function redirectToLogin() {
  if (
    typeof window !== 'undefined' &&
    !window.location.pathname.startsWith('/login')
  ) {
    window.location.assign('/login')
  }
}

// Wait briefly for a sibling tab to finish rotating the single-use refresh
// token and persist the new pair, then return it. Returns null when no other
// tab produces a newer token within the budget.
async function latestPeerRefreshToken(sent, attempts = 4, delayMs = 250) {
  for (let i = 0; i < attempts; i += 1) {
    const latest = storageGet(REFRESH_KEY)
    if (latest && latest !== sent) return latest
    if (i < attempts - 1) {
      await new Promise((resolve) => setTimeout(resolve, delayMs))
    }
  }
  return null
}

// Refresh on demand. The shared session is cleared (and the user sent to
// /login) ONLY when the refresh token is definitively dead for everyone:
//   1. another tab already rotated it  -> adopt the shared tokens, keep going;
//   2. otherwise confirm via /auth/me  -> only clear when that also 401s, so a
//      single tab's reused/transient token cannot wipe the others' session.
// Any other failure (network error, proxy 5xx) keeps the tokens.
export async function refreshSession() {
  const sent = authState.refreshToken
  if (!sent) return false
  if (_refreshPromise) return _refreshPromise
  _refreshPromise = (async () => {
    try {
      const data = await authPost('/refresh', { refresh_token: sent })
      setSession(data)
      return true
    } catch (err) {
      if (err?.status === 401) {
        const peer = await latestPeerRefreshToken(sent)
        if (peer) {
          adoptStoredSession()
          return true
        }
        if (await sessionStillValid(authState.accessToken)) {
          return true
        }
        clearSession()
        redirectToLogin()
        return false
      }
      console.warn(
        `[auth] refresh failed (status: ${err?.status ?? 'network'}); session kept:`,
        err?.message || err,
      )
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
