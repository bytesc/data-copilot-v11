import { reactive } from 'vue'

export const confirmState = reactive({
  visible: false,
  title: '',
  message: '',
  detail: '',
  confirmText: 'Confirm',
  cancelText: 'Cancel',
  danger: true,
})

let _resolve = null

export function confirmDialog(options = {}) {
  if (_resolve) {
    _resolve(false)
    _resolve = null
  }
  confirmState.title = options.title || 'Please confirm'
  confirmState.message = options.message || ''
  confirmState.detail = options.detail || ''
  confirmState.confirmText = options.confirmText || 'Confirm'
  confirmState.cancelText = options.cancelText || 'Cancel'
  confirmState.danger = options.danger !== false
  confirmState.visible = true
  return new Promise((resolve) => {
    _resolve = resolve
  })
}

export function resolveConfirm(value) {
  const resolve = _resolve
  _resolve = null
  confirmState.visible = false
  if (resolve) resolve(!!value)
}
