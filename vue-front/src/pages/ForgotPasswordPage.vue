<template>
  <div class="login-wrap">
    <div class="login-card">
      <h1 class="login-title">Data-Copilot</h1>
      <p class="login-sub">
        {{ step === 'request' ? 'Reset your password by email' : 'Enter the code and your new password' }}
      </p>

      <template v-if="!emailVerificationEnabled()">
        <div class="form-error">Password reset by email is not available.</div>
        <router-link to="/login" class="login-anon">Back to sign in</router-link>
      </template>

      <template v-else>
        <form v-if="step === 'request'" class="login-form" @submit.prevent="requestCode">
          <label class="field">
            <span class="field-label">Email</span>
            <input v-model.trim="email" class="field-input" type="email" autocomplete="email" required />
          </label>

          <div v-if="info" class="form-info">{{ info }}</div>
          <div v-if="error" class="form-error">{{ error }}</div>

          <button class="btn-primary login-submit" type="submit" :disabled="loading">
            {{ loading ? 'Please wait...' : 'Send reset code' }}
          </button>
        </form>

        <form v-else class="login-form" @submit.prevent="submitReset">
          <label class="field">
            <span class="field-label">Email</span>
            <input v-model.trim="email" class="field-input" type="email" autocomplete="email" required />
          </label>

          <label class="field">
            <span class="field-label">Reset code</span>
            <div class="code-row">
              <input
                v-model.trim="code"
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
                {{ countdown > 0 ? `${countdown}s` : (codeSending ? 'Sending...' : 'Resend') }}
              </button>
            </div>
          </label>

          <label class="field">
            <span class="field-label">New password</span>
            <input v-model="password" class="field-input" type="password" autocomplete="new-password" required />
          </label>

          <label class="field">
            <span class="field-label">Confirm new password</span>
            <input v-model="confirmPassword" class="field-input" type="password" autocomplete="new-password" required />
          </label>

          <div v-if="info" class="form-info">{{ info }}</div>
          <div v-if="error" class="form-error">{{ error }}</div>

          <button class="btn-primary login-submit" type="submit" :disabled="loading">
            {{ loading ? 'Please wait...' : 'Reset password' }}
          </button>
        </form>

        <p class="login-switch">
          <router-link to="/login">Back to sign in</router-link>
        </p>
      </template>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { requestPasswordReset, resetPassword } from '@/utils/auth.js'
import { loadConfig, emailVerificationEnabled } from '@/utils/config.js'

const router = useRouter()

const step = ref('request')
const email = ref('')
const code = ref('')
const password = ref('')
const confirmPassword = ref('')
const error = ref('')
const info = ref('')
const loading = ref(false)
const codeSending = ref(false)
const countdown = ref(0)
let countdownTimer = null

onMounted(() => {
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
  if (codeSending.value || countdown.value > 0) return
  error.value = ''
  info.value = ''
  const addr = email.value.trim()
  if (!addr) {
    error.value = 'Enter your email first'
    return
  }
  codeSending.value = true
  loading.value = true
  try {
    await requestPasswordReset(addr)
    step.value = 'reset'
    info.value = 'If an account exists for this email, a reset code has been sent.'
    startCountdown(60)
  } catch (e) {
    error.value = e?.message || 'Failed to send reset code'
  } finally {
    codeSending.value = false
    loading.value = false
  }
}

async function submitReset() {
  error.value = ''
  info.value = ''
  if (password.value !== confirmPassword.value) {
    error.value = 'Passwords do not match'
    return
  }
  if (!code.value) {
    error.value = 'Enter the reset code'
    return
  }
  loading.value = true
  try {
    await resetPassword(email.value.trim(), code.value, password.value)
    info.value = 'Password reset. Redirecting to sign in...'
    router.push('/login')
  } catch (e) {
    error.value = e?.message || 'Invalid or expired code'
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
