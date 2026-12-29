import { createRouter, createWebHistory } from 'vue-router'
import { configState, loadConfig } from '@/utils/config.js'
import { isAdmin, isAuthenticated } from '@/utils/auth.js'
import ChatPage from '@/pages/ChatPage.vue'
import DataPage from '@/pages/DataPage.vue'
import DataUploadPage from '@/pages/DataUploadPage.vue'
import BaseKnowledgePage from '@/pages/BaseKnowledgePage.vue'
import DataQueryGuidePage from '@/pages/DataQueryGuidePage.vue'
import BriefInfoPage from '@/pages/BriefInfoPage.vue'
import CommentManagePage from '@/pages/CommentManagePage.vue'
import GuideManagePage from '@/pages/GuideManagePage.vue'
import ToolsPage from '@/pages/ToolsPage.vue'
import KnowledgePage from '@/pages/KnowledgePage.vue'
import HistoryPage from '@/pages/HistoryPage.vue'
import ChatHistoryPage from '@/pages/ChatHistoryPage.vue'
import WebHistoryPage from '@/pages/WebHistoryPage.vue'
import LoginPage from '@/pages/LoginPage.vue'
import ForgotPasswordPage from '@/pages/ForgotPasswordPage.vue'
import UserManagePage from '@/pages/UserManagePage.vue'
import ProfilePage from '@/pages/ProfilePage.vue'

const routes = [
  { path: '/', name: 'chat', component: ChatPage },
  { path: '/login', name: 'login', component: LoginPage },
  {
    path: '/forgot-password',
    name: 'forgot-password',
    component: ForgotPasswordPage,
  },
  {
    path: '/profile',
    name: 'profile',
    component: ProfilePage,
    meta: { requiresAuth: true },
  },
  {
    path: '/users',
    name: 'users',
    component: UserManagePage,
    meta: { requiresAuth: true, requiresAdmin: true },
  },
  {
    path: '/history',
    component: HistoryPage,
    // History is login-only: guests are redirected to /login.
    meta: { requiresAuth: true },
    children: [
      { path: '', name: 'history', redirect: '/history/chat' },
      { path: 'chat', name: 'chat-history', component: ChatHistoryPage },
      { path: 'web', name: 'web-history', component: WebHistoryPage },
    ],
  },
  { path: '/web-access', redirect: '/history/web' },
  { path: '/tools', name: 'tools', component: ToolsPage },
  {
    path: '/data',
    component: DataPage,
    meta: { requiresAdmin: true },
    children: [
      { path: '', name: 'data-upload', component: DataUploadPage },
      { path: 'comments', name: 'comment-manage', component: CommentManagePage },
      { path: 'query-guide', name: 'data-query-guide', component: DataQueryGuidePage },
    ],
  },
  {
    path: '/knowledge',
    component: KnowledgePage,
    meta: { requiresAdmin: true },
    children: [
      { path: '', name: 'knowledge-redirect', redirect: '/knowledge/base-knowledge' },
      { path: 'base-knowledge', name: 'base-knowledge', component: BaseKnowledgePage },
      { path: 'brief-info', name: 'brief-info', component: BriefInfoPage },
      { path: 'guides', name: 'guide-manage', component: GuideManagePage },
    ],
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach(async (to) => {
  await loadConfig()
  // Auth disabled (guest mode): no login, profile or user-management routes.
  if (
    configState.enable_auth === false &&
    (to.path === '/login' ||
      to.path === '/forgot-password' ||
      to.path === '/profile' ||
      to.path === '/users')
  ) {
    return { path: '/' }
  }
  // Already authenticated: the login page is strictly for signing in. Bounce
  // away so this browser stays on a single account (log out first to switch).
  if (
    configState.enable_auth !== false &&
    to.path === '/login' &&
    isAuthenticated()
  ) {
    return { path: '/' }
  }
  // Guests disallowed (allow_guest=false): force login before anything else.
  if (
    configState.enable_auth !== false &&
    configState.allow_guest === false &&
    to.path !== '/login' &&
    to.path !== '/forgot-password' &&
    !isAuthenticated()
  ) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  // Login/admin gates apply only when authentication is enabled. With
  // enable_auth=false the backend reverts to the pre-auth (guest) behaviour, so
  // the history/read pages stay reachable (the auth-only pages above were already
  // redirected away); /data and /knowledge remain governed by enable_edit below.
  if (configState.enable_auth !== false) {
    if (to.meta.requiresAuth && !isAuthenticated()) {
      return { path: '/login', query: { redirect: to.fullPath } }
    }
    if (to.meta.requiresAdmin && !isAdmin()) {
      return { path: '/' }
    }
  }
  if (
    !configState.enable_edit &&
    (to.path.startsWith('/data') || to.path.startsWith('/knowledge'))
  ) {
    return { path: '/' }
  }
  return true
})

export default router
