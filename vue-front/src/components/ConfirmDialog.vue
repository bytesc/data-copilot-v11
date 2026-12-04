<template>
  <Transition name="confirm-fade">
    <div
      v-if="confirmState.visible"
      class="confirm-overlay"
      @click.self="onCancel"
    >
      <div class="confirm-panel" role="dialog" aria-modal="true">
        <h3 class="confirm-title">{{ confirmState.title }}</h3>
        <div class="confirm-body">
          <p v-if="confirmState.message" class="confirm-message">{{ confirmState.message }}</p>
          <p v-if="confirmState.detail" class="confirm-detail">{{ confirmState.detail }}</p>
        </div>
        <div class="confirm-actions">
          <button class="confirm-btn confirm-cancel" type="button" @click="onCancel">
            {{ confirmState.cancelText }}
          </button>
          <button
            class="confirm-btn"
            :class="confirmState.danger ? 'confirm-danger' : 'confirm-primary'"
            type="button"
            @click="onConfirm"
          >
            {{ confirmState.confirmText }}
          </button>
        </div>
      </div>
    </div>
  </Transition>
</template>

<script setup>
import { onMounted, onBeforeUnmount } from 'vue'
import { confirmState, resolveConfirm } from '@/utils/confirm.js'

function onConfirm() {
  resolveConfirm(true)
}

function onCancel() {
  resolveConfirm(false)
}

function onKeydown(event) {
  if (!confirmState.visible) return
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopImmediatePropagation()
    onCancel()
  } else if (event.key === 'Enter') {
    event.preventDefault()
    event.stopImmediatePropagation()
    onConfirm()
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown, true))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown, true))
</script>

<style scoped>
.confirm-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.55);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 5000;
  padding: 24px;
}

.confirm-panel {
  width: 420px;
  max-width: 92vw;
  background: var(--bg-secondary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius);
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.4);
  overflow: hidden;
}

.confirm-title {
  font-size: 16px;
  color: var(--text-primary);
  padding: 16px 20px;
  border-bottom: 1px solid var(--border-color);
}

.confirm-body {
  padding: 18px 20px;
}

.confirm-message {
  margin: 0;
  font-size: 14px;
  line-height: 1.5;
  color: var(--text-primary);
  word-break: break-word;
}

.confirm-detail {
  margin: 10px 0 0;
  font-size: 13px;
  line-height: 1.5;
  color: var(--text-muted);
  word-break: break-word;
}

.confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 20px;
  border-top: 1px solid var(--border-color);
}

.confirm-btn {
  padding: 8px 16px;
  border-radius: var(--radius-sm);
  font-size: 13px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: opacity 0.2s;
}

.confirm-cancel {
  background: var(--bg-tertiary);
  color: var(--text-primary);
  border-color: var(--border-color);
}

.confirm-cancel:hover {
  background: var(--bg-hover);
}

.confirm-danger {
  background: var(--accent-red);
  color: #fff;
}

.confirm-primary {
  background: var(--accent-blue);
  color: #fff;
}

.confirm-danger:hover,
.confirm-primary:hover {
  opacity: 0.88;
}

.confirm-fade-enter-active,
.confirm-fade-leave-active {
  transition: opacity 0.15s ease;
}

.confirm-fade-enter-from,
.confirm-fade-leave-to {
  opacity: 0;
}

@media (max-width: 768px) {
  .confirm-panel {
    width: 95vw;
    max-width: 95vw;
  }
}
</style>
