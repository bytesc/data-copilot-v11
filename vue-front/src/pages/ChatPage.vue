<template>
  <div class="content-row">
    <aside class="left-panel" :class="{ collapsed: isPanelCollapsed }">
      <div class="panel-toggle" @click="toggleLeftPanel" title="Toggle left panel">
        <span class="panel-toggle-icon">☰</span>
        <span class="panel-toggle-arrow">{{ isPanelCollapsed ? '▶' : '◀' }}</span>
      </div>
      <LeftPanel
        v-if="!isPanelCollapsed"
        :session-id="chat.sessionId.value"
        :is-running="chat.isRunning.value"
        :server-url="chat.serverUrl.value"
        @resume-session="showResume = true"
        @new-session="chat.reset()"
      />
    </aside>

    <main class="chat-area">
      <ChatArea ref="chatAreaRef" :chat="chat" />
    </main>

    <aside class="right-panel" :class="{ collapsed: isRightPanelCollapsed }">
      <div class="panel-toggle right" @click="toggleRightPanel" title="Toggle right panel">
        <span class="panel-toggle-icon">📄</span>
        <span class="panel-toggle-arrow">{{ isRightPanelCollapsed ? '◀' : '▶' }}</span>
      </div>
      <RightPanel
        v-if="!isRightPanelCollapsed"
        :files="chat.generatedFiles.value"
        :is-running="chat.isRunning.value || yamlBusy"
        :is-doc-generating="chat.docGenerating.value"
        @generate-doc="chat.generateDocumentUnified()"
        @generate-doc-unified="chat.generateDocument()"
        @generate-yaml-doc="onYamlDoc"
        @open-blackboard="showBlackboard = true"
      />
    </aside>

    <button class="edge-toggle edge-left" type="button" :class="{ active: !isPanelCollapsed }" aria-label="Toggle left panel" @click="toggleLeftPanel">
      <span class="panel-toggle-icon">☰</span>
      <span class="panel-toggle-arrow">{{ isPanelCollapsed ? '▶' : '◀' }}</span>
    </button>
    <button class="edge-toggle edge-right" type="button" :class="{ active: !isRightPanelCollapsed }" aria-label="Toggle right panel" @click="toggleRightPanel">
      <span class="panel-toggle-icon">📄</span>
      <span class="panel-toggle-arrow">{{ isRightPanelCollapsed ? '◀' : '▶' }}</span>
    </button>

    <div
      v-if="isMobile && (!isPanelCollapsed || !isRightPanelCollapsed)"
      class="panel-backdrop"
      @click="closePanels"
    ></div>

    <BlackboardModal
      v-if="showBlackboard"
      :board="chat.blackboard.value"
      @close="showBlackboard = false"
    />
    <ResumeModal
      v-if="showResume"
      :server-url="chat.serverUrl.value"
      @close="showResume = false"
      @resume="onResume"
    />
    <YamlOutlineModal
      v-if="showYamlOutline"
      :server-url="chat.serverUrl.value"
      :conversation-history="chat.conversationHistory.value"
      :session-id="chat.sessionId.value"
      @close="showYamlOutline = false"
      @files-updated="chat.generatedFiles.value.push($event)"
      @running="yamlBusy = $event"
      @send-yaml="onSendYaml"
    />
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useChat } from '@/composables/useChat.js'
import { fetchSessionHistory } from '@/utils/api.js'
import { showErrorToast } from '@/utils/toast.js'
import LeftPanel from '@/components/LeftPanel.vue'
import RightPanel from '@/components/RightPanel.vue'
import ChatArea from '@/components/ChatArea.vue'
import BlackboardModal from '@/components/BlackboardModal.vue'
import ResumeModal from '@/components/ResumeModal.vue'
import YamlOutlineModal from '@/components/YamlOutlineModal.vue'

const route = useRoute()
const router = useRouter()
const chatAreaRef = ref(null)
const chat = useChat()

function isMobileViewport() {
  return window.innerWidth <= 768
}

const isMobile = ref(isMobileViewport())
let lastMobile = isMobile.value
const isPanelCollapsed = ref(lastMobile)
const isRightPanelCollapsed = ref(lastMobile)
const showResume = ref(false)
const showYamlOutline = ref(false)
const showBlackboard = ref(false)
const yamlBusy = ref(false)

function syncPanelsWithViewport() {
  const mobile = isMobileViewport()
  isMobile.value = mobile
  if (mobile === lastMobile) return
  lastMobile = mobile
  if (mobile) {
    isPanelCollapsed.value = true
    isRightPanelCollapsed.value = true
  }
}

function closePanels() {
  isPanelCollapsed.value = true
  isRightPanelCollapsed.value = true
}

function toggleLeftPanel() {
  const opening = isPanelCollapsed.value
  isPanelCollapsed.value = !isPanelCollapsed.value
  if (opening && isMobile.value) isRightPanelCollapsed.value = true
}

function toggleRightPanel() {
  const opening = isRightPanelCollapsed.value
  isRightPanelCollapsed.value = !isRightPanelCollapsed.value
  if (opening && isMobile.value) isPanelCollapsed.value = true
}

onMounted(async () => {
  window.addEventListener('resize', syncPanelsWithViewport)
  const resumeId = Array.isArray(route.query.resume) ? route.query.resume[0] : route.query.resume
  if (resumeId) {
    await router.replace({ path: '/' })
    try {
      const data = await fetchSessionHistory(resumeId)
      chat.resumeSession(data)
    } catch (e) {
      showErrorToast(`Resume failed: ${e.message}`)
    }
  }
})
onUnmounted(() => {
  window.removeEventListener('resize', syncPanelsWithViewport)
})

function onResume(sessionData) {
  showResume.value = false
  chat.resumeSession(sessionData)
}

function onYamlDoc() {
  showYamlOutline.value = true
}

function onSendYaml(yamlContent) {
  showYamlOutline.value = false
  chatAreaRef.value?.setQuestion(yamlContent)
}
</script>