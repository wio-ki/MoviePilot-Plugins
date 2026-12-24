<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowReactive, shallowRef, watch } from 'vue'
import { extractEnvelopeMessage, unwrapEnvelope, usePluginHost } from '../utils/host'
import StyleGallery from './StyleGallery.vue'
import ServerFileBrowserModal from './ServerFileBrowserModal.vue'
import WaveLoader from './WaveLoader.vue'
import { scheduleBackground } from '../utils/background'

const props = defineProps({
  api: { type: Object, default: null },
  hostSdk: { type: Object, default: null },
  nativeHost: { type: Object, default: null },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
  showSwitch: { type: Boolean, default: true },
  showClose: { type: Boolean, default: true },
  appFullscreen: { type: Boolean, default: false },
  delegateSettingsSwitch: { type: Boolean, default: false },
})

const emit = defineEmits(['close', 'switch', 'action', 'layout', 'minimize'])

const host = usePluginHost(props)
const isWebAppPage = computed(() => props.appFullscreen && !host.isAppRuntime.value)
const leavingWorkshop = ref(false)

const TABS = [
  { key: 'style', label: '风格', icon: 'mdi-palette-swatch-outline' },
  { key: 'libraries', label: '媒体库', icon: 'mdi-folder-multiple-image' },
  { key: 'history', label: '历史', icon: 'mdi-history' },
  { key: 'maintain', label: '维护', icon: 'mdi-wrench-outline' },
]

const SECTION_LOADERS = {
  libraries: () => import('./DetailLibraries.vue'),
  history: () => import('./DetailHistory.vue'),
  maintain: () => import('./DetailMaintain.vue'),
}

const loading = ref(true)
const busyAction = ref('')
const errorText = ref('')
const inlineFeedback = ref(null)
const activeTab = ref('style')
const state = ref(null)
const sections = ref({})
const sectionPanels = shallowReactive({})
const panelRequests = new Map()
const sectionLoading = ref('')
const sectionError = ref('')
const historyLimit = ref(8)
const galleryReady = ref(false)
let stopWarmup = null
let stopSettingsWarmup = null
const attemptedWarmup = new Set()
const settingsOpen = ref(false)
const settingsSaving = ref(false)
const settingsSavedInSession = ref(false)
const settingsTrackUpdate = ref(false)
const settingsComponent = shallowRef(null)
const settingsLoadError = ref('')
const settingsRef = ref(null)
const settingsButton = ref(null)
const settingsError = ref('')

// Lightbox 大图预览状态
const lightboxItem = ref(null)
const lightboxTargetKey = ref('')
const savingMedia = ref(false)
const sharingMedia = ref(false)
const applyingCover = ref(false)
const sseConnected = ref(false)
const selectedTargetKey = ref('')
let sseSub = null
let unregisterHeaderBtn = null
let shellTabsCtrl = null
let lastHoverEmitAt = 0

// 宿主缺少 confirm 时的内置弹窗兜底
const fallbackConfirm = ref({
  open: false,
  title: '',
  content: '',
  confirmText: '确认',
  cancelText: '取消',
  destructive: false,
  resolve: null,
})

let pollTimer = null
let feedbackTimer = null
let wasRunning = false
let stateRequest = null
let sectionRequest = null
let initialSettingsRequest = null
const initialSettingsMeta = shallowRef(null)
let taskRequest = null
let savedScroll = null
let disposed = false

async function loadSettingsComponent() {
  settingsLoadError.value = ''
  if (settingsComponent.value) return
  try {
    const module = await import('./WorkshopConfig.vue')
    if (!disposed) settingsComponent.value = module.default
  } catch (error) {
    if (!disposed) settingsLoadError.value = error?.message || '无法打开设置'
  }
}

const task = computed(() => state.value?.task || { running: false, done: 0, total: 0, current: '', library: '' })
const running = computed(() => Boolean(task.value.running))
const styles = computed(() => state.value?.styles || [])
const libraries = computed(() => (activeTab.value === 'libraries' ? sections.value.libraries?.libraries : null) || state.value?.libraries || [])
const historyItems = computed(() => sections.value.history?.history || [])
const checks = computed(() => sections.value.maintain?.checks || [])
const warnings = computed(() => state.value?.warnings || [])
const localPreview = computed(() => state.value?.local_preview || null)
const themePacks = computed(() => state.value?.theme_packs || [])
const onboarding = computed(() => state.value?.onboarding || null)
const quickServers = ref([])
const quickPackId = ref('director_mix')
const quickVariant = ref('animated')

watch(
  () => onboarding.value?.available_servers,
  list => {
    if (!Array.isArray(list) || quickServers.value.length) return
    quickServers.value = list.filter(item => item.selected).map(item => item.name)
    if (!quickServers.value.length && list.length) {
      quickServers.value = list.map(item => item.name)
    }
  },
  { immediate: true },
)

const sectionProps = computed(() => ({
  libraries: {
    libraries: libraries.value, ownStyleCount: ownStyleCount.value, state: state.value, formatStyleLabel,
    busyAction: busyAction.value, running: running.value, handleResetAllStyles, handleAssignStyles,
    handleSelectTarget, handleGenerateLibrary, handleSaveLibraryOverride, handleUploadMaterial, openLibraryCover, themePacks: themePacks.value, handleApplyThemePack, host,
  },
  history: {
    historyItems: historyItems.value, state: state.value, historyTotal: sections.value.history?.history_total || 0,
    historyLimit: historyLimit.value, busyAction: busyAction.value, sectionLoading: sectionLoading.value,
    host, openLightbox, handleApplyCover, handleDeleteCover, handleHistoryMore,
  },
  maintain: {
    checks: checks.value,
    maintenance: sections.value.maintain,
    busyAction: busyAction.value,
    host,
    handleCleanCache,
    handleExportPreset,
    handleImportPreset,
  },
}))

const selectedTarget = computed(() => {
  const key = selectedTargetKey.value || ''
  if (!key) return null
  return libraries.value.find(item => item.key === key) || null
})

const activeVariant = computed(() => {
  if (selectedTarget.value?.own_style) return selectedTarget.value.own_variant || 'animated'
  return state.value?.style_variant || 'animated'
})

const activeStyleIndex = computed(() => {
  if (selectedTarget.value?.own_style) return Number(selectedTarget.value.own_index || 1)
  return Number(state.value?.style_index || 1)
})

const previewSourceLibrary = computed(() => {
  return selectedTarget.value || libraries.value.find(item => item.active) || null
})

const progressPercent = computed(() => {
  const total = Math.max(1, Number(task.value.total || 1))
  const done = Math.min(total, Number(task.value.done || 0))
  return task.value.total ? Math.max(3, Math.round((done * 100) / total)) : 8
})

const statusHeading = computed(() => {
  if (running.value) {
    return task.value.total
      ? `正在生成 ${Math.min(task.value.total, task.value.done || 0)}/${task.value.total}`
      : '正在生成'
  }
  if (!state.value?.enabled) return '未启用'
  return '空闲'
})

const ownStyleCount = computed(() => libraries.value.filter(item => item.own_style).length)

const failedLibraries = computed(() =>
  libraries.value.filter(lib => {
    const st = lib?.status
    if (!st) return false
    const outcome = st.outcome || (st.ok ? 'uploaded' : 'failed')
    return outcome === 'failed'
  }),
)

const slateFields = computed(() => {
  if (!state.value) return []
  const libsValue = libraries.value.length
    ? `${state.value.library_active} / ${libraries.value.length}` + (ownStyleCount.value ? ` · ${ownStyleCount.value} 个独享` : '')
    : '—'
  const rotatePool = Array.isArray(state.value.rotate_styles) ? state.value.rotate_styles : []
  const rotatePoolNames = rotatePool
    .map(idx => {
      const entry = styles.value.find(item => item.index === Number(idx))
      return `${String(idx).padStart(2, '0')} ${entry ? entry.name : `风格 ${idx}`}`
    })
    .join('、')
  const customRotateLibs = libraries.value.filter(item => Array.isArray(item.override?.rotate_styles) && item.override.rotate_styles.length)
  const customRotateSummary = customRotateLibs.length ? ` · ${customRotateLibs.length} 库独立池` : ''
  const customRotateDetail = customRotateLibs
    .map(item => `${item.name}(${item.override.rotate_styles.map(n => String(n).padStart(2, '0')).join('/')})`)
    .join('；')
  const rotateScope = rotatePool.length ? `自选 ${rotatePool.length} 款` : `全量 ${state.value.style_count || 16} 款`
  const rotateValue = state.value.rotate_style
    ? (state.value.cron ? `${rotateScope}轮换${customRotateSummary}` : `已开启（${rotateScope}${customRotateSummary}），未设 Cron`)
    : (rotatePool.length || customRotateLibs.length ? `未开启定时 · 已配自选池${customRotateSummary}` : '未开启')
  const rotateTitleParts = [rotateValue]
  if (rotatePoolNames) rotateTitleParts.push(`全局：${rotatePoolNames}`)
  if (customRotateDetail) rotateTitleParts.push(`单库：${customRotateDetail}`)
  return [
    { label: '默认风格', value: formatStyleLabel(state.value.style_index, state.value.style_variant) },
    { label: '媒体库', value: libsValue },
    { label: '上次运行', value: state.value.last_run_text || '尚未运行' },
    { label: '定时轮换', value: rotateValue, title: rotateTitleParts.join(' | ') },
  ]
})

const statusNote = computed(() => {
  if (!state.value) return ''
  if (running.value) {
    const lib = task.value.library || ''
    return (lib ? `正在处理：${lib}` : '正在准备素材…') + '（可以关闭窗口或最小化，后台继续运行）'
  }
  if (state.value.last_result) return state.value.last_result
  if (state.value.enabled && libraries.value.length && !warnings.value.length && !state.value.last_run_text) {
    return '设置已生效。点击「生成全部封面」开始第一次生成，之后会自动更新。'
  }
  return ''
})

const tabCounts = computed(() => ({
  libraries: libraries.value.length,
  history: sections.value.history?.history_total || 0,
}))

function formatStyleLabel(index, variant) {
  const entry = styles.value.find(item => item.index === Number(index))
  const name = entry ? entry.name : `风格 ${index}`
  return `${String(index || 1).padStart(2, '0')} ${name} · ${variant === 'animated' ? '动态' : '静态'}`
}

function showMessage(level, text) {
  if (!text) return
  if (!host.notify(level, text)) {
    inlineFeedback.value = { level, text }
    if (feedbackTimer) window.clearTimeout(feedbackTimer)
    feedbackTimer = window.setTimeout(() => {
      inlineFeedback.value = null
    }, 4000)
  }
}

async function askConfirm({ title, content, confirmText = '确认', cancelText = '取消', type = 'warn' }) {
  const hostResult = await host.requestHostConfirm({ title, content, confirmText, cancelText, type })
  if (hostResult !== null) return hostResult
  return new Promise(resolve => {
    fallbackConfirm.value = {
      open: true,
      title,
      content,
      confirmText,
      cancelText,
      destructive: type === 'warn' || type === 'error',
      resolve,
    }
  })
}

function resolveFallbackConfirm(answer) {
  const fn = fallbackConfirm.value.resolve
  fallbackConfirm.value.open = false
  fallbackConfirm.value.resolve = null
  if (typeof fn === 'function') fn(Boolean(answer))
}

async function loadState({ silent = false } = {}) {
  if (disposed || settingsOpen.value) return
  cancelWarmup()
  cancelSection()
  stopPolling()
  stateRequest?.abort()
  const request = new AbortController()
  stateRequest = request
  if (!silent) loading.value = true
  errorText.value = ''
  try {
    const raw = await host.apiGet('state', { params: { view: 'summary' }, signal: request.signal })
    if (request.signal.aborted) return
    const data = unwrapEnvelope(raw)
    if (data && typeof data === 'object') {
      state.value = data
      sections.value = {}
      attemptedWarmup.clear()
      if (data.task?.running) {
        if (!sseConnected.value) startPolling()
      } else {
        stopPolling()
      }
      wasRunning = Boolean(data.task?.running)
      host.setKeepAwake(wasRunning)
      host.updateCapsule(data)
      host.syncDesktopWidget(data)
      emitPetTaskSnapshot(data)
    }
  } catch (error) {
    if (request.signal.aborted || error?.name === 'AbortError' || error?.code === 'ABORTED') return
    errorText.value = error?.message || '无法加载动态封面工坊状态'
  } finally {
    if (stateRequest === request) {
      stateRequest = null
      loading.value = false
      if (running.value && !sseConnected.value) startPolling()
      void loadSection()
    }
  }
}

function cancelWarmup() {
  stopWarmup?.()
  stopWarmup = null
}

function warmSections() {
  if (!galleryReady.value || stopWarmup || sectionRequest || stateRequest || !state.value || disposed || settingsOpen.value) return
  const tab = TABS.find(item => item.key !== 'style' && !sections.value[item.key] && !attemptedWarmup.has(item.key))?.key
  if (!tab) return
  stopWarmup = scheduleBackground(() => {
    stopWarmup = null
    if (sectionRequest || stateRequest || disposed || settingsOpen.value) return
    attemptedWarmup.add(tab)
    void loadSection({ tab, background: true })
  })
}

function onGalleryReady() {
  if (!galleryReady.value && !props.delegateSettingsSwitch && host.canSaveConfig.value) {
    stopSettingsWarmup = scheduleBackground(() => {
      stopSettingsWarmup = null
      if (!disposed && !settingsOpen.value) void import('./WorkshopConfig.vue').catch(() => {})
    })
  }
  galleryReady.value = true
  warmSections()
}

function loadSectionPanel(tab) {
  if (!SECTION_LOADERS[tab] || sectionPanels[tab]) return Promise.resolve()
  if (!panelRequests.has(tab)) {
    const request = SECTION_LOADERS[tab]()
      .then(module => { if (!disposed) sectionPanels[tab] = module.default })
      .finally(() => panelRequests.delete(tab))
    panelRequests.set(tab, request)
  }
  return panelRequests.get(tab)
}

function cancelSection() {
  sectionRequest?.controller.abort()
  sectionRequest = null
  sectionLoading.value = ''
  sectionError.value = ''
}

async function loadSection({ tab = activeTab.value, background = false, force = false, requestedHistoryLimit = historyLimit.value } = {}) {
  if (!state.value || disposed || settingsOpen.value || stateRequest) return
  if (!background) {
    cancelWarmup()
    sectionError.value = ''
    if (!force && sectionRequest?.tab === tab) {
      sectionLoading.value = tab
      return
    }
    cancelSection()
  }
  if ((tab === 'style' && !state.value.libraries_pending) || (!force && sections.value[tab] && sectionPanels[tab])) {
    warmSections()
    return
  }
  const view = tab === 'style' ? 'targets' : tab
  const request = { tab, controller: new AbortController() }
  const { signal } = request.controller
  sectionRequest = request
  if (!background) sectionLoading.value = tab
  try {
    const params = { view }
    if (view === 'history') params.history_limit = requestedHistoryLimit
    const [raw] = await Promise.all([
      host.apiGet('state', { params, signal }),
      loadSectionPanel(tab),
    ])
    const data = unwrapEnvelope(raw)
    if (signal.aborted) return
    if (!data || typeof data !== 'object') throw new Error('详情数据不可用')
    if (view === 'libraries' || view === 'targets') {
      if (!Array.isArray(data.libraries)) throw new Error('媒体库数据不可用')
      if (view === 'targets' || (activeTab.value === tab && state.value.libraries_pending)) state.value = { ...state.value, ...data }
    }
    if (view === 'history') historyLimit.value = requestedHistoryLimit
    sections.value = { ...sections.value, [tab]: data }
  } catch (error) {
    if (activeTab.value === tab && sectionLoading.value === tab && !signal.aborted && error?.code !== 'ABORTED' && error?.name !== 'AbortError') {
      sectionError.value = error?.message || '无法加载当前页签，请重试'
    }
  } finally {
    request.controller.abort()
    if (sectionRequest === request) {
      sectionRequest = null
      sectionLoading.value = ''
      warmSections()
    }
  }
}

function emitPetTaskSnapshot(currentState) {
  if (!currentState) return
  const t = currentState.task || {}
  const lastMsg = String(currentState.last_result || '')
  const failedMatch = lastMsg.match(/失败\s*(\d+)/)
  const styleEntry = (currentState.styles || []).find(s => s.index === currentState.style_index)
  host.emitAgent('mcg.task.update', {
    enabled: currentState.enabled !== false,
    noServer: !(currentState.libraries || []).length && (currentState.warnings || []).some(w => w.includes('服务器')),
    running: Boolean(t.running),
    done: Number(t.done || 0),
    total: Number(t.total || 0),
    failed: failedMatch ? Number(failedMatch[1]) : 0,
    style: styleEntry?.name || '',
    library: String(t.library || ''),
    auto: String(t.current || '').includes('入库更新'),
    ts: Date.now() / 1000,
  })
}

async function applyTaskStatePayload(data) {
  if (!data || !state.value) return
  state.value = {
    ...state.value,
    last_run_text: data.last_run_text || state.value.last_run_text,
    last_result: data.last_result || state.value.last_result,
    task: {
      running: Boolean(data.running),
      done: Number(data.done || 0),
      total: Number(data.total || 0),
      current: data.current || '',
      library: data.library || '',
    },
    libraries: (state.value.libraries || []).map(lib => ({
      ...lib,
      status: data.library_status?.[lib.key] ?? lib.status,
    })),
  }
  if (sections.value.libraries && data.library_status) {
    sections.value.libraries = {
      ...sections.value.libraries,
      libraries: sections.value.libraries.libraries.map(lib => ({ ...lib, status: data.library_status[lib.key] ?? lib.status })),
    }
  }
  host.setKeepAwake(Boolean(data.running))
  host.updateCapsule(state.value)
  host.syncDesktopWidget(state.value)
  emitPetTaskSnapshot(state.value)
  if (wasRunning && !data.running) {
    wasRunning = false
    stopPolling()
    host.haptic('success')
    host.notifyLocal('动态封面工坊', data.last_result || '媒体库封面生成已完成')
    await loadState({ silent: true })
  } else if (data.running) {
    wasRunning = true
  } else {
    stopPolling()
  }
}

async function pollTaskState() {
  if (taskRequest || disposed || settingsOpen.value) return
  const request = new AbortController()
  taskRequest = request
  try {
    const raw = await host.apiGet('task_state', { signal: request.signal })
    if (request.signal.aborted) return
    const data = unwrapEnvelope(raw)
    await applyTaskStatePayload(data)
  } catch {
    // 轮询偶发超时不中断界面
  } finally {
    if (taskRequest === request) taskRequest = null
  }
}

function handleSseEvent(eventName, payload) {
  if (disposed || settingsOpen.value) return
  if (eventName === 'task_state') {
    void applyTaskStatePayload(payload)
  } else if (eventName === 'state_changed') {
    if (!stateRequest) void loadState({ silent: true })
  }
}

function handleSseStatus(status) {
  const connected = status === 'open'
  sseConnected.value = connected
  if (connected) {
    stopPolling()
  } else if (running.value && !disposed && !settingsOpen.value) {
    startPolling()
  }
}

function startPolling() {
  if (pollTimer) return
  pollTimer = window.setInterval(pollTaskState, 2200)
}

function stopPolling() {
  taskRequest?.abort()
  taskRequest = null
  if (!pollTimer) return
  window.clearInterval(pollTimer)
  pollTimer = null
}

function openSettings() {
  if (disposed || settingsOpen.value || leavingWorkshop.value) return
  if (props.delegateSettingsSwitch) {
    emit('switch')
    return
  }
  if (isWebAppPage.value && !host.canSaveConfig.value) {
    showMessage('error', '当前宿主不支持保存插件设置')
    return
  }
  if (!host.canSaveConfig.value) {
    emit('switch')
    return
  }
  let scroller = settingsButton.value?.parentElement
  while (scroller && !/auto|scroll/.test(window.getComputedStyle(scroller).overflowY)) {
    scroller = scroller.parentElement
  }
  scroller ||= document.scrollingElement
  savedScroll = scroller ? { element: scroller, top: scroller.scrollTop } : null
  settingsError.value = ''
  settingsOpen.value = true
  cancelWarmup()
  stopSettingsWarmup?.()
  stopSettingsWarmup = null
  stateRequest?.abort()
  stateRequest = null
  cancelSection()
  stopPolling()
  initialSettingsRequest = new AbortController()
  initialSettingsMeta.value = host.apiGet('form_meta', { params: { view: 'basic' }, signal: initialSettingsRequest.signal })
  initialSettingsMeta.value.catch(() => {})
  void loadSettingsComponent()
}

async function exitWebWorkshop() {
  if (leavingWorkshop.value) return
  const navigation = host.sdk?.navigation
  const target = { path: '/plugins' }
  leavingWorkshop.value = true
  try {
    const result = typeof navigation?.replace === 'function'
      ? await navigation.replace(target)
      : await navigation?.push?.(target)
    if (result?.success !== true) showMessage('error', '未能返回插件中心，请重试')
  } catch {
    showMessage('error', '未能返回插件中心，请重试')
  } finally {
    leavingWorkshop.value = false
  }
}

async function closeSettings({ saved = false, trackUpdate = false } = {}) {
  if (!settingsOpen.value || disposed || (settingsSaving.value && !saved)) return
  const didSave = Boolean(saved || settingsSavedInSession.value)
  const shouldTrack = Boolean(trackUpdate || settingsTrackUpdate.value)
  settingsSavedInSession.value = false
  settingsTrackUpdate.value = false
  settingsOpen.value = false
  initialSettingsRequest?.abort()
  initialSettingsRequest = null
  initialSettingsMeta.value = null
  const scroll = savedScroll
  savedScroll = null
  if (didSave || !state.value) {
    void loadState({ silent: Boolean(state.value) }).then(() => {
      if (shouldTrack && !disposed && !settingsOpen.value && running.value) {
        startPolling()
      }
    })
  } else {
    void loadSection()
    if (running.value) startPolling()
  }
  await nextTick()
  if (disposed || settingsOpen.value) return
  settingsButton.value?.focus({ preventScroll: true })
  if (scroll?.element.isConnected) scroll.element.scrollTop = scroll.top
}

async function saveSettings(config) {
  if (settingsSaving.value || !settingsOpen.value) return
  settingsSaving.value = true
  settingsError.value = ''
  const willTriggerUpdate = Boolean(
    config?.update_now && config?.enabled && Array.isArray(config?.selected_servers) && config.selected_servers.length,
  )
  try {
    unwrapEnvelope(await host.saveConfig(config))
    if (disposed) return
    settingsSavedInSession.value = true
    if (willTriggerUpdate) settingsTrackUpdate.value = true
    const msg = willTriggerUpdate ? '已保存设置，正在后台启动封面更新' : '已保存设置'
    if (willTriggerUpdate) host.haptic('medium')
    host.notify('success', msg)
    // 保存后留在设置页，不再自动关闭设置页面；由用户手动点击返回/详情页退出
    settingsRef.value?.markSaved?.(config, msg)
  } catch (error) {
    if (!disposed) settingsError.value = error?.message || '保存设置失败，请重试'
  } finally {
    settingsSaving.value = false
  }
}

async function runPost(actionKey, path, payload = {}, { silentSuccess = false, hapticStyle = 'light' } = {}) {
  if (busyAction.value) return false
  if (!host.isAdmin.value) {
    showMessage('warning', '当前账号为只读权限，管理操作需要管理员权限')
    return false
  }
  busyAction.value = actionKey
  errorText.value = ''
  try {
    const raw = await host.apiPost(path, payload)
    unwrapEnvelope(raw)
    const msg = extractEnvelopeMessage(raw)
    host.haptic(hapticStyle)
    if (!silentSuccess && msg) showMessage('success', msg)
    emit('action')
    await loadState({ silent: true })
    return true
  } catch (error) {
    if (error?.name === 'AbortError' || error?.code === 'ABORTED') return false
    host.haptic('error')
    const msg = error?.message || '操作失败，请重试'
    showMessage('error', msg)
    errorText.value = msg
    return false
  } finally {
    busyAction.value = ''
  }
}

async function handleGenerateAll() {
  await runPost('generate', 'generate_now', { library: '', mode: 'update' }, { hapticStyle: 'medium' })
}

async function handleStopTask() {
  await runPost('stop', 'stop_task', {}, { hapticStyle: 'warning' })
}

async function handleRotateStyles() {
  await runPost('rotate', 'rotate_styles', {}, { hapticStyle: 'light' })
}

async function handleRefresh() {
  host.haptic('light')
  await loadState({ silent: false })
}

function handleSelectTarget(encodedOrRawKey = '') {
  activeTab.value = 'style'
  if (!encodedOrRawKey) {
    selectedTargetKey.value = ''
    void host.setPreference('style_target', '')
    return
  }
  const matched = libraries.value.find(lib => lib.encoded_key === encodedOrRawKey || lib.key === encodedOrRawKey)
  selectedTargetKey.value = matched ? matched.key : ''
  void host.setPreference('style_target', selectedTargetKey.value)
  if (matched) host.emitAgent('mcg.library.select', { libraryName: matched.name, key: matched.key })
  host.haptic('light')
}

async function handleSetVariant(variant) {
  await runPost(
    `variant:${variant}`,
    'set_style_variant',
    { variant: variant === 'static' ? 'static' : 'animated', library: selectedTarget.value?.key || '' },
    { silentSuccess: true },
  )
}

async function handleSelectStyle(index) {
  const entry = styles.value.find(s => s.index === Number(index))
  if (entry) host.emitAgent('mcg.style.pick', { styleIndex: entry.index, styleName: entry.name })
  await runPost(
    `style:${index}`,
    'select_style',
    { index: Number(index), library: selectedTarget.value?.key || '' },
    { silentSuccess: false },
  )
}

function handleHoverStyle(entry) {
  const nowMs = Date.now()
  if (!entry || nowMs - lastHoverEmitAt < 4500) return
  lastHoverEmitAt = nowMs
  host.emitAgent('mcg.style.hover', { styleIndex: entry.index, styleName: entry.name })
}

async function handleSaveLibraryOverride(payload) {
  if (!payload?.library) return false
  busyAction.value = `override:${payload.library}`
  try {
    const raw = await host.apiPost('library_override', payload)
    unwrapEnvelope(raw)
    host.haptic('success')
    showMessage('success', extractEnvelopeMessage(raw) || '已保存单库独立覆写')
    await loadState({ silent: true })
    return true
  } catch (error) {
    if (error?.name === 'AbortError' || error?.code === 'ABORTED') return false
    host.haptic('error')
    showMessage('error', error?.message || '保存单库覆写失败')
    return false
  } finally {
    busyAction.value = ''
  }
}

async function handleUploadMaterial(library) {
  if (!library?.key) return false
  try {
    const uploaded = await host.pickAndUploadMaterial(library.key)
    if (uploaded) {
      await loadState({ silent: true })
      return true
    }
    return false
  } catch (error) {
    if (error?.name === 'AbortError' || error?.code === 'ABORTED') return false
    host.haptic('error')
    showMessage('error', error?.message || '上传素材失败')
    return false
  }
}

async function handleApplyCover(item, explicitTargetKey = '') {
  if (!item?.name || applyingCover.value) return false
  const targetKey = explicitTargetKey || item.target_library_key || ''
  if (!targetKey) {
    openLightbox(item)
    showMessage('info', '请在预览弹窗中选择要应用的目标媒体库')
    return false
  }
  const targetLib = libraries.value.find(lib => lib.key === targetKey)
  const targetLabel = targetLib ? targetLib.name : item.library || targetKey
  const confirmed = await askConfirm({
    title: '重新应用历史封面',
    content: `将历史封面「${item.title}」（${item.mtime}）直接重新上传并设为媒体库「${targetLabel}」的当前封面？`,
    confirmText: '立即应用',
    type: 'info',
  })
  if (!confirmed) return false
  applyingCover.value = true
  try {
    const ok = await runPost(
      `apply:${item.name}`,
      'apply_saved_cover',
      { file: item.name, library: targetKey },
      { hapticStyle: 'success' },
    )
    if (ok) {
      host.emitAgent('mcg.cover.applied', { library: targetLabel, file: item.name })
    }
    return ok
  } finally {
    applyingCover.value = false
  }
}

async function handleClearLibraryStyle(library) {
  await runPost(`clear:${library.key}`, 'clear_library_style', { library: library.key })
}

async function handleGenerateLibrary(library, mode = 'update') {
  await runPost(
    `gen:${library.key}:${mode}`,
    'generate_now',
    { library: library.key, mode: mode || 'update' },
    { hapticStyle: 'medium' },
  )
}

async function handleGeneratePreview() {
  const source = previewSourceLibrary.value
  if (!source) return
  await runPost('preview', 'generate_preview', { library: source.key }, { hapticStyle: 'medium' })
}

async function handleClearPreview() {
  await runPost('clear_preview', 'clear_preview', {})
}

function toggleQuickServer(name) {
  if (quickServers.value.includes(name)) {
    quickServers.value = quickServers.value.filter(s => s !== name)
  } else {
    quickServers.value = [...quickServers.value, name]
  }
  host.haptic('light')
}

async function handleQuickSetup(action = 'setup_and_generate') {
  const payload = action === 'dismiss'
    ? { action: 'dismiss' }
    : {
        action,
        servers: quickServers.value,
        pack_id: quickPackId.value || 'director_mix',
        variant: quickVariant.value === 'static' ? 'static' : 'animated',
        fill_titles: true,
      }
  await runPost(`quick:${action}`, 'quick_setup', payload, { hapticStyle: 'medium' })
}

async function handleApplyThemePack(pack, generate = false) {
  if (!pack?.id) return
  const confirmed = await askConfirm({
    title: generate ? `套用「${pack.name}」并立即生成` : `套用整库主题「${pack.name}」`,
    content: `${pack.desc}（已锁定的媒体库将保持不变；未配置标题的库会自动补齐中英文副标与专属配色）`,
    confirmText: generate ? '套用并生成' : '确认套用',
    type: 'info',
  })
  if (!confirmed) return
  await runPost(
    `pack:${pack.id}:${generate}`,
    'apply_theme_pack',
    { pack_id: pack.id, apply_titles: true, generate: Boolean(generate), confirmed: true },
    { hapticStyle: 'medium' },
  )
}

const QUICK_AI_PROMPTS = [
  '把全部媒体库换成导演全能混搭并立即生成',
  '把电影库封面首位钉选《星际穿越》并重新生成',
  '把动漫库锁定，其余库每天凌晨 3 点只在巨幕、焦距、叠影、胶卷里轮换',
]

async function copyPromptText(text) {
  if (!text) return
  const copied = await host.copyText(text)
  if (copied) {
    showMessage('success', `已复制咔嗒指令：「${text}」，直接发给智能助手即可`)
    host.haptic('light')
    return
  }
  showMessage('info', `直接对智能助手「咔嗒」说：「${text}」`)
}

async function handleResetAllStyles() {
  const defaultLabel = formatStyleLabel(state.value?.style_index, state.value?.style_variant)
  const confirmed = await askConfirm({
    title: '全部恢复跟随默认风格',
    content: `将让 ${ownStyleCount.value} 个单独设置的媒体库全部恢复跟随默认风格「${defaultLabel}」。已生成的封面不变，下次生成时生效。`,
    confirmText: '确认恢复',
    type: 'warn',
  })
  if (!confirmed) return
  await runPost('reset_styles', 'reset_library_styles', { confirmed: true }, { hapticStyle: 'medium' })
}

async function handleAssignStyles(generate) {
  const activeCount = state.value?.library_active || 0
  const styleCount = state.value?.style_count || 16
  const extra = activeCount > styleCount ? `，第 ${styleCount + 1} 个起从 01 循环` : ''
  const confirmed = await askConfirm({
    title: generate ? '依次分配风格并立即生成' : `依次分配动态风格 01–${String(styleCount).padStart(2, '0')}`,
    content: `将参与批量更新的 ${activeCount} 个媒体库按顺序设为动态风格 01–${String(styleCount).padStart(2, '0')}${extra}，覆盖现有单独设置${generate ? '，并立即开始生成全部封面' : ''}。`,
    confirmText: generate ? '分配并生成' : '确认分配',
    type: 'warn',
  })
  if (!confirmed) return
  await runPost(
    generate ? 'assign_gen' : 'assign',
    'assign_styles',
    { generate: Boolean(generate), confirmed: true },
    { hapticStyle: 'medium' },
  )
}

async function handleDeleteCover(item) {
  const confirmed = await askConfirm({
    title: '删除历史封面',
    content: `确认删除「${item.title}」（${item.mtime}）？删除后不可恢复，但不影响媒体库当前生效的封面。`,
    confirmText: '删除',
    type: 'error',
  })
  if (!confirmed) return
  const ok = await runPost(`del:${item.name}`, 'delete_saved_cover', { file: item.name }, { hapticStyle: 'warning' })
  if (ok && lightboxItem.value?.name === item.name) {
    lightboxItem.value = null
  }
}

async function handleHistoryMore() {
  if (sectionLoading.value) return
  const requestedHistoryLimit = Math.min(sections.value.history?.history_total || historyLimit.value, historyLimit.value + 16)
  await loadSection({ force: true, requestedHistoryLimit })
}

async function handleCleanCache(kind) {
  const isImages = kind === 'images'
  const confirmed = await askConfirm({
    title: isImages ? '清理封面与素材缓存' : '清理字体缓存',
    content: isImages
      ? '将删除插件下载的素材与历史封面（不影响媒体库中已经生效的封面），清理后不可恢复。'
      : '将删除已下载的内置字体缓存，下次生成封面时会自动重新获取。',
    confirmText: '确认清理',
    type: 'error',
  })
  if (!confirmed) return
  await runPost(
    `clean:${kind}`,
    isImages ? 'clean_images' : 'clean_fonts',
    { confirmed: true },
    { hapticStyle: 'warning' },
  )
}

async function handleExportPreset() {
  await host.exportPresetFile()
}

async function handleImportPreset() {
  const confirmed = await askConfirm({
    title: '导入风格方案包',
    content: '导入将按方案 JSON 更新默认风格、排版参数、标题配置与单库覆写（不修改媒体服务器连接）。是否继续选择文件？',
    confirmText: '选择 JSON 文件',
    type: 'info',
  })
  if (!confirmed) return
  const ok = await host.pickAndImportPresetFile({ merge: false })
  if (ok) await loadState({ silent: true })
}

async function handleMinimize({ outsideApp = false } = {}) {
  if (!state.value) return
  await host.minimizeToCapsule(state.value, { outsideApp })
}

function openLightbox(item) {
  lightboxItem.value = item
  lightboxTargetKey.value = item?.target_library_key || libraries.value[0]?.key || ''
}

function openLibraryCover(library) {
  if (!library?.thumb) return
  lightboxItem.value = {
    name: `${library.name}.jpg`,
    title: library.name,
    mtime: library.status?.time || '当前封面',
    size: library.server || '',
    src: library.thumb,
    raw_url: library.raw_url || library.thumb,
    is_animated: false,
    readonly: true,
  }
}

async function handleSaveLightbox() {
  if (!lightboxItem.value || savingMedia.value) return
  savingMedia.value = true
  try {
    await host.saveCover(lightboxItem.value)
  } finally {
    savingMedia.value = false
  }
}

async function handleShareLightbox() {
  if (!lightboxItem.value || sharingMedia.value) return
  sharingMedia.value = true
  try {
    await host.shareCover(lightboxItem.value)
  } finally {
    sharingMedia.value = false
  }
}

function handleBackPress() {
  if (settingsOpen.value) {
    if (!settingsSaving.value && !settingsRef.value?.onBack?.()) void closeSettings()
    return true
  }
  if (host.fileBrowserState.value.open) {
    host.closeFileBrowser()
    return true
  }
  if (fallbackConfirm.value.open) {
    resolveFallbackConfirm(false)
    return true
  }
  if (lightboxItem.value) {
    lightboxItem.value = null
    return true
  }
  if (activeTab.value !== 'style') {
    activeTab.value = 'style'
    return true
  }
  return false
}

defineExpose({ onBack: handleBackPress })

watch(
  host.pluginId,
  () => {
    settingsOpen.value = false
    initialSettingsRequest?.abort()
    initialSettingsMeta.value = null
    galleryReady.value = false
    activeTab.value = 'style'
    state.value = null
    sections.value = {}
    historyLimit.value = 8
    lightboxItem.value = null
    stopPolling()
    loadState({ silent: false })
  },
)

function syncShellHeaderButton() {
  unregisterHeaderBtn?.()
  unregisterHeaderBtn = null
  if (!isWebAppPage.value || !host.canHeaderButton.value || !state.value) return
  unregisterHeaderBtn = host.registerHeaderButton(
    running.value
      ? {
          icon: 'mdi-stop',
          title: '停止生成封面',
          color: 'error',
          action: () => { void handleStopTask() },
        }
      : {
          icon: 'mdi-play',
          title: '生成全部封面',
          color: 'primary',
          disabled: !state.value.enabled || Boolean(busyAction.value),
          action: () => { void handleGenerateAll() },
        },
  )
}

watch(activeTab, nextTab => {
  shellTabsCtrl?.update?.(nextTab)
  void loadSection()
  void host.setPreference('active_tab', nextTab)
})
watch(settingsRef, instance => instance?.focusHeading())
watch([isWebAppPage, running, () => state.value?.enabled, busyAction], syncShellHeaderButton)
watch(
  () => host.isOnline.value,
  (online, prevOnline) => {
    if (online && prevOnline === false && !disposed && !settingsOpen.value) {
      sseSub?.reconnect?.()
      void loadState({ silent: true })
    }
  },
)

function handleVisibilityResume() {
  if (document.hidden || disposed || settingsOpen.value) return
  if (running.value) {
    void pollTaskState()
  } else if (!sseConnected.value && state.value) {
    sseSub?.reconnect?.()
  }
}

onMounted(() => {
  emit('layout', { maxWidth: '78rem' })
  document.addEventListener('visibilitychange', handleVisibilityResume)
  host.registerBack(handleBackPress)
  const dispatchExternalAction = ({ actionId }) => {
    if (actionId === 'generate') void handleGenerateAll()
    else if (actionId === 'stop') void handleStopTask()
    else if (actionId === 'rotate') void handleRotateStyles()
    else if (actionId === 'refresh') void loadState({ silent: true })
  }
  host.registerCapsuleAction(dispatchExternalAction)
  host.registerWidgetAction(dispatchExternalAction)

  if (props.appFullscreen && host.canShellTabs.value) {
    shellTabsCtrl = host.registerShellTabs({
      items: TABS.map(t => ({ title: t.label, tab: t.key, icon: t.icon })),
      selected: activeTab.value,
      onSelect: tabKey => {
        if (TABS.some(t => t.key === tabKey)) activeTab.value = tabKey
      },
    })
  }

  void host.getPreference('active_tab').then(savedTab => {
    if (!disposed && typeof savedTab === 'string' && TABS.some(t => t.key === savedTab)) {
      activeTab.value = savedTab
      shellTabsCtrl?.update?.(savedTab)
    }
  })
  void host.getPreference('style_target').then(savedTarget => {
    if (!disposed && typeof savedTarget === 'string') {
      selectedTargetKey.value = savedTarget
    }
  })

  sseSub = host.subscribeEvents(handleSseEvent, handleSseStatus)
  void loadState({ silent: false })
})

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', handleVisibilityResume)
  unregisterHeaderBtn?.()
  unregisterHeaderBtn = null
  shellTabsCtrl?.dispose?.()
  shellTabsCtrl = null
  sseSub?.close?.()
  sseSub = null
  stopSettingsWarmup?.()
  disposed = true
  cancelWarmup()
  initialSettingsRequest?.abort()
  stateRequest?.abort()
  cancelSection()
  stopPolling()
  if (fallbackConfirm.value.open) resolveFallbackConfirm(false)
  if (feedbackTimer) window.clearTimeout(feedbackTimer)
})
</script>

<template>
  <template v-if="settingsOpen">
    <component
      :is="settingsComponent"
      v-if="settingsComponent"
      ref="settingsRef"
      :api="api"
      :host-sdk="hostSdk"
      :native-host="nativeHost"
      :plugin-id="pluginId"
      :source-plugin-id="sourcePluginId"
      inline
      :app-fullscreen="appFullscreen"
      :saving="settingsSaving"
      :save-error="settingsError"
      :initial-meta="initialSettingsMeta"
      @save="saveSettings"
      @close="closeSettings()"
      @dismiss="emit('close')"
      @switch="closeSettings()"
    />
    <div
      v-else
      class="mcg-shell mcg-theme-scope mcg-form"
      :class="{ 'mcg-app-runtime': host.isAppRuntime.value, 'mcg-dark': host.isDark.value }"
    >
      <header class="mcg-topbar" data-native-dialog-header>
        <div class="mcg-brand">
          <VIcon icon="mdi-cog-outline" :color="host.accentColor" size="22" aria-hidden="true" />
          <div>
            <h1 class="mcg-brand-title">动态封面工坊 · 设置</h1>
            <div v-if="state?.plugin_version" class="mcg-brand-sub">v{{ state.plugin_version }}</div>
          </div>
        </div>
        <div class="mcg-topbar-actions">
          <button
            v-if="!host.isAppRuntime.value"
            type="button"
            class="mcg-action-btn mcg-action-btn--line mcg-action-btn--icon"
            aria-label="关闭"
            title="关闭"
            @click="emit('close')"
          >
            <VIcon icon="mdi-close" size="18" aria-hidden="true" />
          </button>
        </div>
      </header>
      <div v-if="settingsLoadError" role="alert" class="mcg-banner mcg-banner--error">
        <div class="mcg-banner-text">设置组件加载失败，请重试。</div>
        <div class="mcg-banner-actions">
          <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="loadSettingsComponent">重试</button>
        </div>
      </div>
      <WaveLoader v-else label="正在打开设置" />
    </div>
  </template>
  <div
    id="mcg-page"
    class="mcg-shell mcg-theme-scope"
    :class="{ 'mcg-app-runtime': host.isAppRuntime.value, 'mcg-dark': host.isDark.value, 'mcg-view-inactive': settingsOpen }"
    :inert="settingsOpen || undefined"
    :aria-hidden="settingsOpen || undefined"
  >
    <!-- 顶部栏 -->
    <header class="mcg-topbar" data-native-dialog-header>
      <div class="mcg-brand">
        <VIcon icon="mdi-palette-swatch-outline" :color="host.accentColor" size="22" aria-hidden="true" />
        <div>
          <h1 class="mcg-brand-title">动态封面工坊</h1>
          <div v-if="state?.plugin_version" class="mcg-brand-sub">
            v{{ state.plugin_version }}
            <span v-if="sseConnected" class="mcg-live-badge" title="实时事件流已连接">LIVE</span>
          </div>
        </div>
      </div>

      <div class="mcg-topbar-actions">
        <button
          v-if="host.canMinimize.value"
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
          title="最小化为悬浮胶囊（Android 已授悬浮窗权限时自动支持桌面悬浮）"
          @click="handleMinimize()"
        >
          <VIcon icon="mdi-picture-in-picture-bottom-right-outline" size="16" aria-hidden="true" />
          <span>悬浮窗</span>
        </button>

        <button
          v-if="showSwitch"
          ref="settingsButton"
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
          @click="openSettings"
        >
          <VIcon icon="mdi-cog-outline" size="16" aria-hidden="true" />
          <span>设置</span>
        </button>

        <button
          v-if="isWebAppPage"
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
          :disabled="leavingWorkshop"
          @click="exitWebWorkshop"
        >
          <VIcon icon="mdi-arrow-left" size="16" aria-hidden="true" />
          <span>返回插件中心</span>
        </button>

        <button
          v-else-if="(showClose && !host.isAppRuntime.value) || (appFullscreen && host.isAppRuntime.value)"
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--icon"
          aria-label="关闭"
          title="关闭"
          @click="emit('close')"
        >
          <VIcon icon="mdi-close" size="18" aria-hidden="true" />
        </button>
      </div>
    </header>

    <!-- 离线与权限状态提示 -->
    <div v-if="!host.isOnline.value" role="status" aria-live="polite" class="mcg-banner mcg-banner--warn">
      <div class="mcg-banner-text">当前处于离线状态，已暂停自动刷新；恢复网络连接后可点击刷新。</div>
    </div>
    <div v-if="!host.isAdmin.value" role="status" class="mcg-banner">
      <div class="mcg-banner-text">当前为只读浏览模式：可预览 16 款封面风格与历史封面，管理修改需管理员账号。</div>
    </div>

    <!-- 反馈与错误 -->
    <div v-if="inlineFeedback" role="status" aria-live="polite" class="mcg-banner" :class="{ 'mcg-banner--error': inlineFeedback.level === 'error', 'mcg-banner--warn': inlineFeedback.level === 'warning' }">
      <div class="mcg-banner-text">{{ inlineFeedback.text }}</div>
    </div>

    <div v-if="errorText" class="mcg-banner mcg-banner--error">
      <div class="mcg-banner-text">{{ errorText }}</div>
      <div class="mcg-banner-actions">
        <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="handleRefresh">重试</button>
      </div>
    </div>

    <!-- 初次加载与切换过渡 -->
    <WaveLoader v-if="loading && !state" label="正在加载动态封面工坊" />

    <template v-else-if="state">
      <!-- 新用户 30 秒快速出图引导（轻 UI 一键出图 + 咔嗒 AI 懒人定制） -->
      <section v-if="onboarding?.show && host.isAdmin.value" class="mcg-onboard" aria-label="快速上手引导">
        <div class="mcg-onboard-head">
          <div>
            <div class="mcg-onboard-kicker"><span class="mcg-kicker-dot" aria-hidden="true" /><span>30 秒首屏出图 · 轻界面 × 咔嗒 AI 全托管</span></div>
            <h2 class="mcg-onboard-title">手动一键懒人出图，或一句话让「咔嗒」AI 定制全库封面</h2>
          </div>
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
            :disabled="Boolean(busyAction)"
            @click="handleQuickSetup('dismiss')"
          >
            跳过引导
          </button>
        </div>

        <div class="mcg-onboard-pillars">
          <div class="mcg-onboard-pillar mcg-onboard-pillar--sky">
            <div class="mcg-onboard-pillar-title">
              <VIcon icon="mdi-flash-outline" size="16" :color="host.accentColor" aria-hidden="true" />
              <span>手动一键懒人出图</span>
            </div>
            <div class="mcg-onboard-pillar-desc">
              自动识别服务器与 50+ 常见中文库中英副标及配色，选套主题套装即可让全库自动配不同动态风格，零手写配置。
            </div>
          </div>
          <div class="mcg-onboard-pillar mcg-onboard-pillar--celadon">
            <div class="mcg-onboard-pillar-title">
              <VIcon icon="mdi-sparkles" size="16" :color="host.accentColor" aria-hidden="true" />
              <span>AI 自定义懒人定制化出图</span>
            </div>
            <div class="mcg-onboard-pillar-desc">
              想指定 C 位代表作、排除某部剧照、单库换字体或设定时轮换？无需翻复杂表单，直接一句话交给智能助手「咔嗒」全权代办：
            </div>
            <div class="mcg-ai-prompts">
              <button
                v-for="(prompt, pi) in QUICK_AI_PROMPTS"
                :key="pi"
                type="button"
                class="mcg-ai-chip"
                title="点击复制这条咔嗒指令"
                @click="copyPromptText(prompt)"
              >
                <VIcon icon="mdi-content-copy" size="12" aria-hidden="true" />
                <span>「{{ prompt }}」</span>
              </button>
            </div>
          </div>
        </div>

        <div class="mcg-onboard-step">
          <div class="mcg-onboard-label"><span class="mcg-step-badge">01</span><span>绑定媒体服务器（已自动识别 Emby / Jellyfin / 极影视）</span></div>
          <div v-if="onboarding.available_servers?.length" class="mcg-onboard-chips">
            <button
              v-for="srv in onboarding.available_servers"
              :key="srv.name"
              type="button"
              class="mcg-target"
              :class="{ 'mcg-target--on': quickServers.includes(srv.name) }"
              @click="toggleQuickServer(srv.name)"
            >
              <VIcon :icon="quickServers.includes(srv.name) ? 'mdi-check-circle' : 'mdi-circle-outline'" size="15" aria-hidden="true" />
              <span>{{ srv.name }}</span>
            </button>
          </div>
          <div v-else class="mcg-section-note">
            尚未在 MoviePilot 中检测到已启用的 Emby / Jellyfin / 极影视服务器，请先前往系统设置添加媒体服务器。
          </div>
        </div>

        <div class="mcg-onboard-step">
          <div class="mcg-onboard-label"><span class="mcg-step-badge">02</span><span>挑选一套整库主题与封面形态（自动配齐中英副标与不重样动态风格）</span></div>
          <div class="mcg-onboard-chips">
            <button
              v-for="pack in themePacks"
              :key="pack.id"
              type="button"
              class="mcg-target"
              :class="{ 'mcg-target--on': quickPackId === pack.id }"
              @click="quickPackId = pack.id"
            >
              <span class="mcg-color-dot" :style="{ backgroundColor: pack.swatches?.[0] || '#2FA97C' }" />
              <span>{{ pack.name }}</span>
            </button>
          </div>
          <div class="mcg-onboard-row">
            <div class="mcg-seg" role="group" aria-label="动静形态">
              <button
                type="button"
                class="mcg-seg-item"
                :class="{ 'mcg-seg-item--on': quickVariant === 'animated' }"
                @click="quickVariant = 'animated'"
              >
                动态 GIF（推荐）
              </button>
              <button
                type="button"
                class="mcg-seg-item"
                :class="{ 'mcg-seg-item--on': quickVariant === 'static' }"
                @click="quickVariant = 'static'"
              >
                高清静态
              </button>
            </div>
            <div class="mcg-banner-actions">
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="Boolean(busyAction) || !onboarding.available_servers?.length"
                @click="handleQuickSetup('setup')"
              >
                仅保存配置
              </button>
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--solid mcg-action-btn--sm"
                :disabled="Boolean(busyAction) || !onboarding.available_servers?.length"
                @click="handleQuickSetup('setup_and_generate')"
              >
                <VIcon icon="mdi-rocket-launch-outline" size="15" aria-hidden="true" />
                <span>一键配置并立即出图</span>
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- 状态头与场记板 -->
      <section class="mcg-top">
        <h2 class="mcg-status-heading">
          <span
            class="mcg-dot"
            :class="running ? 'mcg-dot-run' : (state.enabled ? 'mcg-dot-ok' : 'mcg-dot-off')"
          />
          <span class="mcg-status-text">{{ statusHeading }}</span>
        </h2>

        <div class="mcg-top-actions">
          <template v-if="running">
            <button
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-act-refresh"
              :disabled="Boolean(busyAction)"
              @click="handleRefresh"
            >
              <VIcon icon="mdi-refresh" size="16" aria-hidden="true" />
              <span>刷新进度</span>
            </button>
            <button
              type="button"
              class="mcg-action-btn mcg-action-btn--danger"
              :disabled="Boolean(busyAction)"
              @click="handleStopTask"
            >
              <VIcon icon="mdi-stop" size="16" aria-hidden="true" />
              <span>停止</span>
            </button>
          </template>
          <template v-else>
            <button
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-act-refresh"
              :disabled="Boolean(busyAction)"
              @click="handleRefresh"
            >
              <VIcon icon="mdi-refresh" size="16" aria-hidden="true" />
              <span>刷新</span>
            </button>
            <button
              type="button"
              class="mcg-action-btn mcg-action-btn--solid mcg-act-go"
              :disabled="Boolean(busyAction) || !state.enabled"
              @click="handleGenerateAll"
            >
              <VIcon icon="mdi-play" size="16" aria-hidden="true" />
              <span>生成全部封面</span>
            </button>
          </template>
        </div>

        <div v-if="statusNote" class="mcg-top-note" :class="{ 'mcg-top-now': running }">
          {{ statusNote }}
        </div>

        <div v-if="!running && failedLibraries.length" class="mcg-fail-summary" role="status">
          <div class="mcg-fail-summary-head">
            <span class="mcg-fail-summary-title">
              <VIcon icon="mdi-alert-circle-outline" size="15" aria-hidden="true" />
              <span>最近有 {{ failedLibraries.length }} 个媒体库生成失败</span>
            </span>
            <button
              v-if="activeTab !== 'libraries'"
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
              @click="activeTab = 'libraries'"
            >
              查看媒体库
            </button>
          </div>
          <ul class="mcg-fail-summary-list">
            <li v-for="lib in failedLibraries.slice(0, 5)" :key="lib.key" class="mcg-fail-summary-item">
              <strong>{{ lib.name }}</strong>
              <span>{{ lib.status?.message || '生成失败' }}</span>
            </li>
            <li v-if="failedLibraries.length > 5" class="mcg-fail-summary-more">
              另有 {{ failedLibraries.length - 5 }} 个失败项，请前往「媒体库」页签查看全部明细
            </li>
          </ul>
        </div>

        <!-- 宽屏媒体库看台 -->
        <div
          v-if="libraries.length"
          class="mcg-reel"
          :style="{ '--mcg-cols': Math.min(libraries.length, 10) }"
        >
          <button
            v-for="(lib, idx) in libraries"
            :key="lib.key"
            type="button"
            class="mcg-frame"
            :class="{
              'mcg-frame-on': lib.key === selectedTargetKey,
              'mcg-frame-empty': !lib.thumb && !lib.status,
            }"
            :data-lib="lib.name"
            :data-now="running && task.library === lib.name ? '' : undefined"
            :data-ok="(!running || task.library !== lib.name) && lib.status && lib.status.outcome !== 'skipped' && lib.status.outcome !== 'local' && lib.status.ok ? '' : undefined"
            :data-fail="(!running || task.library !== lib.name) && lib.status && lib.status.outcome !== 'skipped' && lib.status.outcome !== 'local' && !lib.status.ok ? '' : undefined"
            :title="lib.status && !lib.status.ok && lib.status.message ? `${lib.name}（失败：${lib.status.message}）· 点击切换风格` : `${lib.name}：点击给它切换风格`"
            @click="handleSelectTarget(lib.encoded_key)"
          >
            <div class="mcg-frame-head">
              <span class="mcg-frame-no">{{ String(idx + 1).padStart(2, '0') }}</span>
              <span class="mcg-frame-flag" />
            </div>
            <div class="mcg-frame-text">{{ lib.name }}</div>
            <div class="mcg-frame-sub">
              {{ lib.own_style ? formatStyleLabel(lib.own_index, lib.own_variant) : (!lib.thumb && !lib.status ? '等待第一次生成' : '跟随默认') }}
            </div>
            <div class="mcg-frame-rule"><span /></div>
          </button>
        </div>

        <!-- 场记板拍板进度条 -->
        <div class="mcg-clap" role="progressbar" :aria-valuenow="running ? progressPercent : 0" aria-valuemin="0" aria-valuemax="100">
          <div v-if="running" class="mcg-clap-fill" :style="{ width: `${progressPercent}%` }" />
        </div>

        <!-- 四栏状态表 -->
        <div class="mcg-slate">
          <div v-for="field in slateFields" :key="field.label" class="mcg-field">
            <div class="mcg-field-label">{{ field.label }}</div>
            <div class="mcg-field-value" :title="field.title || field.value">{{ field.value }}</div>
          </div>
        </div>
      </section>

      <!-- 全局警告提示 -->
      <div v-if="warnings.length" class="mcg-banner mcg-banner--warn mt-4">
        <div class="mcg-banner-text">
          <VIcon icon="mdi-alert-outline" size="16" color="#C98A1B" class="mr-1" aria-hidden="true" />
          {{ warnings.join('；') }}
        </div>
        <div v-if="showSwitch" class="mcg-banner-actions">
          <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="openSettings">
            去设置
          </button>
        </div>
      </div>

      <!-- 4 页签栏 -->
      <nav class="mcg-nav-tabs" role="tablist" aria-label="功能页签">
        <button
          v-for="tab in TABS"
          :key="tab.key"
          :data-mcg-tab="tab.key"
          type="button"
          role="tab"
          class="mcg-nav-tab"
          :class="{ 'mcg-nav-tab--active': activeTab === tab.key }"
          :aria-selected="activeTab === tab.key"
          @click="activeTab = tab.key"
        >
          <VIcon :icon="tab.icon" size="16" aria-hidden="true" />
          <span>{{ tab.label }}</span>
          <span v-if="tabCounts[tab.key]" class="mcg-nav-count">{{ tabCounts[tab.key] }}</span>
        </button>
      </nav>

      <div v-if="sectionError" class="mcg-banner mcg-banner--error" role="alert">
        <div class="mcg-banner-text">{{ sectionError }}</div>
        <div class="mcg-banner-actions">
          <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="loadSection({ force: true })">重试</button>
        </div>
      </div>
      <div v-if="activeTab !== 'style' && sectionLoading === activeTab && !sections[activeTab]" class="py-4" role="status">
        <div class="mcg-section-note">正在读取{{ TABS.find(tab => tab.key === activeTab)?.label }}…</div>
        <VSkeletonLoader aria-hidden="true" type="list-item-two-line, article" />
      </div>

      <!-- Tab 1: 风格画廊 -->
      <section
        role="tabpanel"
        :class="{ 'mcg-view-inactive': activeTab !== 'style' }"
        :inert="activeTab !== 'style' || undefined"
        :aria-hidden="activeTab !== 'style' || undefined"
      >
        <div class="mcg-bar">
          <div v-if="libraries.length" class="mcg-targets">
            <span class="mcg-targets-label">应用到</span>
            <button
              type="button"
              class="mcg-target"
              :class="{ 'mcg-target--on': !selectedTarget }"
              :disabled="Boolean(busyAction)"
              @click="handleSelectTarget('')"
            >
              <span>所有媒体库</span>
            </button>
            <button
              v-for="lib in libraries"
              :key="lib.key"
              type="button"
              class="mcg-target"
              :class="{ 'mcg-target--on': selectedTarget?.key === lib.key }"
              :title="lib.name"
              :disabled="Boolean(busyAction)"
              @click="handleSelectTarget(lib.encoded_key)"
            >
              <span>{{ lib.name }}</span>
              <span v-if="lib.own_style" class="mcg-target-no">{{ String(lib.own_index).padStart(2, '0') }}</span>
            </button>
          </div>

          <div class="mcg-seg" role="group" aria-label="封面形态">
            <button
              type="button"
              class="mcg-seg-item"
              :class="{ 'mcg-seg-item--on': activeVariant === 'animated' }"
              :disabled="Boolean(busyAction)"
              @click="handleSetVariant('animated')"
            >
              <span>动态</span>
              <span class="mcg-rec">推荐</span>
            </button>
            <button
              type="button"
              class="mcg-seg-item"
              :class="{ 'mcg-seg-item--on': activeVariant === 'static' }"
              :disabled="Boolean(busyAction)"
              @click="handleSetVariant('static')"
            >
              <span>静态</span>
            </button>
          </div>
        </div>

        <!-- 单库设置提示条 -->
        <div v-if="selectedTarget" class="mcg-banner">
          <div class="mcg-banner-text">
            <template v-if="selectedTarget.own_style">
              「{{ selectedTarget.name }}」单独使用「{{ formatStyleLabel(selectedTarget.own_index, selectedTarget.own_variant) }}」，不跟随默认风格。
            </template>
            <template v-else>
              「{{ selectedTarget.name }}」当前跟随默认风格「{{ formatStyleLabel(state.style_index, state.style_variant) }}」。点击下方任意风格可单独指定。
            </template>
          </div>
          <div class="mcg-banner-actions">
            <button
              v-if="selectedTarget.own_style"
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
              :disabled="Boolean(busyAction)"
              @click="handleClearLibraryStyle(selectedTarget)"
            >
              恢复跟随默认
            </button>
            <button
              v-if="!running"
              type="button"
              class="mcg-action-btn mcg-action-btn--solid mcg-action-btn--sm"
              :disabled="Boolean(busyAction)"
              @click="handleGenerateLibrary(selectedTarget)"
            >
              生成这个媒体库
            </button>
          </div>
        </div>

        <!-- 本地预览已生成时置于上方 -->
        <div v-if="localPreview && previewSourceLibrary" class="mcg-banner">
          <div class="mcg-banner-text">
            <template v-if="localPreview.stale">
              下面是「{{ localPreview.library }}」在 {{ localPreview.time }} 生成的预览，风格代码在那之后更新过，重新生成才是最新效果。
            </template>
            <template v-else>
              下面是你的媒体库「{{ localPreview.library }}」的真实效果（{{ localPreview.time }} 生成）。
            </template>
          </div>
          <div v-if="!running" class="mcg-banner-actions">
            <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" :disabled="Boolean(busyAction)" @click="handleClearPreview">
              看示例图
            </button>
            <button type="button" class="mcg-action-btn mcg-action-btn--sm" :disabled="Boolean(busyAction)" @click="handleGeneratePreview">
              用「{{ previewSourceLibrary.name }}」重新生成
            </button>
          </div>
        </div>

        <!-- 16 款风格画廊 -->
        <StyleGallery
          :styles="styles"
          :selected-index="activeStyleIndex"
          :variant="activeVariant"
          :asset-base="state.asset_base"
          :static-asset-base="state.static_asset_base"
          :plugin-version="state.plugin_version"
          :local-styles="localPreview?.styles || null"
          :normalize-url="host.normalizePluginUrl"
          :prime="!galleryReady"
          :motion-concurrency="host.isAppRuntime.value ? 4 : 6"
          :disabled="Boolean(busyAction)"
          @select="handleSelectStyle"
          @hover="handleHoverStyle"
          @ready="onGalleryReady"
        />

        <!-- 尚未生成本地预览时的底部引导条 -->
        <div v-if="!localPreview && previewSourceLibrary && !running" class="mcg-banner mt-5">
          <div class="mcg-banner-text">
            上面是示例图。想看自己片库套用这 {{ styles.length }} 款风格的真实效果，可以生成一份本地预览，不会改动媒体库封面。
          </div>
          <div class="mcg-banner-actions">
            <button type="button" class="mcg-action-btn mcg-action-btn--sm" :disabled="Boolean(busyAction)" @click="handleGeneratePreview">
              <VIcon icon="mdi-image-multiple-outline" size="15" aria-hidden="true" />
              <span>用「{{ previewSourceLibrary.name }}」生成预览</span>
            </button>
          </div>
        </div>
      </section>

      <component
        :is="sectionPanels[activeTab]"
        v-if="activeTab !== 'style' && sectionPanels[activeTab] && sections[activeTab]"
        :key="activeTab"
        v-bind="sectionProps[activeTab]"
      />
    </template>

    <!-- 封面原图预览 Lightbox -->
    <VDialog
      :model-value="Boolean(lightboxItem)"
      max-width="760"
      :content-class="host.dialogContentClass.value"
      @update:model-value="val => { if (!val) lightboxItem = null }"
    >
      <VCard v-if="lightboxItem">
        <VCardTitle class="d-flex align-center justify-space-between">
          <span class="text-truncate">{{ lightboxItem.title }}</span>
          <VBtn icon="mdi-close" variant="text" size="small" aria-label="关闭预览" @click="lightboxItem = null" />
        </VCardTitle>
        <VCardText class="mcg-lightbox-body">
          <img
            class="mcg-lightbox-img"
            :src="host.normalizePluginUrl(lightboxItem.raw_url || lightboxItem.src)"
            :alt="lightboxItem.title"
          >
          <div class="text-caption text-medium-emphasis">
            {{ lightboxItem.mtime }}<template v-if="lightboxItem.size"> · {{ lightboxItem.size }}</template>
          </div>
          <VSelect
            v-if="!lightboxItem.readonly && libraries.length"
            v-model="lightboxTargetKey"
            label="应用到目标媒体库"
            :items="libraries.map(lib => ({ title: `${lib.name}${lib.server ? `（${lib.server}）` : ''}`, value: lib.key }))"
            density="compact"
            variant="outlined"
            :color="host.accentColor"
            :menu-props="host.selectMenuProps.value"
            :list-props="host.selectListProps.value"
            hide-details
          />
        </VCardText>
        <VCardActions v-if="!lightboxItem.readonly" class="flex-wrap ga-2 px-4 pb-4">
          <VBtn
            :color="host.badColor"
            variant="text"
            prepend-icon="mdi-delete-outline"
            :disabled="Boolean(busyAction) || applyingCover"
            @click="handleDeleteCover(lightboxItem)"
          >
            删除
          </VBtn>
          <VSpacer />
          <VBtn
            v-if="libraries.length && lightboxTargetKey"
            :color="host.accentColor"
            variant="tonal"
            prepend-icon="mdi-restore"
            :loading="applyingCover"
            :disabled="Boolean(busyAction)"
            @click="handleApplyCover(lightboxItem, lightboxTargetKey)"
          >
            设为当前封面
          </VBtn>
          <VBtn
            v-if="host.isAppRuntime.value && host.canShare.value"
            variant="tonal"
            prepend-icon="mdi-share-variant-outline"
            :loading="sharingMedia"
            @click="handleShareLightbox"
          >
            {{ host.isHarmony.value ? '存相册转发' : '分享' }}
          </VBtn>
          <VBtn
            :color="host.accentColor"
            variant="flat"
            :prepend-icon="host.isAppRuntime.value ? 'mdi-content-save-outline' : 'mdi-download-outline'"
            :loading="savingMedia"
            @click="handleSaveLightbox"
          >
            {{ host.isAppRuntime.value ? '保存到相册' : '下载原图' }}
          </VBtn>
        </VCardActions>
      </VCard>
    </VDialog>

    <!-- 宿主无 confirm 时的内置确认弹窗兜底 -->
    <VDialog
      :model-value="fallbackConfirm.open"
      max-width="440"
      :content-class="host.dialogContentClass.value"
      @update:model-value="val => { if (!val) resolveFallbackConfirm(false) }"
    >
      <VCard>
        <VCardTitle>{{ fallbackConfirm.title }}</VCardTitle>
        <VCardText>{{ fallbackConfirm.content }}</VCardText>
        <VCardActions>
          <VSpacer />
          <VBtn variant="text" @click="resolveFallbackConfirm(false)">{{ fallbackConfirm.cancelText }}</VBtn>
          <VBtn
            :color="fallbackConfirm.destructive ? host.badColor : host.accentColor"
            variant="flat"
            @click="resolveFallbackConfirm(true)"
          >
            {{ fallbackConfirm.confirmText }}
          </VBtn>
        </VCardActions>
      </VCard>
    </VDialog>

    <!-- 跨端服务器目录与字体浏览弹窗 -->
    <ServerFileBrowserModal :host="host" />
  </div>
</template>
