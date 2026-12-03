<template>
  <div class="users-page">
    <div class="page-header">
      <div class="page-header-left">
        <router-link to="/" class="back-link">← Back</router-link>
        <h2>User Management</h2>
      </div>
      <button class="btn-secondary" @click="load" :disabled="loading">Refresh</button>
    </div>

    <div class="page-body">
      <section class="card create-card">
        <h3 class="card-title">Create user</h3>
        <div class="create-grid">
          <input v-model.trim="create.username" class="field-input" placeholder="username" />
          <input v-model.trim="create.email" class="field-input" placeholder="email" />
          <input v-model="create.password" class="field-input" type="password" placeholder="password" />
          <select v-model="create.role" class="field-input">
            <option value="user">user</option>
            <option value="admin">admin</option>
          </select>
          <input v-model.trim="create.display_name" class="field-input" placeholder="display name" />
          <input v-model.trim="create.gender" class="field-input" placeholder="gender" />
          <input v-model.trim="create.birthday" class="field-input" placeholder="birthday" />
          <input v-model.trim="create.description" class="field-input" placeholder="description" />
        </div>
        <div class="actions">
          <span v-if="createMsg" class="form-error">{{ createMsg }}</span>
          <button class="btn-primary" :disabled="creating" @click="submitCreate">
            {{ creating ? 'Creating...' : 'Create' }}
          </button>
        </div>
      </section>

      <div v-if="loading" class="loading-text">Loading...</div>
      <div v-else-if="error" class="error-text">{{ error }}</div>
      <div v-else class="table-wrap">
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
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="u in users" :key="u.uid">
              <td>{{ u.username }}</td>
              <td>{{ u.email }}</td>
              <td>{{ u.role }}</td>
              <td>
                <span :class="['badge', u.status === 'disabled' ? 'badge-off' : 'badge-on']">
                  {{ u.status }}
                </span>
              </td>
              <td>{{ u.display_name || '—' }}</td>
              <td>{{ u.gender || '—' }}</td>
              <td>{{ u.birthday || '—' }}</td>
              <td class="row-actions">
                <button class="mini" @click="toggleRole(u)">
                  {{ u.role === 'admin' ? 'Make user' : 'Make admin' }}
                </button>
                <button class="mini" @click="toggleStatus(u)">
                  {{ u.status === 'disabled' ? 'Enable' : 'Disable' }}
                </button>
                <button class="mini" @click="resetPassword(u)">Reset PW</button>
                <button class="mini danger" @click="removeUser(u)">Delete</button>
              </td>
            </tr>
            <tr v-if="users.length === 0">
              <td colspan="8" class="empty-text">No users</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup>
import { reactive, ref, onMounted } from 'vue'
import {
  createAdminUser,
  deleteAdminUser,
  fetchAdminUsers,
  resetAdminPassword,
  setAdminRole,
  setAdminStatus,
} from '@/utils/api.js'
import { showErrorToast } from '@/utils/toast.js'

const users = ref([])
const loading = ref(true)
const error = ref('')
const creating = ref(false)
const createMsg = ref('')

const create = reactive({
  username: '',
  email: '',
  password: '',
  role: 'user',
  display_name: '',
  gender: '',
  birthday: '',
  description: '',
})

function fail(e) {
  const message = e?.payload?.detail || e?.message || 'Request failed'
  showErrorToast(message)
  return message
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    users.value = await fetchAdminUsers()
  } catch (e) {
    error.value = fail(e)
  } finally {
    loading.value = false
  }
}

async function submitCreate() {
  createMsg.value = ''
  if (!create.username || !create.email || !create.password) {
    createMsg.value = 'username, email and password are required'
    return
  }
  creating.value = true
  try {
    await createAdminUser({ ...create })
    Object.assign(create, {
      username: '',
      email: '',
      password: '',
      role: 'user',
      display_name: '',
      gender: '',
      birthday: '',
      description: '',
    })
    await load()
  } catch (e) {
    createMsg.value = fail(e)
  } finally {
    creating.value = false
  }
}

async function toggleRole(u) {
  try {
    await setAdminRole(u.uid, u.role === 'admin' ? 'user' : 'admin')
    await load()
  } catch (e) {
    fail(e)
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

async function resetPassword(u) {
  const password = window.prompt(`New password for "${u.username}" (min 8 chars):`)
  if (!password) return
  try {
    await resetAdminPassword(u.uid, password)
    window.alert('Password reset. The user must change it on next login.')
  } catch (e) {
    fail(e)
  }
}

async function removeUser(u) {
  if (!window.confirm(`Delete user "${u.username}"? This cannot be undone.`)) return
  try {
    await deleteAdminUser(u.uid)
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

.back-link {
  color: var(--accent-blue);
  text-decoration: none;
  font-size: 14px;
}

.page-body {
  flex: 1;
  padding: 16px 24px;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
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

.create-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 10px;
}

.field-input {
  padding: 8px 12px;
  background: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-size: 13px;
  outline: none;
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

.btn-secondary {
  padding: 6px 14px;
  background: var(--bg-tertiary);
  color: var(--text-primary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  font-size: 13px;
  cursor: pointer;
}

.table-wrap {
  overflow-x: auto;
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

.form-error {
  font-size: 13px;
  color: var(--accent-red);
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
</style>
