<template>
  <div class="users-page">
    <div class="page-header">
      <div class="page-header-left">
        <router-link to="/" class="back-link">← Back</router-link>
        <h2>User Management</h2>
      </div>
      <div class="page-header-right">
        <button class="btn-secondary" @click="load" :disabled="loading">Refresh</button>
        <button class="btn-primary" @click="openCreate">+ Add user</button>
      </div>
    </div>

    <div class="page-body">
      <div v-if="loading" class="loading-text">Loading...</div>
      <div v-else-if="error" class="error-text">{{ error }}</div>
      <div v-else class="table-region">
        <div class="guest-summary">
          <span class="guest-label">Guest (游客)</span>
          <span class="guest-metric">Total tokens: <strong>{{ formatTokens(guest.total_tokens) }}</strong></span>
          <span class="guest-metric">Last 24h: <strong>{{ formatTokens(guest.last_24h_tokens) }}</strong></span>
        </div>
        <div class="table-wrap">
        <table class="users-table">
          <thead>
            <tr>
              <th>Username</th>
              <th>Email</th>
              <th>Role</th>
              <th>Status</th>
              <th>Display name</th>
              <th>Gender</th>
              <th>Birthday</th>
              <th>Total tokens</th>
              <th>Last 24h</th>
              <th>Token limit (24h)</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="u in users" :key="u.uid">
              <td>{{ u.username }}</td>
              <td>{{ u.email }}</td>
              <td><span class="role-tag">{{ u.role }}</span></td>
              <td>
                <span :class="['badge', u.status === 'disabled' ? 'badge-off' : 'badge-on']">
                  {{ u.status }}
                </span>
              </td>
              <td>{{ u.display_name || '—' }}</td>
              <td>{{ u.gender || '—' }}</td>
              <td>{{ u.birthday || '—' }}</td>
              <td class="num-cell">{{ formatTokens(u.total_tokens) }}</td>
              <td class="num-cell">{{ formatTokens(u.last_24h_tokens) }}</td>
              <td class="num-cell">{{ formatLimit(u.token_limit_effective) }}</td>
              <td class="row-actions">
                <button class="mini" @click="openEdit(u)">Edit</button>
                <button class="mini" @click="openPassword(u)">Reset PW</button>
                <button
                  v-if="u.uid !== currentUid"
                  class="mini"
                  @click="toggleStatus(u)"
                >
                  {{ u.status === 'disabled' ? 'Enable' : 'Disable' }}
                </button>
                <button
                  v-if="u.uid !== currentUid"
                  class="mini danger"
                  @click="openDelete(u)"
                >Delete</button>
              </td>
            </tr>
            <tr v-if="users.length === 0">
              <td colspan="11" class="empty-text">No users</td>
            </tr>
          </tbody>
        </table>
        </div>
      </div>
    </div>

    <!-- Create user -->
    <div v-if="dialog.type === 'create'" class="modal-overlay" @click.self="closeDialog">
      <div class="modal-content">
        <h3>Add user</h3>
        <div class="modal-body">
          <label class="field"><span class="field-label">Username</span>
            <input v-model.trim="form.username" class="field-input" /></label>
          <label class="field"><span class="field-label">Email</span>
            <input v-model.trim="form.email" class="field-input" type="email" /></label>
          <label class="field"><span class="field-label">Password</span>
            <input v-model="form.password" class="field-input" type="password" /></label>
          <label class="field"><span class="field-label">Confirm password</span>
            <input v-model="form.confirmPassword" class="field-input" type="password" /></label>
          <label class="field"><span class="field-label">Role (fixed after creation)</span>
            <select v-model="form.role" class="field-input">
              <option value="user">user</option>
              <option value="admin">admin</option>
            </select></label>
          <label class="field"><span class="field-label">Display name</span>
            <input v-model.trim="form.display_name" class="field-input" /></label>
          <div class="field-row">
            <label class="field"><span class="field-label">Gender</span>
              <input v-model.trim="form.gender" class="field-input" /></label>
            <label class="field"><span class="field-label">Birthday</span>
              <input v-model.trim="form.birthday" class="field-input" placeholder="YYYY-MM-DD" /></label>
          </div>
          <label class="field"><span class="field-label">Description</span>
            <textarea v-model="form.description" class="field-input" rows="3"></textarea></label>
          <div v-if="formError" class="form-error">{{ formError }}</div>
        </div>
        <div class="modal-actions">
          <button class="btn-secondary" @click="closeDialog">Cancel</button>
          <button class="btn-primary" :disabled="busy" @click="submitCreate">
            {{ busy ? 'Creating...' : 'Create' }}
          </button>
        </div>
      </div>
    </div>

    <!-- Edit user info -->
    <div v-if="dialog.type === 'edit'" class="modal-overlay" @click.self="closeDialog">
      <div class="modal-content">
        <h3>Edit user — {{ dialog.user?.username }}</h3>
        <div class="modal-body">
          <label class="field"><span class="field-label">Username</span>
            <input v-model.trim="form.username" class="field-input" /></label>
          <label class="field"><span class="field-label">Email</span>
            <input v-model.trim="form.email" class="field-input" type="email" /></label>
          <label class="field"><span class="field-label">Display name</span>
            <input v-model.trim="form.display_name" class="field-input" /></label>
          <div class="field-row">
            <label class="field"><span class="field-label">Gender</span>
              <input v-model.trim="form.gender" class="field-input" /></label>
            <label class="field"><span class="field-label">Birthday</span>
              <input v-model.trim="form.birthday" class="field-input" placeholder="YYYY-MM-DD" /></label>
          </div>
          <label class="field"><span class="field-label">Description</span>
            <textarea v-model="form.description" class="field-input" rows="3"></textarea></label>
          <label class="field"><span class="field-label">Token limit — rolling 24h (blank = leave unchanged; 0 = unlimited)</span>
            <input v-model="form.token_limit" class="field-input" type="number" min="0" step="1" placeholder="config default" /></label>
          <div class="usage-row"><span>Total tokens</span><strong>{{ formatTokens(dialog.user?.total_tokens) }}</strong></div>
          <div class="usage-row"><span>Last 24h</span><strong>{{ formatTokens(dialog.user?.last_24h_tokens) }}</strong></div>
          <div class="usage-row"><span>Effective limit</span><strong>{{ formatLimit(dialog.user?.token_limit_effective) }}</strong></div>
          <p class="hint">Role cannot be changed (user/admin identity is fixed). Token usage is read-only; the limit is enforced when the feature is enabled.</p>
          <div v-if="formError" class="form-error">{{ formError }}</div>
        </div>
        <div class="modal-actions">
          <button class="btn-secondary" @click="closeDialog">Cancel</button>
          <button class="btn-primary" :disabled="busy" @click="submitEdit">
            {{ busy ? 'Saving...' : 'Save' }}
          </button>
        </div>
      </div>
    </div>

    <!-- Reset password -->
    <div v-if="dialog.type === 'password'" class="modal-overlay" @click.self="closeDialog">
      <div class="modal-content">
        <h3>Reset password — {{ dialog.user?.username }}</h3>
        <div class="modal-body">
          <label class="field"><span class="field-label">New password (min 8 chars)</span>
            <input v-model="form.password" class="field-input" type="password" /></label>
          <label class="field"><span class="field-label">Confirm new password</span>
            <input v-model="form.confirmPassword" class="field-input" type="password" /></label>
          <p class="hint">The user must change it on next login.</p>
          <div v-if="formError" class="form-error">{{ formError }}</div>
        </div>
        <div class="modal-actions">
          <button class="btn-secondary" @click="closeDialog">Cancel</button>
          <button class="btn-primary" :disabled="busy" @click="submitPassword">
            {{ busy ? 'Saving...' : 'Reset' }}
          </button>
        </div>
      </div>
    </div>

    <!-- Delete confirm -->
    <div v-if="dialog.type === 'delete'" class="modal-overlay" @click.self="closeDialog">
      <div class="modal-content">
        <h3>Delete user</h3>
        <div class="modal-body">
          <p>Delete user <strong>{{ dialog.user?.username }}</strong>? This cannot be undone.</p>
          <div v-if="formError" class="form-error">{{ formError }}</div>
        </div>
        <div class="modal-actions">
          <button class="btn-secondary" @click="closeDialog">Cancel</button>
          <button class="btn-danger" :disabled="busy" @click="confirmDelete">
            {{ busy ? 'Deleting...' : 'Delete' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, reactive, ref, onMounted } from 'vue'
import {
  createAdminUser,
  deleteAdminUser,
  fetchAdminUsersPayload,
  resetAdminPassword,
  setAdminStatus,
  updateAdminUser,
} from '@/utils/api.js'
import { authState } from '@/utils/auth.js'
import { showErrorToast, showSuccessToast } from '@/utils/toast.js'

const users = ref([])
const guest = ref({ total_tokens: 0, last_24h_tokens: 0 })
const loading = ref(true)
const error = ref('')
const busy = ref(false)
const formError = ref('')

const currentUid = computed(() => authState.user?.uid || '')

const dialog = reactive({ type: '', user: null })

const form = reactive({
  username: '',
  email: '',
  password: '',
  confirmPassword: '',
  role: 'user',
  display_name: '',
  gender: '',
  birthday: '',
  description: '',
  token_limit: '',
})

function resetForm() {
  Object.assign(form, {
    username: '',
    email: '',
    password: '',
    confirmPassword: '',
    role: 'user',
    display_name: '',
    gender: '',
    birthday: '',
    description: '',
    token_limit: '',
  })
  formError.value = ''
}

function formatTokens(value) {
  return Number(value || 0).toLocaleString('en-US')
}

function formatLimit(value) {
  const n = Number(value || 0)
  return n > 0 ? n.toLocaleString('en-US') : 'unlimited'
}

function fail(e) {
  const message = e?.payload?.detail || e?.message || 'Request failed'
  showErrorToast(message)
  return message
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await fetchAdminUsersPayload()
    users.value = data.users || []
    guest.value = data.guest || { total_tokens: 0, last_24h_tokens: 0 }
  } catch (e) {
    error.value = fail(e)
  } finally {
    loading.value = false
  }
}

function openCreate() {
  resetForm()
  dialog.type = 'create'
  dialog.user = null
}

function openEdit(u) {
  resetForm()
  Object.assign(form, {
    username: u.username || '',
    email: u.email || '',
    display_name: u.display_name || '',
    gender: u.gender || '',
    birthday: u.birthday || '',
    description: u.description || '',
    token_limit: u.token_limit ?? '',
  })
  dialog.type = 'edit'
  dialog.user = u
}

function openPassword(u) {
  resetForm()
  dialog.type = 'password'
  dialog.user = u
}

function openDelete(u) {
  resetForm()
  dialog.type = 'delete'
  dialog.user = u
}

function closeDialog() {
  dialog.type = ''
  dialog.user = null
  formError.value = ''
}

async function submitCreate() {
  formError.value = ''
  if (!form.username || !form.email || !form.password) {
    formError.value = 'username, email and password are required'
    return
  }
  if (form.password !== form.confirmPassword) {
    formError.value = 'Passwords do not match'
    return
  }
  busy.value = true
  try {
    const { confirmPassword: _confirm, token_limit, ...payload } = form
    if (token_limit !== '' && token_limit != null) {
      payload.token_limit = Number(token_limit)
    }
    await createAdminUser({ ...payload })
    closeDialog()
    showSuccessToast('User created')
    await load()
  } catch (e) {
    formError.value = fail(e)
  } finally {
    busy.value = false
  }
}

async function submitEdit() {
  formError.value = ''
  busy.value = true
  try {
    await updateAdminUser(dialog.user.uid, {
      username: form.username,
      email: form.email,
      display_name: form.display_name,
      gender: form.gender,
      birthday: form.birthday,
      description: form.description,
      token_limit: form.token_limit === '' ? null : Number(form.token_limit),
    })
    closeDialog()
    showSuccessToast('User updated')
    await load()
  } catch (e) {
    formError.value = fail(e)
  } finally {
    busy.value = false
  }
}

async function submitPassword() {
  formError.value = ''
  if (!form.password || form.password.length < 8) {
    formError.value = 'Password must be at least 8 characters'
    return
  }
  if (form.password !== form.confirmPassword) {
    formError.value = 'Passwords do not match'
    return
  }
  busy.value = true
  try {
    await resetAdminPassword(dialog.user.uid, form.password)
    closeDialog()
    showSuccessToast('Password reset')
  } catch (e) {
    formError.value = fail(e)
  } finally {
    busy.value = false
  }
}

async function confirmDelete() {
  formError.value = ''
  busy.value = true
  try {
    await deleteAdminUser(dialog.user.uid)
    closeDialog()
    showSuccessToast('User deleted')
    await load()
  } catch (e) {
    formError.value = fail(e)
  } finally {
    busy.value = false
  }
}

async function toggleStatus(u) {
  try {
    await setAdminStatus(u.uid, u.status === 'disabled' ? 'active' : 'disabled')
    await load()
  } catch (e) {
    fail(e)
  }
}

onMounted(load)
</script>

<style scoped>
.users-page {
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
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

.page-header-right {
  display: flex;
  gap: 8px;
}

.back-link {
  color: var(--accent-blue);
  text-decoration: none;
  font-size: 14px;
}

.page-body {
  flex: 1;
  padding: 16px 24px;
  overflow: auto;
}

.table-wrap {
  overflow-x: auto;
}

.guest-summary {
  display: flex;
  align-items: center;
  gap: 20px;
  padding: 10px 12px;
  margin-bottom: 12px;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: var(--bg-secondary);
  font-size: 13px;
  color: var(--text-secondary);
}

.guest-label {
  font-weight: 600;
  color: var(--text-primary);
}

.guest-metric strong {
  color: var(--text-primary);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.users-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.users-table th,
.users-table td {
  text-align: left;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border-color);
  color: var(--text-secondary);
  white-space: nowrap;
}

.users-table th {
  color: var(--text-primary);
  font-weight: 600;
}

.num-cell {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.role-tag {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  background: var(--bg-tertiary);
  color: var(--text-primary);
}

.badge {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
}

.badge-on {
  background: rgba(63, 185, 80, 0.15);
  color: var(--accent-green, #3fb950);
}

.badge-off {
  background: rgba(248, 81, 73, 0.15);
  color: var(--accent-red);
}

.row-actions {
  display: flex;
  gap: 6px;
}

.mini {
  padding: 3px 8px;
  font-size: 11px;
  background: var(--bg-tertiary);
  color: var(--text-primary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.mini:hover {
  border-color: var(--accent-blue);
  color: var(--accent-blue);
}

.mini.danger:hover {
  border-color: var(--accent-red);
  color: var(--accent-red);
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 12px;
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

.field-row {
  display: flex;
  gap: 10px;
}

.field-row .field {
  flex: 1;
}

.hint {
  font-size: 12px;
  color: var(--text-muted);
  margin-top: 4px;
}

.usage-row {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
  color: var(--text-secondary);
  margin-top: 8px;
}

.usage-row strong {
  color: var(--text-primary);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.btn-primary,
.btn-secondary,
.btn-danger {
  padding: 8px 16px;
  border-radius: var(--radius-sm);
  font-size: 13px;
  cursor: pointer;
  border: 1px solid transparent;
}

.btn-primary {
  background: var(--accent-blue);
  color: #fff;
}

.btn-secondary {
  background: var(--bg-tertiary);
  color: var(--text-primary);
  border-color: var(--border-color);
}

.btn-danger {
  background: var(--accent-red);
  color: #fff;
}

.btn-primary:disabled,
.btn-danger:disabled {
  opacity: 0.6;
  cursor: default;
}

.form-error {
  font-size: 13px;
  color: var(--accent-red);
  margin-top: 6px;
}

.loading-text,
.empty-text {
  padding: 24px;
  text-align: center;
  color: var(--text-muted);
}

.error-text {
  padding: 24px;
  text-align: center;
  color: var(--accent-red);
}

.modal-content {
  width: 480px;
  max-width: 92vw;
}
</style>
