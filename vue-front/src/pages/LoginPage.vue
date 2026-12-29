<template>
  <div class="login-wrap">
    <div class="login-card">
      <h1 class="login-title">Data-Copilot</h1>
      <p class="login-sub">{{ mode === 'login' ? 'Sign in to your account' : 'Create a new account' }}</p>

      <form class="login-form" @submit.prevent="submit">
        <label class="field">
          <span class="field-label">{{ mode === 'login' ? 'Username or email' : 'Username' }}</span>
          <input v-model.trim="username" class="field-input" type="text" autocomplete="username" required />
        </label>

        <label v-if="mode === 'register'" class="field">
          <span class="field-label">Email</span>
          <input v-model.trim="email" class="field-input" type="email" autocomplete="email" required />
        </label>

        <label class="field">
          <span class="field-label">Password</span>
          <input
            v-model="password"
            class="field-input"
            type="password"
            :autocomplete="mode === 'register' ? 'new-password' : 'current-password'"
            required
          />
        </label>

        <label v-if="mode === 'register'" class="field">
          <span class="field-label">Confirm password</span>
          <input v-model="confirmPassword" class="field-input" type="password" autocomplete="new-password" required />
        </label>

        <label v-if="showEmailCode" class="field">
          <span class="field-label">Email verification code</span>
          <div class="code-row">
            <input
              v-model.trim="emailCode"
              class="field-input"
              type="text"
              inputmode="numeric"
              autocomplete="one-time-code"
              :maxlength="6"
            />
            <button
              type="button"
              class="btn-code"
              :disabled="codeSending || countdown > 0"
              @click="requestCode"
            >
              {{ countdown > 0 ? `${countdown}s` : (codeSending ? 'Sending...' : 'Send code') }}
            </button>
          </div>
        </label>

        <div v-if="info" class="form-info">{{ info }}</div>

        <div v-if="error" class="form-error">{{ error }}</div>

        <button class="btn-primary login-submit" type="submit" :disabled="loading">
          {{ loading ? 'Please wait...' : (mode === 'login' ? 'Sign in' : 'Sign up') }}
        </button>
      </form>

      <p class="login-switch">
        <template v-if="mode === 'login'">
          No account?
          <a href="#" @click.prevent="switchMode('register')">Register</a>
        </template>
        <template v-else>
          Already have an account?
          <a href="#" @click.prevent="switchMode('login')">Sign in</a>
        </template>
      </p>

      <p v-if="mode === 'login' && emailVerificationEnabled()" class="login-forgot">
        <router-link to="/forgot-password">Forgot password?</router-link>
      </p>

      <router-link to="/" class="login-anon">Continue without signing in (chat only)</router-link>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { login, register, sendEmailCode } from '@/utils/auth.js'
import { reloadConfig, loadConfig, emailVerificationEnabled } from '@/utils/config.js'

const route = useRoute()
const router = useRouter()

const mode = ref('login')
const username = ref('')
const email = ref('')
const password = ref('')
const confirmPassword = ref('')
const emailCode = ref('')
const error = ref('')
const info = ref('')
const loading = ref(false)

// Show the code field only in register mode AND when the authserver (relayed
// through the backend's /api/config) reports email verification enabled.
const showEmailCode = computed(
  () => mode.value === 'register' && emailVerificationEnabled(),
)

const codeSending = ref(false)
// Set when the mail service is down and the deployment falls back to disabled
// (``verification_required: false``): registration then proceeds without a code.
const codeWaived = ref(false)
const countdown = ref(0)
let countdownTimer = null

onMounted(() => {
  // Ensure the capability flag is loaded even on a direct /login visit; the
  // computed above reacts to configState once the fetch resolves.
  loadConfig()
})

onUnmounted(() => {
  if (countdownTimer) clearInterval(countdownTimer)
})

function startCountdown(seconds) {
  countdown.value = seconds
  if (countdownTimer) clearInterval(countdownTimer)
  countdownTimer = setInterval(() => {
    countdown.value -= 1
    if (countdown.value <= 0) {
      clearInterval(countdownTimer)
      countdownTimer = null
    }
  }, 1000)
}

async function requestCode() {
  error.value = ''
  info.value = ''
  const addr = email.value.trim()
  if (!addr) {
    error.value = 'Enter your email first'
    return
  }
  codeSending.value = true
  try {
    const res = await sendEmailCode(addr, username.value.trim())
    if (res && res.verification_required === false) {
      codeWaived.value = true
      info.value = 'Email verification is temporarily unavailable; you can sign up without a code.'
    } else {
      codeWaived.value = false
      info.value = 'Verification code sent. Check your inbox.'
      startCountdown(60)
    }
  } catch (e) {
    error.value = e?.message || 'Failed to send verification code'
  } finally {
    codeSending.value = false
  }
}

function switchMode(next) {
  mode.value = next
  error.value = ''
  info.value = ''
  confirmPassword.value = ''
  emailCode.value = ''
  codeWaived.value = false
}

async function submit() {
  error.value = ''
  info.value = ''
  if (mode.value === 'register' && password.value !== confirmPassword.value) {
    error.value = 'Passwords do not match'
    return
  }
  if (
    mode.value === 'register' &&
    showEmailCode.value &&
    !emailCode.value &&
    !codeWaived.value
  ) {
    error.value = 'Enter the email verification code'
    return
  }
  loading.value = true
  try {
    if (mode.value === 'login') {
      await login(username.value, password.value)
    } else {
      await register(username.value, email.value, password.value, emailCode.value)
    }
    await reloadConfig()
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/'
    router.replace(redirect)
  } catch (e) {
    error.value = e?.message || 'Request failed'
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.login-wrap {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  overflow-y: auto;
}

.login-card {
  width: 100%;
  max-width: 380px;
  background: var(--bg-secondary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius);
  padding: 28px 24px;
}

.login-title {
  font-size: 22px;
  color: var(--text-primary);
  text-align: center;
}

.login-sub {
  margin-top: 6px;
  font-size: 13px;
  color: var(--text-muted);
  text-align: center;
}

.login-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 20px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field-label {
  font-size: 12px;
  color: var(--text-secondary);
}

.field-input {
  padding: 9px 12px;
  background: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-size: 14px;
  outline: none;
}

.field-input:focus {
  border-color: var(--accent-blue);
}

.btn-primary {
  padding: 10px 16px;
  background: var(--accent-blue);
  color: #fff;
  border: none;
  border-radius: var(--radius-sm);
  font-size: 14px;
  cursor: pointer;
}

.btn-primary:disabled {
  opacity: 0.6;
  cursor: default;
}

.login-submit {
  margin-top: 4px;
}

.form-error {
  font-size: 13px;
  color: var(--accent-red);
}

.form-info {
  font-size: 13px;
  color: var(--text-secondary);
}

.code-row {
  display: flex;
  gap: 8px;
}

.code-row .field-input {
  flex: 1;
  min-width: 0;
}

.btn-code {
  flex: 0 0 auto;
  padding: 0 12px;
  background: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-size: 13px;
  cursor: pointer;
  white-space: nowrap;
}

.btn-code:disabled {
  opacity: 0.6;
  cursor: default;
}

.login-switch {
  margin-top: 16px;
  font-size: 13px;
  color: var(--text-secondary);
  text-align: center;
}

.login-switch a {
  color: var(--accent-blue);
}

.login-forgot {
  margin-top: 10px;
  font-size: 13px;
  color: var(--text-secondary);
  text-align: center;
}

.login-forgot a {
  color: var(--accent-blue);
}

.login-anon {
  display: block;
  margin-top: 14px;
  font-size: 12px;
  color: var(--text-muted);
  text-align: center;
  text-decoration: none;
}

.login-anon:hover {
  color: var(--accent-blue);
}
</style>
