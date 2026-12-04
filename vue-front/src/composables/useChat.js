import { ref, reactive, computed } from 'vue'
import {
  thinkStream, actionStream, actStream, observeStream,
  fetchGeneratedFiles, generateDocumentStream, generateDocumentUnifiedStream,
} from '@/utils/api.js'
import { notifyError, showErrorToast, showWarningToast } from '@/utils/toast.js'
import { confirmDialog } from '@/utils/confirm.js'
import { configState } from '@/utils/config.js'

export function useChat() {
  const sessionId = ref(generateSessionId())
  const question = ref('')
  const conversationHistory = ref([])
  const stepCount = ref(0)
  const isRunning = ref(false)
  const maxSteps = computed(() => {
    const n = Number(configState.max_steps)
    return Number.isFinite(n) && n > 0 ? n : 0
  })
  const awaitingInput = ref(false)
  const inputPrompt = ref('')
  const inputChoices = ref([])
  const isPaused = ref(false)
  const isCompleted = ref(false)
  const interruptRequested = ref(false)
  const chatMode = ref('think')

  const messages = ref([])
  const generatedFiles = ref([])
  const statusMsg = ref('')
  const docGenerating = ref(false)
  const pendingImages = ref([])
  const uploadingImages = ref(false)
  const MAX_UPLOAD_IMAGES = 10

  const blackboard = computed(() => getBlackboard(conversationHistory.value))

  const serverUrl = ref(window.location.origin)

  function generateSessionId() {
    const now = new Date()
    const ts = now.getFullYear().toString() +
      String(now.getMonth() + 1).padStart(2, '0') +
      String(now.getDate()).padStart(2, '0') +
      String(now.getHours()).padStart(2, '0') +
      String(now.getMinutes()).padStart(2, '0') +
      String(now.getSeconds()).padStart(2, '0')
    const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
    let rand = ''
    for (let i = 0; i < 8; i++) {
      rand += chars[Math.floor(Math.random() * chars.length)]
    }
    return ts + rand
  }

  function addMessage(type, phase, data = {}) {
    messages.value.push({
      id: Date.now() + Math.random(),
      type,
      phase,
      ...data,
      timestamp: Date.now(),
    })
  }

  function parsePlanJson(raw) {
    try {
      const result = JSON.parse(raw)
      if (typeof result === 'object' && result !== null) {
        return {
          description: result.description || raw,
          todo: result.todo || [],
        }
      }
    } catch {}
    return { description: raw, todo: [] }
  }

  function parseJsonRaw(raw) {
    raw = raw.trim()
    for (const prefix of ['```json', '```']) {
      if (raw.startsWith(prefix)) raw = raw.slice(prefix.length)
    }
    for (const suffix of ['```']) {
      if (raw.endsWith(suffix)) raw = raw.slice(0, -suffix.length)
    }
    raw = raw.trim()
    try {
      return JSON.parse(raw)
    } catch {
      return {}
    }
  }

function historyToText(history) {
    return history.map(entry => {
      const role = entry.role || ''
      const type = entry.type || ''
      const content = entry.content || ''
      if (type === 'blackboard') return null
      if (role === 'user') {
        return `User: ${content}`
      }
      return `Assistant (${type}): ${content}`
    }).filter(line => line !== null).join('\n')
  }

  const FRONTEND_ACTIONS = new Set(['ask_question', 'ask_choice', 'summary_and_pause', 'attempt_completion'])

  const ASK_ACTIONS = new Set(['ask_question', 'ask_choice'])

  // A rate-limit rejection (HTTP 429 / code "llm_tph_limit") pauses the run like
  // an interrupt instead of aborting it.
  function isRateLimitedEvent(event) {
    return event?.status === 429 || event?.code === 'llm_tph_limit'
  }

  function addUploadImages(files) {
    const list = Array.from(files || []).filter(
      f => f && (!f.type || f.type.startsWith('image/')),
    )
    if (list.length === 0) return

    const remaining = MAX_UPLOAD_IMAGES - pendingImages.value.length
    if (remaining <= 0) {
      showWarningToast(`You can upload at most ${MAX_UPLOAD_IMAGES} images`)
      return
    }
    let accepted = list
    if (list.length > remaining) {
      accepted = list.slice(0, remaining)
      showWarningToast(`You can upload at most ${MAX_UPLOAD_IMAGES} images; extra files were ignored`)
    }

    for (const file of accepted) {
      pendingImages.value.push({
        file,
        name: file.name,
        previewUrl: URL.createObjectURL(file),
      })
    }
  }

  function _releasePendingImage(img) {
    try {
      if (img?.previewUrl) URL.revokeObjectURL(img.previewUrl)
    } catch (_) {
      /* ignore */
    }
  }

  async function removeUploadImage(index) {
    if (index < 0 || index >= pendingImages.value.length) return
    const img = pendingImages.value[index]
    const confirmed = await confirmDialog({
      title: 'Remove image',
      message: `Remove "${img.name}" from the upload list?`,
      confirmText: 'Remove',
      danger: true,
    })
    if (!confirmed) return
    const [removed] = pendingImages.value.splice(index, 1)
    _releasePendingImage(removed)
  }

  function clearUploadImages() {
    for (const img of pendingImages.value) _releasePendingImage(img)
    pendingImages.value = []
  }

  function _readFileAsDataURL(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(reader.result)
      reader.onerror = () => reject(reader.error || new Error('Failed to read file'))
      reader.readAsDataURL(file)
    })
  }

  async function _encodePendingImages() {
    const images = pendingImages.value.slice()
    if (images.length === 0) return { uploaded: [], ok: true }

    uploadingImages.value = true
    const uploaded = []
    try {
      for (const img of images) {
        try {
          const data = await _readFileAsDataURL(img.file)
          uploaded.push({ name: img.name, data })
        } catch (e) {
          notifyError(e, `Failed to read ${img.name}`)
          return { uploaded: [], ok: false }
        }
      }
    } finally {
      uploadingImages.value = false
    }

    clearUploadImages()
    return { uploaded, ok: true }
  }

  async function startChat(questionText) {
    if (isRunning.value || uploadingImages.value) return false

    const { uploaded, ok } = await _encodePendingImages()
    if (!ok) return false

    question.value = questionText
    isRunning.value = true
    isCompleted.value = false
    isPaused.value = false
    awaitingInput.value = false
    interruptRequested.value = false
    stepCount.value = 0

    addMessage('user', 'question', { content: questionText, uploaded })
    const userEntry = { role: 'user', type: 'question', content: questionText }
    if (uploaded.length) userEntry.uploaded = uploaded
    conversationHistory.value.push(userEntry)

    try {
      await runMainLoop()
    } catch (e) {
      console.error('Chat error:', e)
      notifyError(e, 'Request failed')
      addMessage('error', 'system', { content: `Error: ${e.message}` })
      isCompleted.value = true
    } finally {
      isRunning.value = false
    }
    return true
  }

  function requestInterrupt() {
    stepCount.value = 0
    interruptRequested.value = true
  }

  async function runMainLoop() {
    while (true) {
      if (isCompleted.value || isPaused.value) break

      // Think phase
      if (chatMode.value === 'think') {
        if (!canStep()) { await pauseForLimit(); return }
        const thinkResult = await runThinkPhase()
        if (interruptRequested.value) { await pauseAfterInterrupt(); return }
        if (thinkResult.streamFailed) {
          addMessage('system', 'error', { content: 'Planning failed to complete. Stopping to avoid an endless loop.' })
          isCompleted.value = true
          isRunning.value = false
          return
        }
      }

      const fullQuestion = historyToText(conversationHistory.value)

      // Action phase - decide what to do
      if (!canStep()) { await pauseForLimit(); return }
      const actionResult = await runActionPhase()
      if (interruptRequested.value) { await pauseAfterInterrupt(); return }

      const actions = actionResult.actions || (actionResult.action ? [actionResult] : [])
      if (actions.length === 0) {
        addMessage('system', 'error', { content: `Action failed: ${actionResult.error || 'unknown'}` })
        break
      }

      // Act phase - execute each action sequentially
      let loopCompleted = false
      let loopPaused = false
      let loopNeedsInput = false
      let loopFailed = false
      let loopFullAns = ''
      let loopChoices = []

      for (const actItem of actions) {
        if (!canStep()) { await pauseForLimit(); return }
        const actResult = await runActPhase(actItem.action, fullQuestion, actItem)
        if (interruptRequested.value) { await pauseAfterInterrupt(); return }

        if (actResult.needs_user_input) {
          loopNeedsInput = true
          loopFullAns = actResult.full_ans
          loopChoices = actResult.choices || []
          break
        }
        if (actResult.paused) {
          loopPaused = true
          break
        }
        if (actResult.completed) {
          loopCompleted = true
          break
        }
        if (actResult.streamFailed) {
          loopFailed = true
          break
        }
      }

      if (loopNeedsInput) {
        awaitingInput.value = true
        inputPrompt.value = loopFullAns
        inputChoices.value = loopChoices
        isRunning.value = false
        return
      }

      if (loopPaused) {
        isPaused.value = true
        isRunning.value = false
        return
      }

      if (loopFailed) {
        addMessage('system', 'error', { content: 'Action execution failed to complete. Stopping to avoid an endless loop.' })
        isCompleted.value = true
        isRunning.value = false
        return
      }

      if (loopCompleted) {
        isCompleted.value = true
        isRunning.value = false
        return
      }

      // Observe phase
      if (chatMode.value === 'think') {
        if (!canStep()) { await pauseForLimit(); return }
        const observeResult = await runObservePhase()
        if (interruptRequested.value) { await pauseAfterInterrupt(); return }
        if (observeResult.streamFailed) {
          addMessage('system', 'error', { content: 'Review failed to complete. Stopping to avoid an endless loop.' })
          isCompleted.value = true
          isRunning.value = false
          return
        }
      }
    }
  }

  async function pauseAfterInterrupt() {
    interruptRequested.value = false
    isPaused.value = true
    isRunning.value = false
    addMessage('system', 'interrupt', { content: 'Interrupted. Enter a new instruction or click Continue.' })
  }

  // Count one frontend "box" (THINK / ACTION / ACT / ask-act / OBSERVE) and report
  // whether the configured step budget still allows it. Returns false only when a
  // positive limit is set and this step would exceed it.
  function canStep() {
    stepCount.value++
    return !(maxSteps.value > 0 && stepCount.value > maxSteps.value)
  }

  async function pauseForLimit() {
    const limit = maxSteps.value
    stepCount.value = 0
    interruptRequested.value = false
    isPaused.value = true
    isRunning.value = false
    addMessage('system', 'interrupt', {
      content: `Reached the max step limit (${limit}). Paused like an interrupt. Enter a new instruction or click Continue.`,
    })
  }

  async function runThinkPhase() {
    const msgId = Date.now()
    addMessage('stream', 'think', { label: 'THINK - Planning', content: '', streaming: true, msgId })

    let rawPlan = ''
    let thinking = ''
    let streamFailed = false
    const gen = thinkStream({
      question: question.value,
      conversation_history: conversationHistory.value,
      session_id: sessionId.value,
    })
    for await (const event of gen) {
      if (event.type === 'chunk') {
        rawPlan += event.content
        updateStreamingMessage(msgId, rawPlan)
      } else if (event.type === 'reasoning_chunk') {
        thinking += event.content
        updateStreamingThinking(msgId, thinking)
      } else if (event.type === 'done') {
        const doneContent = event.content || ''
        if (doneContent && !rawPlan) rawPlan = doneContent
        updateStreamingMessage(msgId, rawPlan, false)
      } else if (event.type === 'error') {
        updateStreamingMessage(msgId, event.content, false, true)
        if (!event.silent) showErrorToast('Request failed')
        if (isRateLimitedEvent(event)) {
          interruptRequested.value = true
        } else if (event.fatal) {
          streamFailed = true
        }
      } else if (event.type === 'history') {
        handleHistoryEvent(event.history)
      }
    }
    return { streamFailed }
  }

  async function runActionPhase() {
    const msgId = Date.now()
    addMessage('stream', 'action_decision', { label: 'ACTION - Decide', content: '', streaming: true, msgId })

    let rawDecision = ''
    let thinking = ''
    let gotDecision = false
    let failed = false
    const gen = actionStream({
      question: question.value,
      conversation_history: conversationHistory.value,
      session_id: sessionId.value,
    })
    for await (const event of gen) {
      if (event.type === 'chunk') {
        rawDecision += event.content
        updateStreamingMessage(msgId, rawDecision)
      } else if (event.type === 'reasoning_chunk') {
        thinking += event.content
        updateStreamingThinking(msgId, thinking)
      } else if (event.type === 'done') {
        gotDecision = true
        updateStreamingMessage(msgId, rawDecision, false)
      } else if (event.type === 'error') {
        updateStreamingMessage(msgId, event.content, false, true)
        if (!event.silent) showErrorToast('Request failed')
        if (isRateLimitedEvent(event)) {
          interruptRequested.value = true
        } else {
          failed = true
        }
      } else if (event.type === 'history') {
        handleHistoryEvent(event.history)
      }
    }
    // No decision was produced this cycle (parse failure or transport error):
    // return an empty result so the loop stops with an error instead of
    // replaying the previous cycle's action_decision.
    if (failed || !gotDecision) return {}
    const lastAction = [...conversationHistory.value].reverse().find(e => e.type === 'action_decision')
    return lastAction?.content || {}
  }

  async function runActPhase(action, fullQuestion, actionResult) {
    if (FRONTEND_ACTIONS.has(action)) {
      return handleFrontendAction(action, actionResult)
    }

    const msgId = Date.now()
    // 第一阶段：SSE 事件流实时渲染，subPhases 逐步填充
    addMessage('stream', 'act', {
      label: `ACT - ${action}`, action,
      content: '', streaming: true, msgId, subPhases: [],
    })

    let currentSubPhase = null
    let currentSubContent = ''
    let currentReasoning = ''
    let gotDone = false
    let gotHandledError = false
    let streamFailed = false
    const gen = actStream({
      action,
      question: fullQuestion,
      conversation_history: conversationHistory.value,
      session_id: sessionId.value,
      params: {
        tables: [],
        search_keyword: actionResult.keyword || undefined,
        selected_fields: undefined,
        research_guide: actionResult.research_guide || undefined,
        title: actionResult.title || undefined,
        query: actionResult.query || undefined,
        max_results: actionResult.max_results || undefined,
        url: actionResult.url || undefined,
        urls: actionResult.urls || undefined,
        max_length: actionResult.max_length || undefined,
        server: actionResult.server || undefined,
        tool: actionResult.tool || undefined,
        params: actionResult.params || undefined,
        tools: actionResult.tools || undefined,
        images: actionResult.images || actionResult.selected_images || undefined,
        search_keyword: actionResult.keyword || undefined,
      },
    })

    for await (const event of gen) {
      const sub = event.sub_phase || ''
      const etype = event.type || ''
      const content = event.content || ''

      if (event.type === 'history') {
        handleHistoryEvent(event.history)
        continue
      }

      if (event.type === 'reasoning_chunk' || event.sub_type === 'reasoning_chunk') {
        currentReasoning += content
        updateStreamingThinking(msgId, currentReasoning)
        continue
      }

      if (etype === 'msg') {
        statusMsg.value = content
      }

      if (sub && sub !== currentSubPhase) {
        if (currentSubContent) {
          addSubPhaseToMessage(msgId, currentSubPhase, currentSubContent)
        }
        currentSubPhase = sub
        currentSubContent = ''
      }

      if ((etype === 'chunk' || etype === 'code_chunk') && event.sub_type !== 'exec_complete' && event.sub_type !== 'code_complete') {
        currentSubContent += content
        updateStreamingSubPhase(msgId, currentSubPhase, currentSubContent)
      } else if (etype === 'done') {
        gotDone = true
        updateStreamingSubPhase(msgId, currentSubPhase, currentSubContent, false)
        updateStreamingThinking(msgId, currentReasoning, false)
        if (event.result) {
          const idx = messages.value.findIndex(m => m.msgId === msgId)
          if (idx !== -1) {
            messages.value[idx].streaming = false
            Object.assign(messages.value[idx], {
              selected_fields: event.result.selected_fields,
              explore_plan: event.result.explore_plan,
              selected_guides: event.result.selected_guides,
              query_guide_content: event.result.query_guide_content,
              selected_functions: event.result.selected_functions,
              func_docs: event.content,
              schema_detail: event.content,
              query: event.result.query,
              url: event.result.url,
              urls: event.result.urls,
              code: event.result.code,
              result: event.result.exec_result,
              error: event.result.error,
              images: event.result.images,
              selected_images: event.result.selected_images,
              search_result: currentSubContent,
              page_content: currentSubContent,
              selected_knowledge_ids: event.result.selected_knowledge_ids,
              knowledge_content: event.result.knowledge_content,
              summary: event.result.summary,
              selected_tools: event.result.selected_tools,
              explore_plan: event.result.explore_plan,
              catalog: event.result.catalog,
            })
          }
        }
        if (sub === 'generate_document' && event.download_url_md) {
          addSubPhaseToMessage(msgId, currentSubPhase, currentSubContent)
          const msgIdx = messages.value.findIndex(m => m.msgId === msgId)
          if (msgIdx !== -1) {
            messages.value[msgIdx].streaming = false
            messages.value[msgIdx].downloadUrlMd = event.download_url_md
            messages.value[msgIdx].downloadUrlDocx = event.download_url_docx
            messages.value[msgIdx].downloadUrlPdf = event.download_url_pdf
            messages.value[msgIdx].title = event.title
            messages.value[msgIdx].file_name = event.file_name
          }
          generatedFiles.value.push({
            id: msgId,
            title: event.title || 'Document',
            downloadUrlMd: event.download_url_md,
            downloadUrlDocx: event.download_url_docx,
            downloadUrlPdf: event.download_url_pdf,
            createdAt: Date.now(),
          })
        }
      } else if (etype === 'error') {
        // A rate-limit rejection pauses the run like an interrupt. Otherwise an
        // error carrying a sub_phase / error_kind is an action-level failure
        // (e.g. code generation/execution). It is recorded in history and fed to
        // the next step (Observe), so it must NOT stop the loop. Only a
        // transport/fatal error (no phase, no kind, or fatal:true) aborts.
        if (isRateLimitedEvent(event)) {
          interruptRequested.value = true
        } else if (event.fatal || (!sub && !event.phase && !event.error_kind)) {
          streamFailed = true
        } else {
          gotHandledError = true
        }
        const shownError = event.error_kind
          ? `[${event.error_kind}] ${event.error || content}`
          : (event.error || content)
        updateStreamingSubPhase(msgId, currentSubPhase, shownError, false, true)
        if (!event.silent) showErrorToast('Request failed')
      }
    }

    statusMsg.value = ''

    if (currentSubContent) {
      addSubPhaseToMessage(msgId, currentSubPhase, currentSubContent)
    }

    if (action === 'generate_document') {
      return { completed: true }
    }

    if (streamFailed || (!gotDone && !gotHandledError)) {
      return { streamFailed: true }
    }

    return {}
  }

  function handleFrontendAction(action, actionResult) {
    const text = actionResult.text || ''
    const choices = actionResult.choices || []

    const result = {
      selected_fields: null, selected_functions: null,
      function_solved: false, full_code: '', full_ans: text,
      exec_error: null, solved_ans: '',
      needs_user_input: false, choices,
      paused: false, completed: false,
    }

    conversationHistory.value.push({ role: 'assistant', type: 'act', action, text })

    if (action === 'ask_question') {
      addMessage('assistant', 'act', { action, text, collapsed: false })
      result.needs_user_input = true
    } else if (action === 'ask_choice') {
      addMessage('assistant', 'act', { action, text, choices, collapsed: false })
      result.needs_user_input = true
    } else if (action === 'summary_and_pause') {
      addMessage('assistant', 'act', { action, text, collapsed: false })
      result.paused = true
    } else if (action === 'attempt_completion') {
      addMessage('assistant', 'act', { action, text, collapsed: false })
      result.completed = true
    }

    return result
  }

  async function runObservePhase() {
    const msgId = Date.now()
    addMessage('stream', 'observe', { label: 'OBSERVE - Review', content: '', streaming: true, msgId })

    let rawReview = ''
    let thinking = ''
    let streamFailed = false
    const gen = observeStream({
      question: question.value,
      conversation_history: conversationHistory.value,
      session_id: sessionId.value,
    })
    for await (const event of gen) {
      if (event.type === 'chunk') {
        rawReview += event.content
        updateStreamingMessage(msgId, rawReview)
      } else if (event.type === 'reasoning_chunk') {
        thinking += event.content
        updateStreamingThinking(msgId, thinking)
      } else if (event.type === 'done') {
        updateStreamingMessage(msgId, rawReview, false)
      } else if (event.type === 'error') {
        updateStreamingMessage(msgId, event.content, false, true)
        if (!event.silent) showErrorToast('Request failed')
        if (isRateLimitedEvent(event)) {
          interruptRequested.value = true
        } else if (event.fatal) {
          streamFailed = true
        }
      } else if (event.type === 'history') {
        handleHistoryEvent(event.history)
      }
    }
    return { streamFailed }
  }

  function updateStreamingMessage(msgId, content, streaming = true, isError = false) {
    const idx = messages.value.findIndex(m => m.msgId === msgId)
    if (idx !== -1) {
      messages.value[idx].content = content
      messages.value[idx].streaming = streaming
      messages.value[idx].isError = isError
    }
  }

  function updateStreamingThinking(msgId, thinking, streaming = true) {
    const idx = messages.value.findIndex(m => m.msgId === msgId)
    if (idx !== -1) {
      messages.value[idx].thinking = thinking
      messages.value[idx].thinkingStreaming = streaming
    }
  }

  function updateStreamingSubPhase(msgId, subPhase, content, streaming = true, isError = false) {
    const idx = messages.value.findIndex(m => m.msgId === msgId)
    if (idx !== -1) {
      const msg = messages.value[idx]
      if (!msg.subPhases) msg.subPhases = []
      const existing = msg.subPhases.find(s => s.name === subPhase)
      if (existing) {
        existing.content = content
        existing.streaming = streaming
        existing.isError = isError
      } else {
        msg.subPhases.push({ name: subPhase, content, streaming, isError })
      }
    }
  }

  function addSubPhaseToMessage(msgId, subPhase, content) {
    const idx = messages.value.findIndex(m => m.msgId === msgId)
    if (idx !== -1) {
      const msg = messages.value[idx]
      if (!msg.subPhases) msg.subPhases = []
      const existing = msg.subPhases.find(s => s.name === subPhase)
      if (existing) {
        existing.content = content
        existing.streaming = false
        existing.isError = false
      } else {
        msg.subPhases.push({ name: subPhase, content, streaming: false, isError: false })
      }
    }
  }

  async function submitUserResponse(response) {
    awaitingInput.value = false
    stepCount.value = 0
    if (inputChoices.value.length > 0) {
      conversationHistory.value.push({ role: 'user', type: 'choice', content: response })
      addMessage('user', 'choice', { content: `Selected: ${response}` })
    } else {
      const { uploaded, ok } = await _encodePendingImages()
      if (!ok) {
        awaitingInput.value = true
        return
      }
      const userEntry = { role: 'user', type: 'response', content: response }
      if (uploaded.length) userEntry.uploaded = uploaded
      conversationHistory.value.push(userEntry)
      addMessage('user', 'response', { content: response, uploaded })
    }
    inputChoices.value = []
    inputPrompt.value = ''

    isRunning.value = true
    try {
      await runMainLoop()
    } catch (e) {
      console.error('Chat error:', e)
      notifyError(e, 'Request failed')
      addMessage('error', 'system', { content: `Error: ${e.message}` })
      isCompleted.value = true
    } finally {
      isRunning.value = false
    }
  }

  async function submitPausedInput(input) {
    isPaused.value = false
    stepCount.value = 0
    const userInput = input || 'continue'
    const { uploaded, ok } = await _encodePendingImages()
    if (!ok) {
      isPaused.value = true
      return
    }
    const userEntry = { role: 'user', type: 'input', content: userInput }
    if (uploaded.length) userEntry.uploaded = uploaded
    conversationHistory.value.push(userEntry)
    addMessage('user', 'input', { content: userInput, uploaded })

    isRunning.value = true
    try {
      await runMainLoop()
    } catch (e) {
      console.error('Chat error:', e)
      notifyError(e, 'Request failed')
      addMessage('error', 'system', { content: `Error: ${e.message}` })
      isCompleted.value = true
    } finally {
      isRunning.value = false
    }
  }

  async function submitNewQuestion(newQuestion) {
    if (isRunning.value || uploadingImages.value) return false

    const { uploaded, ok } = await _encodePendingImages()
    if (!ok) return false

    isCompleted.value = false
    question.value = newQuestion
    addMessage('user', 'question', { content: newQuestion, uploaded })
    const userEntry = { role: 'user', type: 'question', content: newQuestion }
    if (uploaded.length) userEntry.uploaded = uploaded
    conversationHistory.value.push(userEntry)
    stepCount.value = 0

    isRunning.value = true
    try {
      await runMainLoop()
    } catch (e) {
      console.error('Chat error:', e)
      notifyError(e, 'Request failed')
      addMessage('error', 'system', { content: `Error: ${e.message}` })
      isCompleted.value = true
    } finally {
      isRunning.value = false
    }
    return true
  }

  // Frontend-only actions (ask_question / ask_choice / summary_and_pause /
  // attempt_completion) are handled locally by handleFrontendAction and are not
  // persisted by themselves: their `act` entry only reaches the DB when a later
  // request carries the client history back. A session that stops on one of them
  // therefore ends at its own `action_decision` with no `act` entry. On resume,
  // replay that dangling action so the prompt / completion is restored instead of
  // silently disappearing.
  function restorePendingFrontendAction(history) {
    const entries = (history || []).filter(e => e.type !== 'blackboard')
    const last = entries[entries.length - 1]
    if (!last || last.type !== 'action_decision') return

    const content = last.content && typeof last.content === 'object'
      ? last.content
      : parseJsonRaw(String(last.content || ''))
    if (!content || typeof content !== 'object') return

    const actions = Array.isArray(content.actions)
      ? content.actions
      : (content.action ? [content] : [])
    const pending = actions.find(a => a && FRONTEND_ACTIONS.has(a.action))
    if (!pending) return

    const result = handleFrontendAction(pending.action, pending)
    if (result.needs_user_input) {
      awaitingInput.value = true
      inputPrompt.value = result.full_ans
      inputChoices.value = result.choices || []
    } else if (result.paused) {
      isPaused.value = true
    } else if (result.completed) {
      isCompleted.value = true
    }
  }

  async function resumeSession(sessionData) {
    sessionId.value = sessionData.session_id
    question.value = sessionData.question || ''
    stepCount.value = 0

    addMessage('system', 'resume', {
      content: `Session restored: \`${sessionId.value}\`\nOriginal question: ${question.value}`,
    })

    const history = sessionData.conversation_history || []
    handleHistoryEvent(history)
    restorePendingFrontendAction(history)

    try {
      const files = await fetchGeneratedFiles(sessionId.value)
      generatedFiles.value = files
    } catch {
      generatedFiles.value = []
    }
  }

  function getBlackboard(history) {
    const entry = (history || []).find(e => e.type === 'blackboard')
    const regions = { ...(entry?.regions || {}) }
    // Backward compatibility: older persisted histories stored the generated
    // images region under the misspelled key "rencent_generated_images" (or the
    // even older "images"). Normalize it to the current key so consumers only
    // need to read "recent_generated_images".
    if (regions.recent_generated_images == null) {
      const legacy = regions.rencent_generated_images ?? regions.images
      if (legacy != null) regions.recent_generated_images = legacy
    }
    return regions
  }

  function rebuildMessagesFromHistory(history) {
    messages.value = []
    const board = getBlackboard(history)
    for (const entry of history) {
      if (entry.type === 'blackboard') continue
      renderHistoryEntry(entry, board)
    }
  }

  // 两阶段渲染：1) SSE 事件流先渲染实时消息（含 subPhases），2) history 事件到达后完全替换为持久化消息
  // 因此 renderHistoryEntry 必须携带所有前端展示字段，否则 history 覆盖后内容会丢失
  function handleHistoryEvent(history) {
    conversationHistory.value = history
    rebuildMessagesFromHistory(history)
  }

  function renderHistoryEntry(entry, board = {}) {
    const role = entry.role || ''
    const entryType = entry.type || ''

    if (role === 'user') {
      const utype = entry.type || 'question'
      const content = entry.content || ''
      const uploaded = Array.isArray(entry.uploaded) ? entry.uploaded : []
      if (utype === 'choice') {
        addMessage('user', 'choice', { content: `Selected: ${content}` })
      } else if (utype === 'response' || utype === 'input') {
        addMessage('user', 'input', { content, uploaded })
      } else {
        addMessage('user', 'question', { content, uploaded })
      }
      return
    }

    if (entryType === 'think') {
      const content = entry.content || ''
      const plan = typeof content === 'object' ? content : parsePlanJson(content)
      addMessage('assistant', 'think', { content: typeof content === 'object' ? JSON.stringify(content) : content, planResult: plan, collapsed: true })
    } else if (entryType === 'action_decision') {
      const content = entry.content || ''
      addMessage('assistant', 'action_decision', { content: typeof content === 'object' ? JSON.stringify(content) : content, collapsed: true })
    } else if (entryType === 'observe') {
      const content = entry.content || ''
      const plan = typeof content === 'object' ? content : parsePlanJson(content)
      addMessage('assistant', 'observe', { content: typeof content === 'object' ? JSON.stringify(content) : content, planResult: plan, collapsed: true })
    } else if (entryType === 'act') {
      addMessage('assistant', 'act', {
        action: entry.action,
        text: entry.text,
        code: entry.code,
        result: entry.result,
        error: entry.error,
        error_kind: entry.error_kind,
        images: entry.images,
        selected_images: entry.selected_images,
        solved_ans: entry.solved_ans,
        selected_fields: entry.selected_fields,
        selected_functions: entry.selected_functions,
        func_docs: entry.func_docs || board.functions?.func_docs,
        selected_guides: entry.selected_guides,
        query_guide_content: entry.query_guide_content || board.schema?.query_guide_content,
        schema_detail: entry.schema_detail || board.schema?.schema_detail,
        explore_plan: entry.explore_plan,
        attempts: entry.attempts,
        title: entry.title,
        file_name: entry.file_name,
        full_text: entry.full_text,
        downloadUrlMd: entry.download_url_md,
        downloadUrlDocx: entry.download_url_docx,
        downloadUrlPdf: entry.download_url_pdf,
        search_result: entry.search_result,
        page_content: entry.page_content,
        query: entry.query,
        url: entry.url,
        selected_knowledge_ids: entry.selected_knowledge_ids,
        knowledge_content: entry.knowledge_content || board.knowledge?.knowledge_content,
        summary: entry.summary,
        selected_tools: entry.selected_tools,
        explore_plan: entry.explore_plan,
        tool_detail: entry.tool_detail || board.mcp?.tool_detail,
        catalog: entry.catalog || board.mcp?.catalog,
        server: entry.server,
        tool: entry.tool,
        result: entry.result,
        results: entry.results,
        display_content: entry.display_content,
        collapsed: !ASK_ACTIONS.has(entry.action),
      })
    } else if (entryType === 'document') {
      addMessage('assistant', 'document', { content: entry.content })
    }
  }

  async function generateDocument() {
    docGenerating.value = true
    try {
      const docMsgId = Date.now()
      addMessage('stream', 'document', {
        label: 'Generating Document (Step-by-step)...',
        content: '',
        streaming: true,
        msgId: docMsgId,
        docParts: [],
        docOutline: null,
      })

      const events = []
      let outlineRaw = ''
      let outlineData = null
      let partAccumulator = ''
      let currentPartIdx = -1
      const completedParts = []

      const gen = generateDocumentStream({
        conversation_history: conversationHistory.value,
        session_id: sessionId.value,
      })

      for await (const event of gen) {
        events.push(event)
        const phase = event.phase || ''
        const etype = event.type || ''
        const content = event.content || ''

        if (phase === 'outline') {
          if (etype === 'chunk') {
            outlineRaw += content
            updateDocMessage(docMsgId, { outlineGenerating: outlineRaw })
          } else if (etype === 'done') {
            outlineData = event.outline || {}
            updateDocMessage(docMsgId, { docOutline: outlineData, outlineGenerating: null })
          } else if (etype === 'error') {
            updateDocMessage(docMsgId, { outlineError: content })
            if (!event.silent) showErrorToast('Request failed')
          }
        } else if (phase === 'part') {
          const partIdx = event.part_index ?? -1
          if (etype === 'msg') {
            currentPartIdx = partIdx
            partAccumulator = ''
            updateDocMessage(docMsgId, {
              currentPartIdx,
              currentPartHeading: event.heading || `Part ${partIdx + 1}`,
              completedParts: [...completedParts],
            })
          } else if (etype === 'chunk') {
            partAccumulator += content
            updateDocMessage(docMsgId, {
              currentPartIdx,
              currentPartContent: partAccumulator,
              completedParts: [...completedParts],
            })
          } else if (etype === 'done') {
            completedParts.push({
              heading: event.heading || `Part ${partIdx + 1}`,
              content: partAccumulator,
            })
            updateDocMessage(docMsgId, {
              completedParts: [...completedParts],
              currentPartIdx: null,
              currentPartContent: null,
            })
          }
        } else if (phase === 'document' && etype === 'done') {
          updateDocMessage(docMsgId, {
            streaming: false,
            docContent: content,
            downloadUrlMd: event.download_url_md,
            downloadUrlDocx: event.download_url_docx,
            downloadUrlPdf: event.download_url_pdf,
            completedParts: [...completedParts],
          })
          generatedFiles.value.push({
            id: docMsgId,
            title: outlineData?.title || 'Document',
            downloadUrlMd: event.download_url_md,
            downloadUrlDocx: event.download_url_docx,
            downloadUrlPdf: event.download_url_pdf,
            createdAt: Date.now(),
          })
        }
      }
    } catch (e) {
      notifyError(e, 'Request failed')
    } finally {
      docGenerating.value = false
    }
  }

  async function generateDocumentUnified() {
    docGenerating.value = true
    try {
      const docMsgId = Date.now()
      addMessage('stream', 'document', {
        label: 'Generating Document...',
        content: '',
        streaming: true,
        msgId: docMsgId,
        docParts: [],
        docOutline: null,
      })

      let fullContent = ''

      const gen = generateDocumentUnifiedStream({
        conversation_history: conversationHistory.value,
        session_id: sessionId.value,
      })

      for await (const event of gen) {
        const phase = event.phase || ''
        const etype = event.type || ''
        const content = event.content || ''

        if (phase === 'act' && etype === 'chunk') {
          fullContent += content
          updateDocMessage(docMsgId, { outlineGenerating: fullContent })
        } else if (phase === 'act' && etype === 'done' && event.file_name) {
          updateDocMessage(docMsgId, {
            streaming: false,
            docContent: content,
            downloadUrlMd: event.download_url_md,
            downloadUrlDocx: event.download_url_docx,
            downloadUrlPdf: event.download_url_pdf,
          })
          generatedFiles.value.push({
            id: docMsgId,
            title: event.title || 'Document',
            downloadUrlMd: event.download_url_md,
            downloadUrlDocx: event.download_url_docx,
            downloadUrlPdf: event.download_url_pdf,
            createdAt: Date.now(),
          })
        } else if (etype === 'error') {
          if (!event.silent) showErrorToast('Request failed')
        }
      }
    } catch (e) {
      notifyError(e, 'Request failed')
    } finally {
      docGenerating.value = false
    }
  }

  function updateDocMessage(msgId, updates) {
    const idx = messages.value.findIndex(m => m.msgId === msgId)
    if (idx !== -1) {
      Object.assign(messages.value[idx], updates)
    }
  }

  async function fetchGeneratedFilesForSession() {
    try {
      const files = await fetchGeneratedFiles(sessionId.value)
      generatedFiles.value = files
    } catch {
      generatedFiles.value = []
    }
  }

  function reset() {
    messages.value = []
    conversationHistory.value = []
    stepCount.value = 0
    isRunning.value = false
    isCompleted.value = false
    isPaused.value = false
    awaitingInput.value = false
    inputPrompt.value = ''
    inputChoices.value = []
    generatedFiles.value = []
    clearUploadImages()
    sessionId.value = generateSessionId()
    question.value = ''
  }

  return {
    sessionId,
    question,
    conversationHistory,
    blackboard,
    messages,
    generatedFiles,
    statusMsg,
    docGenerating,
    pendingImages,
    uploadingImages,
    MAX_UPLOAD_IMAGES,
    addUploadImages,
    removeUploadImage,
    clearUploadImages,
    isRunning,
    isCompleted,
    isPaused,
    awaitingInput,
    chatMode,
    inputPrompt,
    inputChoices,
    stepCount,
    maxSteps,
    startChat,
    submitUserResponse,
    submitPausedInput,
    submitNewQuestion,
    resumeSession,
    generateDocument,
    generateDocumentUnified,
    fetchGeneratedFilesForSession,
    reset,
    serverUrl,
    requestInterrupt,
    interruptRequested,
  }
}