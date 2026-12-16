<template>
  <div class="profile-page">
    <div class="page-header">
      <div class="page-header-left">
        <router-link to="/" class="back-link">← Back</router-link>
        <h2>My Profile</h2>
      </div>
    </div>

    <div class="page-body">
      <div v-if="loading" class="loading-text">Loading...</div>
      <div v-else-if="error" class="error-text">{{ error }}</div>
      <template v-else>
        <section class="card">
          <h3 class="card-title">Identity</h3>
          <div class="readonly-row"><span>Username</span><strong>{{ user?.username }}</strong></div>
          <div class="readonly-row"><span>Email</span><strong>{{ user?.email }}</strong></div>
          <div class="readonly-row"><span>Role</span><strong>{{ user?.role }}</strong></div>
        </section>

        <section class="card">
          <h3 class="card-title">Token usage</h3>
          <div class="readonly-row"><span>Total tokens</span><strong>{{ formatTokens(usage.total_tokens) }}</strong></div>
          <div class="readonly-row"><span>Last 24h</span><strong>{{ formatTokens(usage.last_24h_tokens) }}</strong></div>
          <div class="readonly-row"><span>Token limit (24h)</span><strong>{{ formatLimit(tokenLimit) }}</strong></div>
        </section>

        <section class="card">
          <h3 class="card-title">General info</h3>
          <label class="field">
            <span class="field-label">Display name</span>
            <input v-model="form.display_name" class="field-input" type="text" />
          </label>
          <label class="field">
            <span class="field-label">Gender</span>
            <input v-model="form.gender" class="field-input" type="text" />
          </label>
          <label class="field">
            <span class="field-label">Birthday</span>
            <input v-model="form.birthday" class="field-input" type="text" placeholder="YYYY-MM-DD" />
          </label>
          <label class="field">
            <span class="field-label">Description</span>
            <textarea v-model="form.description" class="field-input" rows="4"></textarea>
          </label>
          <div class="actions">
            <span v-if="saveMsg" class="ok-text">{{ saveMsg }}</span>
            <span v-if="saveError" class="form-error">{{ saveError }}</span>
            <button class="btn-primary" :disabled="saving" @click="saveProfile">
              {{ saving ? 'Saving...' : 'Save' }}
            </button>
          </div>
        </section>

        <section class="card">
          <h3 class="card-title">Change password</h3>
          <label class="field">
            <span class="field-label">Current password</span>
            <input v-model="pw.old" class="field-input" type="password" />
          </label>
          <label class="field">
            <span class="field-label">New password</span>
            <input v-model="pw.next" class="field-input" type="password" autocomplete="new-password" />
          </label>
          <label class="field">
            <span class="field-label">Confirm new password</span>
            <input v-model="pw.confirm" class="field-input" type="password" autocomplete="new-password" />
          </label>
          <div class="actions">
            <span v-if="pwMsg" class="ok-text">{{ pwMsg }}</span>
            <span v-if="pwError" class="form-error">{{ pwError }}</span>
            <button class="btn-primary" :disabled="pwSaving" @click="submitPassword">
              {{ pwSaving ? 'Saving...' : 'Update password' }}
            </button>
          </div>
        </section>

        <div class="logout-area">
          <button class="btn-danger" @click="onLogout">Log out</button>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup>
import { reactive, ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { authState, changePassword, logout } from '@/utils/auth.js'
import { confirmDialog } from '@/utils/confirm.js'
import { reloadConfig } from '@/utils/config.js'
import { fetchProfile, updateProfile } from '@/utils/api.js'

const router = useRouter()
const loading = ref(true)
const error = ref('')
const saving = ref(false)
const saveMsg = ref('')
const saveError = ref('')

const pw = reactive({ old: '', next: '', confirm: '' })
const pwSaving = ref(false)
const pwMsg = ref('')
const pwError = ref('')

const form = reactive({
  display_name: '',
  gender: '',
  birthday: '',
  description: '',
})

const usage = reactive({
  total_tokens: 0,
  last_24h_tokens: 0,
})

const tokenLimit = ref(0)

const user = authState.user

function formatTokens(value) {
  return Number(value || 0).toLocaleString('en-US')
}

function formatLimit(value) {
  const n = Number(value || 0)
  return n > 0 ? n.toLocaleString('en-US') : 'unlimited'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await fetchProfile()
    form.display_name = data?.display_name || ''
    form.gender = data?.gender || ''
    form.birthday = data?.birthday || ''
    form.description = data?.description || ''
    usage.total_tokens = data?.total_tokens || 0
    usage.last_24h_tokens = data?.last_24h_tokens || 0
    tokenLimit.value = data?.token_limit_effective || 0
  } catch (e) {
    error.value = `Load failed: ${e?.message || e}`
  } finally {
    loading.value = false
  }
}

async function saveProfile() {
  saving.value = true
  saveMsg.value = ''
  saveError.value = ''
  try {
    await updateProfile({
      display_name: form.display_name,
      gender: form.gender,
      birthday: form.birthday,
      description: form.description,
    })
    saveMsg.value = 'Saved.'
  } catch (e) {
    saveError.value = `Save failed: ${e?.message || e}`
  } finally {
    saving.value = false
  }
}

async function submitPassword() {
  pwMsg.value = ''
  pwError.value = ''
  if (!pw.next) {
    pwError.value = 'New password is required'
    return
  }
  if (pw.next !== pw.confirm) {
    pwError.value = 'Passwords do not match'
    return
  }
  pwSaving.value = true
  try {
    await changePassword(pw.old, pw.next)
    pw.old = ''
    pw.next = ''
    pw.confirm = ''
    pwMsg.value = 'Password updated.'
  } catch (e) {
    pwError.value = e?.message || 'Update failed'
  } finally {
    pwSaving.value = false
  }
}

onMounted(load)

async function onLogout() {
  const confirmed = await confirmDialog({
    title: 'Log out',
    message: 'Are you sure you want to log out?',
    confirmText: 'Log out',
    danger: true,
  })
  if (!confirmed) return
  await logout()
  await reloadConfig()
  router.replace('/')
}
</script>

<style scoped>
.profile-page {
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.page-header {
  display: flex;
  align-items: center;
  padding: 16px 24px;
  border-bottom: 1px solid var(--border-color);
  background: var(--bg-secondary);
  flex-shrink: 0;
}

.page-header-left {
  display: flex;
  align-items: center;
  gap: 16px;
}

.page-header-left h2 {
  font-size: 18px;
  color: var(--text-primary);
}

.back-link {
  color: var(--accent-blue);
  text-decoration: none;
  font-size: 14px;
}

.page-body {
  flex: 1;
  padding: 16px 24px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 640px;
}

.card {
  background: var(--bg-secondary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.card-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--accent-cyan);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.readonly-row {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
  color: var(--text-secondary);
}

.readonly-row strong {
  color: var(--text-primary);
  font-weight: 500;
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
  padding: 8px 12px;
  background: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-size: 13px;
  outline: none;
  font-family: var(--font-sans);
}

.field-input:focus {
  border-color: var(--accent-blue);
}

.actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.btn-primary {
  margin-left: auto;
  padding: 8px 16px;
  background: var(--accent-blue);
  color: #fff;
  border: none;
  border-radius: var(--radius-sm);
  font-size: 13px;
  cursor: pointer;
}

.btn-primary:disabled {
  opacity: 0.6;
  cursor: default;
}

.logout-area {
  margin-top: 8px;
  padding-top: 16px;
  border-top: 1px solid var(--border-color);
}

.btn-danger {
  width: 100%;
  padding: 10px 16px;
  background: transparent;
  color: var(--accent-red);
  border: 1px solid var(--accent-red);
  border-radius: var(--radius-sm);
  font-size: 13px;
  cursor: pointer;
  transition: background 0.2s, color 0.2s;
}

.btn-danger:hover {
  background: var(--accent-red);
  color: #fff;
}

.ok-text {
  font-size: 13px;
  color: var(--accent-green, #3fb950);
}

.form-error {
  font-size: 13px;
  color: var(--accent-red);
}

.loading-text,
.error-text {
  padding: 24px;
  text-align: center;
  color: var(--text-muted);
}

.error-text {
  color: var(--accent-red);
}
</style>
