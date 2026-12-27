<template>
  <div class="app-container">
    <nav class="top-nav">
      <button
        class="nav-toggle"
        type="button"
        :aria-expanded="navOpen"
        aria-label="Toggle navigation menu"
        @click="navOpen = !navOpen"
      >☰</button>

      <div class="nav-brand">
        <router-link to="/" class="nav-logo" @click="navOpen = false">Data-Copilot</router-link>
      </div>
      <div class="nav-links">
        <router-link to="/" class="nav-link" active-class="nav-link-active">
          <span class="nav-icon">💬</span> Chat
        </router-link>
        <router-link to="/history" class="nav-link" active-class="nav-link-active">
          <span class="nav-icon">🕘</span> History
        </router-link>
        <router-link v-if="enableBaseKnowledge && enableEdit" to="/knowledge" class="nav-link" active-class="nav-link-active">
          <span class="nav-icon">📖</span> Knowledge
        </router-link>
        <router-link v-if="enableEdit" to="/data" class="nav-link" active-class="nav-link-active">
          <span class="nav-icon">📊</span> Data
        </router-link>
        <router-link to="/tools" class="nav-link" active-class="nav-link-active">
          <span class="nav-icon">🔧</span> Tools
        </router-link>
        <router-link v-if="admin" to="/users" class="nav-link" active-class="nav-link-active">
          <span class="nav-icon">👥</span> Users
        </router-link>
      </div>
      <div v-if="authEnabled" class="nav-account">
        <template v-if="authenticated">
          <router-link to="/profile" class="nav-link" active-class="nav-link-active">
            <span class="nav-icon">👤</span> {{ username || 'Profile' }}
          </router-link>
          <button class="nav-link nav-btn nav-logout" @click="onLogout">Logout</button>
        </template>
        <router-link v-else to="/login" class="nav-link" active-class="nav-link-active">
          <span class="nav-icon">🔑</span> Login
        </router-link>
      </div>

      <button class="theme-toggle" :title="isDark ? '切换到亮色主题' : '切换到暗色主题'" @click="toggleTheme">
        <svg v-if="isDark" viewBox="0 0 24 24">
          <circle cx="12" cy="12" r="4"></circle>
          <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"></path>
        </svg>
        <svg v-else viewBox="0 0 24 24">
          <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>
        </svg>
      </button>

      <div class="nav-menu" :class="{ open: navOpen }">
        <router-link to="/" class="nav-link nav-menu-link" active-class="nav-link-active" @click="navOpen = false">
          <span class="nav-icon">💬</span> Chat
        </router-link>
        <router-link to="/history" class="nav-link nav-menu-link" active-class="nav-link-active" @click="navOpen = false">
          <span class="nav-icon">🕘</span> History
        </router-link>
        <router-link v-if="enableBaseKnowledge && enableEdit" to="/knowledge" class="nav-link nav-menu-link" active-class="nav-link-active" @click="navOpen = false">
          <span class="nav-icon">📖</span> Knowledge
        </router-link>
        <router-link v-if="enableEdit" to="/data" class="nav-link nav-menu-link" active-class="nav-link-active" @click="navOpen = false">
          <span class="nav-icon">📊</span> Data
        </router-link>
        <router-link to="/tools" class="nav-link nav-menu-link" active-class="nav-link-active" @click="navOpen = false">
          <span class="nav-icon">🔧</span> Tools
        </router-link>
        <router-link v-if="admin" to="/users" class="nav-link nav-menu-link" active-class="nav-link-active" @click="navOpen = false">
          <span class="nav-icon">👥</span> Users
        </router-link>

        <div v-if="authEnabled" class="nav-menu-account">
          <template v-if="authenticated">
            <router-link to="/profile" class="nav-link nav-menu-link" active-class="nav-link-active" @click="navOpen = false">
              <span class="nav-icon">👤</span> {{ username || 'Profile' }}
            </router-link>
            <button class="nav-link nav-btn nav-menu-link" @click="navOpen = false; onLogout()">Logout</button>
          </template>
          <router-link v-else to="/login" class="nav-link nav-menu-link" active-class="nav-link-active" @click="navOpen = false">
            <span class="nav-icon">🔑</span> Login
          </router-link>
        </div>
      </div>
    </nav>

    <div v-if="navOpen" class="nav-backdrop" @click="navOpen = false"></div>

    <div class="page-content">
      <router-view />
    </div>

    <IcpArea />
    <ToastHost />
    <ConfirmDialog />
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { configState, loadConfig, reloadConfig } from '@/utils/config.js'
import { authState, isAuthenticated, isAdmin, logout } from '@/utils/auth.js'
import { confirmDialog } from '@/utils/confirm.js'
import IcpArea from '@/components/IcpArea.vue'
import ToastHost from '@/components/ToastHost.vue'
import ConfirmDialog from '@/components/ConfirmDialog.vue'

const router = useRouter()
const isDark = ref(true)
const navOpen = ref(false)

const enableBaseKnowledge = computed(() => configState.enable_base_knowledge)
const enableEdit = computed(() => configState.enable_edit)
const authenticated = computed(() => isAuthenticated())
const admin = computed(() => isAdmin())
const username = computed(() => authState.user?.username || '')
const authEnabled = computed(() => configState.enable_auth !== false)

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

function applyTheme() {
  const theme = isDark.value ? 'dark' : 'light'
  document.documentElement.setAttribute('data-theme', theme)
  localStorage.setItem('theme', theme)
}

function toggleTheme() {
  isDark.value = !isDark.value
  applyTheme()
}

onMounted(async () => {
  const saved = localStorage.getItem('theme')
  isDark.value = saved !== 'light'
  applyTheme()

  await loadConfig()
})
</script>

<style scoped>
.top-nav {
  display: flex;
  align-items: center;
  gap: 24px;
  padding: 0 24px;
  height: 48px;
  background: var(--bg-secondary);
  border-bottom: 1px solid var(--border-color);
  flex-shrink: 0;
  overflow-x: auto;
  scrollbar-width: none;
}

.top-nav::-webkit-scrollbar {
  display: none;
}

.nav-brand {
  display: flex;
  align-items: center;
}

.nav-logo {
  font-size: 16px;
  font-weight: 700;
  color: var(--text-primary);
  text-decoration: none;
}

.nav-links {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 1;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
}

.nav-links::-webkit-scrollbar {
  display: none;
}

.nav-link {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  border-radius: var(--radius-sm);
  color: var(--text-secondary);
  text-decoration: none;
  font-size: 13px;
  transition: all 0.2s;
  white-space: nowrap;
  flex-shrink: 0;
}

.nav-link:hover {
  color: var(--text-primary);
  background: var(--bg-hover);
}

.nav-link-active {
  color: var(--accent-blue);
  background: var(--bg-tertiary);
}

.nav-icon {
  font-size: 14px;
}

.nav-account {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.nav-btn {
  background: none;
  border: none;
  font-family: inherit;
  cursor: pointer;
}

.nav-toggle {
  display: none;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 40px;
  background: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  color: var(--text-secondary);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
  flex-shrink: 0;
  transition: background 0.2s, color 0.2s;
}

.nav-toggle:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.nav-menu {
  display: none;
}

.nav-backdrop {
  display: none;
}

.page-content {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  min-height: 0;
}

@media (max-width: 768px) {
  .top-nav {
    position: relative;
    padding: 0 12px;
    gap: 8px;
    overflow: visible;
  }

  .nav-toggle {
    display: flex;
  }

  .nav-links,
  .nav-account {
    display: none;
  }

  .nav-logo {
    font-size: 14px;
    flex-shrink: 0;
  }

  .nav-link {
    padding: 6px 10px;
    font-size: 12px;
  }

  .nav-logout {
    display: none;
  }

  .theme-toggle {
    margin-left: auto;
  }

  .nav-menu {
    display: flex;
    flex-direction: column;
    gap: 2px;
    position: absolute;
    top: 100%;
    left: 0;
    right: 0;
    padding: 8px;
    background: var(--bg-secondary);
    border-bottom: 1px solid var(--border-color);
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.4);
    transform: translateY(-8px);
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transition: transform 0.2s ease, opacity 0.2s ease, visibility 0.2s;
    z-index: 70;
  }

  .nav-menu.open {
    transform: translateY(0);
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
  }

  .nav-menu-link {
    width: 100%;
    min-height: 44px;
    padding: 12px 14px;
    font-size: 14px;
    justify-content: flex-start;
  }

  .nav-menu-account {
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin-top: 6px;
    padding-top: 6px;
    border-top: 1px solid var(--border-color);
  }

  .nav-backdrop {
    display: block;
    position: fixed;
    top: 48px;
    left: 0;
    right: 0;
    bottom: 0;
    background: rgba(0, 0, 0, 0.45);
    z-index: 65;
  }
}
</style>