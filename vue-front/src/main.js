import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import { configState, reloadConfig } from './utils/config.js'
import { markErrorAsNotified } from './utils/errors.js'
import { notifyError, showErrorToast } from './utils/toast.js'
import {
  loadSession,
  getAccessToken,
  refreshSession,
  clearSession,
  authState,
} from './utils/auth.js'
import './assets/styles/main.css'

function buildLlmMeta() {
  if (!configState.current_model) return null
  return {
    model: configState.current_model,
    reasoning_effort: configState.current_reasoning_effort || '',
    style: configState.current_style || '',
    use_images: !!configState.use_images,
  }
}

function wrapJsonBody(body, meta) {
  if (typeof body !== 'string') return body
  let payload
  try {
    payload = JSON.parse(body)
  } catch (_) {
    return body
  }
  if (
    payload &&
    typeof payload === 'object' &&
    !Array.isArray(payload) &&
    payload.meta &&
    Object.prototype.hasOwnProperty.call(payload, 'data')
  ) {
    payload.meta = { ...(meta || {}), ...payload.meta }
    return JSON.stringify(payload)
  }
  return JSON.stringify({ meta: meta || {}, data: payload })
}

function reportHttpError(response) {
  if (response.status === 429) {
    showErrorToast('LLM hourly token limit reached. Please try again later.')
    return
  }
  showErrorToast(String(response.status))
}

function installFetchErrorInterceptor(nativeFetch) {
  return function (input, init) {
    const isRequest = typeof Request !== 'undefined' && input instanceof Request
    const silent = !!(init && init.silentError)
    const url = isRequest ? input.url : String(input)
    const isAuthEndpoint = url.includes('/auth/')
    const headers = new Headers(
      init?.headers || (isRequest ? input.headers : undefined),
    )
    const meta = buildLlmMeta()
    let body = init?.body

    // The {meta,data} envelope only applies to the main backend. Auth-service
    // calls keep their raw payload.
    if (!isAuthEndpoint) {
      if (typeof body === 'string') {
        body = wrapJsonBody(body, meta)
      } else if (typeof FormData !== 'undefined' && body instanceof FormData && meta) {
        if (!body.has('meta')) {
          body.append('meta', JSON.stringify(meta))
        }
      }
    }

    const accessToken = getAccessToken()
    if (accessToken && !headers.has('Authorization')) {
      headers.set('Authorization', `Bearer ${accessToken}`)
    }

    const options = { ...(init || {}), headers, body }
    const requestInput = isRequest ? new Request(input, options) : input
    const requestOptions = isRequest ? undefined : options

    return nativeFetch(requestInput, requestOptions)
      .then(async (response) => {
        if (
          response.status === 401 &&
          configState.enable_auth !== false &&
          !isAuthEndpoint &&
          url.includes('/api/') &&
          !(init && init.skipAuthRefresh) &&
          !silent
        ) {
          const refreshed = await refreshSession()
          if (refreshed) {
            // The token is valid again; recompute /api/config so a stale
            // non-admin role/is_admin/enable_edit (from an earlier fetch made
            // with an expired token) is corrected without a manual reload.
            reloadConfig()
            const retryHeaders = new Headers(headers)
            retryHeaders.set('Authorization', `Bearer ${getAccessToken()}`)
            const retryOptions = { ...options, headers: retryHeaders }
            return nativeFetch(
              isRequest ? new Request(input, retryOptions) : input,
              isRequest ? undefined : retryOptions,
            )
          }
          // refreshSession clears the session itself when the rejection is
          // definitive (HTTP 401 from the auth server). A missing refresh
          // token means the user must log in again: clear and redirect. On a
          // transient failure (network error / proxy 5xx) the tokens are kept,
          // so do NOT clear or redirect here — just report the original 401
          // and let the user retry once the auth service is back.
          if (!authState.refreshToken) {
            clearSession()
            if (
              typeof window !== 'undefined' &&
              !window.location.pathname.startsWith('/login')
            ) {
              window.location.assign('/login')
            }
          }
        }
        if (!response.ok && !silent) {
          reportHttpError(response)
        }
        return response
      })
      .catch((error) => {
        if (error?.name === 'AbortError') throw error
        if (!silent) {
          showErrorToast('Network error')
          markErrorAsNotified(error)
        }
        throw error
      })
  }
}

if (!window.__llmEnvelopeFetchInstalled) {
  window.__llmEnvelopeFetchInstalled = true
  const nativeFetch = window.fetch.bind(window)
  // Expose the pristine fetch so the auth module can call /auth/* without the
  // envelope wrapping or the 401-refresh recursion below.
  window.__nativeFetch = nativeFetch
  window.fetch = installFetchErrorInterceptor(nativeFetch)
}

if (!window.__unhandledRejectionToastInstalled) {
  window.__unhandledRejectionToastInstalled = true
  window.addEventListener('unhandledrejection', (event) => {
    const reason = event.reason
    if (reason?.name === 'AbortError') return
    notifyError(reason, 'Unexpected error')
  })
}

loadSession()
createApp(App).use(router).mount('#app')
