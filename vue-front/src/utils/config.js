import { reactive, watch } from 'vue'
import { ensureFreshToken } from './auth.js'

export const configState = reactive({
  enable_mcp: true,
  enable_base_knowledge: true,
  enable_web_search: true,
  enable_fetch_url: true,
  enable_target_knowledge: false,
  enable_edit: true,
  enable_auth: true,
  allow_guest: true,
  // Email-registration verification capability, relayed from the authserver via
  // the backend's /api/config. Drives whether the register form shows the code
  // field. Default OFF so the pre-verification UI is used until told otherwise.
  email_verification: { enabled: false, code_ttl_seconds: 600 },
  role: 'anonymous',
  is_admin: false,
  username: '',
  models: [],
  current_model: '',
  current_reasoning_effort: '',
  current_style: '',
  use_images: false,
  max_steps: 0,
  _loaded: false,
})

const STORAGE_KEY = 'data-copilot-llm-config'

function storageGet(key) {
  try {
    return localStorage.getItem(key)
  } catch (_) {
    return null
  }
}

function storageSet(key, value) {
  try {
    localStorage.setItem(key, String(value))
  } catch (_) {
    /* ignore */
  }
}

function normalizeModels(models) {
  if (!Array.isArray(models)) return []
  return models.map(m => ({
    id: m?.id || '',
    name: m?.name || '',
    model: m?.model || '',
    reasoning_effort_options: Array.isArray(m?.reasoning_effort_options)
      ? [...m.reasoning_effort_options]
      : [],
    style_options: Array.isArray(m?.style_options) ? [...m.style_options] : [],
    supports_images: !!m?.supports_images,
  }))
}

function normalizeEmailVerification(value) {
  if (!value || typeof value !== 'object') {
    return { enabled: false, code_ttl_seconds: 600 }
  }
  const ttl = Number(value.code_ttl_seconds)
  return {
    enabled: value.enabled === true,
    code_ttl_seconds: Number.isFinite(ttl) && ttl > 0 ? ttl : 600,
  }
}

function normalizeSelection(selection) {
  if (!selection || typeof selection !== 'object') return null
  const model = typeof selection.model === 'string' ? selection.model : ''
  if (!model) return null
  return {
    model,
    reasoning_effort:
      typeof selection.reasoning_effort === 'string' ? selection.reasoning_effort : '',
    style: typeof selection.style === 'string' ? selection.style : '',
    use_images:
      typeof selection.use_images === 'boolean' ? selection.use_images : null,
  }
}

function readStored() {
  try {
    const raw = storageGet(STORAGE_KEY)
    if (raw) {
      const data = JSON.parse(raw)
      if (data && typeof data === 'object') {
        return {
          models: normalizeModels(data.models),
          selected: normalizeSelection(data.selected),
        }
      }
    }
  } catch (_) {
    /* ignore */
  }
  return { models: [], selected: null }
}

function findModel(models, modelId) {
  return models.find(m => m.id === modelId)
}

function defaultSelection(models) {
  const model = models[0]
  return {
    model: model?.id || '',
    reasoning_effort: model?.reasoning_effort_options?.[0] || '',
    style: '',
    use_images: !!model?.supports_images,
  }
}

function isSelectionValid(selection, models) {
  if (!selection) return false
  const model = findModel(models, selection.model)
  if (!model) return false
  if (
    selection.reasoning_effort !== '' &&
    !model.reasoning_effort_options.includes(selection.reasoning_effort)
  ) {
    return false
  }
  if (selection.style !== '' && !model.style_options.includes(selection.style)) {
    return false
  }
  if (selection.use_images === true && !model.supports_images) {
    return false
  }
  return true
}

function resolveSelection(selection, models) {
  return isSelectionValid(selection, models) ? selection : defaultSelection(models)
}

function applySelection(selection) {
  configState.current_model = selection.model
  configState.current_reasoning_effort = selection.reasoning_effort
  configState.current_style = selection.style
  const model = findModel(configState.models, selection.model)
  configState.use_images = model?.supports_images
    ? selection.use_images !== false
    : false
}

function saveStore() {
  storageSet(
    STORAGE_KEY,
    JSON.stringify({
      models: normalizeModels(configState.models),
      selected: {
        model: configState.current_model,
        reasoning_effort: configState.current_reasoning_effort || '',
        style: configState.current_style || '',
        use_images: !!configState.use_images,
      },
    }),
  )
}

const initialStore = readStored()
configState.models = initialStore.models
applySelection(resolveSelection(initialStore.selected, initialStore.models))

let _persistEnabled = true

watch(
  () => [
    configState.current_model,
    configState.current_reasoning_effort,
    configState.current_style,
    configState.use_images,
  ],
  () => {
    if (_persistEnabled) saveStore()
  },
  { flush: 'sync' },
)

let _loadPromise = null

export async function loadConfig() {
  if (configState._loaded) return configState
  if (_loadPromise) return _loadPromise
  _loadPromise = (async () => {
    configState._loaded = true
    try {
      // ``/api/config`` derives role/is_admin/enable_edit from the caller's
      // access token. If that token is missing or expired, the backend answers
      // 200 with the anonymous payload (is_admin=false, enable_edit=false), which
      // hides the admin-only navigation until the page is reloaded. Refresh the
      // token first so this one-shot config fetch always sees a valid token.
      await ensureFreshToken()
      const res = await fetch('/api/config')
      if (res.ok) {
        const cfg = await res.json()
        const backendModels = normalizeModels(cfg.models)
        const stored = readStored()
        const listChanged =
          stored.models.length > 0 &&
          JSON.stringify(stored.models) !== JSON.stringify(backendModels)
        const selection = listChanged
          ? defaultSelection(backendModels)
          : resolveSelection(stored.selected, backendModels)

        _persistEnabled = false
        try {
          Object.assign(configState, cfg)
          configState.models = backendModels
          configState.email_verification = normalizeEmailVerification(cfg.email_verification)
          applySelection(selection)
        } finally {
          _persistEnabled = true
        }
        saveStore()
      }
    } catch (_) {
      /* ignore */
    }
    return configState
  })()
  try {
    return await _loadPromise
  } finally {
    _loadPromise = null
  }
}

export async function reloadConfig() {
  configState._loaded = false
  _loadPromise = null
  return loadConfig()
}

export const enableEdit = () => configState.enable_edit

export const emailVerificationEnabled = () =>
  configState.email_verification?.enabled === true

function currentModelConfig() {
  return findModel(configState.models, configState.current_model)
}

export async function selectModel(modelId) {
  const model = findModel(configState.models, modelId)
  if (!model) return false
  applySelection({
    model: model.id,
    reasoning_effort: model.reasoning_effort_options[0] || '',
    style: '',
    use_images: !!model.supports_images,
  })
  return true
}

export async function selectReasoningEffort(value) {
  const model = currentModelConfig()
  if (!model) return false
  const effort = value || ''
  if (effort && !model.reasoning_effort_options.includes(effort)) return false
  configState.current_reasoning_effort = effort
  return true
}

export async function selectStyle(value) {
  const model = currentModelConfig()
  if (!model) return false
  const style = value || ''
  if (style && !model.style_options.includes(style)) return false
  configState.current_style = style
  return true
}

export function selectUseImages(value) {
  const model = currentModelConfig()
  if (!model?.supports_images) {
    configState.use_images = false
    return false
  }
  configState.use_images = !!value
  return true
}

export function getSavedModelId() {
  return readStored().selected?.model || ''
}

export async function restoreSavedModel() {
  await loadConfig()
}
