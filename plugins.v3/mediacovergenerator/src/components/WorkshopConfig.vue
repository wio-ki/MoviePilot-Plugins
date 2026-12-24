<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowReactive, watch } from 'vue'
import { unwrapEnvelope, usePluginHost } from '../utils/host'
import { scheduleBackground } from '../utils/background'
import RotateStyleEditor from './RotateStyleEditor.vue'
import ServerFileBrowserModal from './ServerFileBrowserModal.vue'
import WaveLoader from './WaveLoader.vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: null },
  hostSdk: { type: Object, default: null },
  nativeHost: { type: Object, default: null },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
  inline: { type: Boolean, default: false },
  appFullscreen: { type: Boolean, default: false },
  saving: { type: Boolean, default: false },
  saveError: { type: String, default: '' },
  initialMeta: { type: Promise, default: null },
})

const emit = defineEmits(['save', 'close', 'switch', 'layout', 'dismiss'])

const host = usePluginHost(props)

const ACCENT = host.accentColor
const SWITCH_COLOR = 'var(--mcg-switch, #5E6D55)'
// 多端多选下拉框收起态统一展示单行「已选 N 项」，仅在下拉面板中勾选明细，避免多选后撑高拉长输入框
function formatSelectedSummary(values, items) {
  if (!Array.isArray(values) || !values.length) return ''
  const map = new Map((Array.isArray(items) ? items : []).map(item => [item?.value, item?.title ?? String(item?.value ?? '')]))
  return values.map(v => map.get(v) ?? String(v)).join('、')
}

const CONFIG_TABS = [
  { key: 'basic', label: '基础', icon: 'mdi-tune-variant' },
  { key: 'title', label: '标题', icon: 'mdi-format-title' },
  { key: 'typography', label: '字体排版', icon: 'mdi-format-font' },
  { key: 'motion', label: '动图设置', icon: 'mdi-play-box-multiple-outline' },
  { key: 'storage', label: '目录与历史', icon: 'mdi-folder-outline' },
]

const PANEL_LOADERS = {
  title: () => import('./ConfigTitle.vue'),
  typography: () => import('./ConfigTypography.vue'),
  motion: () => import('./ConfigMotion.vue'),
  storage: () => import('./ConfigStorage.vue'),
}
const METADATA_PANELS = new Set(['title', 'typography'])

const CRON_PRESETS = [
  { label: '每半小时', value: '*/30 * * * *' },
  { label: '每1小时', value: '0 * * * *' },
  { label: '每天03:00', value: '0 3 * * *' },
  { label: '清空', value: '' },
]

const SORT_ITEMS = [
  { title: '随机', value: 'Random' },
  { title: '最新入库', value: 'DateCreated' },
  { title: '最新发行', value: 'PremiereDate' },
]

const NULLABLE_NUMERIC_KEYS = [
  'zh_font_size',
  'en_font_size',
  'zh_font_offset',
  'title_spacing',
  'en_line_spacing',
  'zh_letter_spacing',
  'en_letter_spacing',
]

const activeTab = ref('basic')
const heading = ref(null)
const formScrollRef = ref(null)
const loadingMeta = ref(true)
const metaError = ref('')
const loadingLibraries = ref(false)
const librariesError = ref('')
const loadedLibraryKey = ref(null)
let libraryRequest = null
let basicRequest = null
let usedInitialMeta = false
let advancedRequest = null
let stopWarmup = null
let disposed = false
const basicReady = ref(false)
const advancedReady = ref(false)
const loadedPanels = shallowReactive({})
const panelRequests = new Map()
const panelError = ref(false)
const persistedConfig = ref(null)
const localSaving = ref(false)
const localSaveError = ref('')
const savedNotice = ref('')
let savedNoticeTimer = null
const effectiveSaving = computed(() => Boolean(props.saving || localSaving.value))
const effectiveSaveError = computed(() => props.saveError || localSaveError.value)
const meta = ref({
  plugin_version: '',
  asset_base: '',
  static_asset_base: '',
  server_items: [],
  server_hint: '支持 Emby、Jellyfin 和极影视',
  ai_vision_available: null,
  style_count: 16,
  style_options: [],
  library_items: [],
  title_example: '',
  zh_font_items: [],
  en_font_items: [],
  styles: [],
  typography_presets: [],
  default_model: {},
  font_dir: '',
  custom_dir_root: '',
  output_dir_root: '',
})

const draft = reactive({
  enabled: true,
  transfer_monitor: true,
  notify: false,
  cron: '',
  rotate_style: false,
  rotate_cron: '',
  rotate_styles: [],
  delay: '',
  selected_servers: [],
  include_libraries: [],
  sort_by: 'Random',
  ai_aesthetic: false,
  title_config: '',
  cover_style: 'animated_1',
  cover_style_base: 'static_1',
  cover_style_variant: 'animated',
  zh_font_preset: 'auto',
  en_font_preset: 'auto',
  zh_font_custom: '',
  en_font_custom: '',
  zh_font_size: null,
  en_font_size: null,
  zh_font_offset: null,
  title_spacing: null,
  en_line_spacing: null,
  zh_letter_spacing: null,
  en_letter_spacing: null,
  blur_size: 50,
  color_ratio: 0.8,
  title_scale: 1.0,
  use_primary: 'auto',
  resolution: '720p',
  bg_color_mode: 'auto',
  custom_bg_color: '',
  animation_duration: 12,
  animation_fps: 15,
  animation_resolution: '400x225',
  animation_format: 'gif',
  animation_reduce_colors: 'medium',
  animation_image_count: 6,
  save_recent_covers: true,
  zspace_scheduled_local: false,
  covers_history_limit_per_library: 10,
  covers_page_history_limit: 50,
  max_cache_mb: 256,
  covers_input: '',
  covers_output: '',
})

function parseStyleIndex(baseValue, coverStyleValue) {
  const raw = String(baseValue || coverStyleValue || 'static_1')
  const parts = raw.split('_')
  const num = Number(parts[parts.length - 1])
  if (Number.isFinite(num) && num >= 1) return Math.min(meta.value.styles?.length || 16, Math.max(1, Math.trunc(num)))
  return 1
}

function normalizeRotateStyles(raw) {
  const maxIndex = Number(meta.value.style_count || meta.value.styles?.length || 16)
  if (!Array.isArray(raw)) return []
  const seen = new Set()
  const result = []
  for (const entry of raw) {
    const num = Number(entry)
    if (!Number.isInteger(num) || num < 1 || num > maxIndex || seen.has(num)) continue
    seen.add(num)
    result.push(num)
  }
  return result
}

function hydrateDraft(sourceConfig) {
  const merged = { ...(meta.value.default_model || {}), ...(sourceConfig || {}) }
  for (const key of Object.keys(draft)) {
    if (key in merged && merged[key] !== undefined) {
      draft[key] = merged[key]
    }
  }
  draft.selected_servers = Array.isArray(draft.selected_servers)
    ? [...new Set(draft.selected_servers.filter(name => typeof name === 'string' && name.trim()))]
    : typeof draft.selected_servers === 'string' && draft.selected_servers.trim() ? [draft.selected_servers] : []
  draft.title_config = typeof draft.title_config === 'string' ? draft.title_config : ''
  if (draft.bg_color_mode === 'config') {
    draft.bg_color_mode = 'auto'
  }
  const rawDelay = merged.delay
  const delayNum = Number(rawDelay)
  draft.delay = (
    rawDelay === '' || rawDelay === null || rawDelay === undefined
    || !Number.isFinite(delayNum) || Math.trunc(delayNum) === 60
  )
    ? ''
    : Math.max(5, Math.min(3600, Math.trunc(delayNum)))
  draft.include_libraries = Array.isArray(draft.include_libraries) ? [...draft.include_libraries] : []
  draft.rotate_styles = normalizeRotateStyles(draft.rotate_styles)
  if (!draft.cover_style_variant || !['animated', 'static'].includes(draft.cover_style_variant)) {
    draft.cover_style_variant = String(draft.cover_style || '').startsWith('static_') ? 'static' : 'animated'
  }
  const idx = parseStyleIndex(draft.cover_style_base, draft.cover_style)
  draft.cover_style_base = `static_${idx}`
  draft.cover_style = `${draft.cover_style_variant}_${idx}`
}

const selectedStyleIndex = computed(() => parseStyleIndex(draft.cover_style_base, draft.cover_style))
const libraryKey = computed(() => JSON.stringify([...draft.selected_servers].sort()))
const panelProps = computed(() => ({
  title: { draft, meta: meta.value, host, loadingLibraries: loadingLibraries.value, librariesError: librariesError.value, handleTitleTemplate },
  typography: { draft, meta: meta.value, host },
  motion: { draft, host },
  storage: { draft, meta: meta.value, host },
}))

const filteredLibraryItems = computed(() => {
  const servers = Array.isArray(draft.selected_servers) ? draft.selected_servers : []
  return (meta.value.library_items || []).filter(item => !item.server || servers.includes(item.server))
})

const librarySelectItems = computed(() => {
  const items = filteredLibraryItems.value
  const known = new Set(items.map(item => item.value))
  return [...items, ...draft.include_libraries.filter(value => !known.has(value)).map(value => ({ title: value, value }))]
})

const rotateStyleCatalog = computed(() => {
  if (Array.isArray(meta.value.style_options) && meta.value.style_options.length) {
    return meta.value.style_options.map(opt => {
      const idx = Number(opt.value)
      const name = String(opt.title || '').replace(/^\d{1,2}\s+/, '').trim() || `风格 ${idx}`
      return { index: idx, name, title: opt.title }
    })
  }
  if (Array.isArray(meta.value.styles) && meta.value.styles.length) {
    return meta.value.styles.map(entry => ({
      index: Number(entry.index),
      name: entry.name,
      title: `${String(entry.index).padStart(2, '0')} ${entry.name}`,
    }))
  }
  const count = Number(meta.value.style_count || 16)
  return Array.from({ length: count }, (_, idx) => ({
    index: idx + 1,
    name: `风格 ${idx + 1}`,
    title: `${String(idx + 1).padStart(2, '0')} 风格 ${idx + 1}`,
  }))
})

function validateCronExpr(raw, label) {
  const value = String(raw || '').trim()
  if (!value) return ''
  const parts = value.split(/\s+/)
  if (parts.length !== 5) return `${label} Cron 表达式需为 5 段（分 时 日 月 周），例如 0 3 * * *`
  return ''
}

const cronError = computed(() => validateCronExpr(draft.cron, '定时更新现有封面'))
const rotateCronError = computed(() => (draft.rotate_style ? validateCronExpr(draft.rotate_cron, '定时轮换风格') : ''))
const delayError = computed(() => {
  if (!draft.transfer_monitor) return ''
  const raw = draft.delay
  if (raw === '' || raw === null || raw === undefined) return ''
  const num = Number(raw)
  if (!Number.isFinite(num) || num < 5 || num > 3600) {
    return '延迟范围需为 5–3600 秒（留空默认 60 秒）'
  }
  return ''
})

const aiAestheticHint = computed(() => {
  if (!draft.ai_aesthetic) {
    return '默认关闭：优先使用本地视觉算法选图与裁图，零 Token 消耗；可手动开启或让智能助手开启'
  }
  if (meta.value.ai_vision_available === true) {
    return '已检测到宿主视觉AI：AI辅助选图，二次命中缓存不消耗token'
  }
  if (meta.value.ai_vision_available === false) {
    return '当前 MoviePilot 未启用支持视觉的 AI，将自动回退本地算法；接入视觉 AI 后自动生效'
  }
  return '借助 MoviePilot 多模态 AI 辅助选图，二次命中缓存不消耗token；无视觉 AI 时自动回退本地算法'
})

function fillTitleFromLibraries() {
  if (!draft.selected_servers.length) {
    host.notify('info', '请先在「基础」页选择媒体服务器')
    return
  }
  if (!filteredLibraryItems.value.length) {
    host.notify('info', '未获取到媒体库，请检查媒体服务器连接')
    return
  }
  const lines = draft.title_config.trimEnd().split(/\r?\n/)
  const known = new Set()
  const byName = new Map()
  for (const library of filteredLibraryItems.value) {
    if (library.has_builtin_template !== false && library.template && !byName.has(library.name)) {
      byName.set(library.name, library)
    }
  }
  let filled = 0
  for (const [index, line] of lines.entries()) {
    const match = line.match(/^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s#:][^:：]*?)\s*[:：](?:\s|$)/)
    if (!match) continue
    let key = match[1].trim()
    if (key.startsWith('"')) {
      try { key = JSON.parse(key) } catch { continue }
    } else if (key.startsWith("'")) {
      key = key.slice(1, -1).replaceAll("''", "'")
    }
    known.add(key)
    const replacement = byName.get(key)?.template?.split('\n')[2]
    if (replacement && /^\s+-\s+.+/.test(lines[index + 1] || '') && /^\s+-\s+(?:""|'')\s*$/.test(lines[index + 2] || '')) {
      lines[index + 2] = lines[index + 2].replace(/(?:""|'')\s*$/, () => replacement.trim().slice(2))
      filled += 1
    }
  }
  const blocks = []
  const unmatchedNames = new Set()
  for (const library of filteredLibraryItems.value) {
    const name = String(library.name || '').trim()
    if (!name || known.has(name)) continue
    if (library.has_builtin_template === false || !library.template) {
      unmatchedNames.add(name)
      continue
    }
    blocks.push(library.template.trimEnd())
    known.add(name)
  }
  const generatedCount = blocks.length + filled
  const unmatchedCount = unmatchedNames.size
  if (!generatedCount) {
    host.notify(
      'info',
      unmatchedCount
        ? `已匹配的内置模板均已生成；另有 ${unmatchedCount} 个未收录媒体库可在上方点击添加`
        : '全部媒体库均已配置，无需重复生成',
    )
    return
  }
  draft.title_config = [lines.join('\n'), ...blocks].filter(Boolean).join('\n\n') + '\n'
  host.haptic('light')
  host.notify(
    'success',
    unmatchedCount
      ? `已按内置模板生成 ${generatedCount} 个媒体库；另有 ${unmatchedCount} 个未收录媒体库可在上方点击添加`
      : `已按内置模板生成 ${generatedCount} 个媒体库`,
  )
}

function toOptionalNumber(value) {
  if (value === '' || value === null || value === undefined) return null
  const num = Number(value)
  return Number.isFinite(num) ? num : null
}

function toNumberWithDefault(value, fallback) {
  if (value === '' || value === null || value === undefined) return fallback
  const num = Number(value)
  return Number.isFinite(num) ? num : fallback
}

function buildCompleteConfig() {
  const idx = selectedStyleIndex.value
  const variant = draft.cover_style_variant === 'static' ? 'static' : 'animated'
  const normalized = {
    ...(meta.value.default_model || {}),
    ...(persistedConfig.value || props.initialConfig || {}),
    ...draft,
    cron: String(draft.cron || '').trim(),
    rotate_cron: String(draft.rotate_cron || '').trim(),
    delay: Math.max(5, Math.min(3600, Math.trunc(toNumberWithDefault(draft.delay, 60)))),
    blur_size: Math.max(0, Math.trunc(toNumberWithDefault(draft.blur_size, 50))),
    color_ratio: Math.min(1, Math.max(0, toNumberWithDefault(draft.color_ratio, 0.8))),
    title_scale: Math.max(0.1, toNumberWithDefault(draft.title_scale, 1.0)),
    animation_duration: Math.min(60, Math.max(1, Math.trunc(toNumberWithDefault(draft.animation_duration, 12)))),
    animation_fps: Math.min(30, Math.max(1, Math.trunc(toNumberWithDefault(draft.animation_fps, 15)))),
    animation_image_count: Math.min(12, Math.max(3, Math.trunc(toNumberWithDefault(draft.animation_image_count, 6)))),
    covers_history_limit_per_library: Math.min(100, Math.max(1, Math.trunc(toNumberWithDefault(draft.covers_history_limit_per_library, 10)))),
    covers_page_history_limit: Math.min(500, Math.max(1, Math.trunc(toNumberWithDefault(draft.covers_page_history_limit, 50)))),
    max_cache_mb: Math.min(4096, Math.max(0, Math.trunc(toNumberWithDefault(draft.max_cache_mb, 256)))),
    animation_format: draft.animation_format === 'webp' ? 'webp' : 'gif',
    cover_style_base: `static_${idx}`,
    cover_style_variant: variant,
    cover_style: `${variant}_${idx}`,
    selected_servers: Array.isArray(draft.selected_servers) ? [...draft.selected_servers] : [],
    title_config: String(draft.title_config ?? ''),
    include_libraries: Array.isArray(draft.include_libraries) ? [...draft.include_libraries] : [],
    rotate_styles: normalizeRotateStyles(draft.rotate_styles),
    ai_aesthetic: Boolean(draft.ai_aesthetic),
  }
  for (const key of NULLABLE_NUMERIC_KEYS) {
    normalized[key] = toOptionalNumber(draft[key])
  }
  for (const legacyKey of [
    'update_now',
    'pet_enabled',
    'zh_font_url',
    'en_font_url',
    'zh_font_path',
    'en_font_path',
    'custom_width',
    'custom_height',
    'clean_images',
    'clean_fonts',
    'style_naming_v2',
    'covers_v3',
  ]) {
    delete normalized[legacyKey]
  }
  return normalized
}

function markSaved(savedCfg, noticeText = '已保存设置') {
  if (savedCfg && typeof savedCfg === 'object') {
    persistedConfig.value = { ...savedCfg }
  }
  localSaveError.value = ''
  savedNotice.value = noticeText
  clearTimeout(savedNoticeTimer)
  savedNoticeTimer = setTimeout(() => {
    if (!disposed) savedNotice.value = ''
  }, 3500)
}

async function handleSave() {
  if (effectiveSaving.value || !persistedConfig.value) return
  const firstBasicError = delayError.value || cronError.value || rotateCronError.value
  if (firstBasicError) {
    activeTab.value = 'basic'
    host.haptic('error')
    host.notify('warning', firstBasicError)
    return
  }
  const complete = buildCompleteConfig()
  host.emitAgent('mcg.config.saved', { enabled: complete.enabled, cover_style: complete.cover_style })
  // 内联模式交由 WorkshopPage.saveSettings 直接保存并停留在设置页；
  // 独立弹窗模式（Config.vue）在宿主支持 api.put 时直接通过 host.saveConfig 保存，避免触发宿主 emit('save') 自动关闭插件页面
  if (!props.inline && host.canSaveConfig.value) {
    localSaving.value = true
    localSaveError.value = ''
    savedNotice.value = ''
    try {
      unwrapEnvelope(await host.saveConfig(complete))
      if (disposed) return
      const msg = '已保存设置'
      host.notify('success', msg)
      markSaved(complete, msg)
    } catch (error) {
      if (!disposed) {
        localSaveError.value = error?.message || '保存设置失败，请重试'
        host.notify('error', localSaveError.value)
      }
    } finally {
      localSaving.value = false
    }
    return
  }
  emit('save', complete)
}

async function loadMeta() {
  if (basicRequest || disposed) return
  loadingMeta.value = true
  metaError.value = ''
  const request = new AbortController()
  basicRequest = request
  try {
    const needsConfig = !persistedConfig.value
    const initial = !usedInitialMeta && props.initialMeta
    usedInitialMeta = true
    const raw = await (initial || host.apiGet('form_meta', {
      params: { view: 'basic', include_config: needsConfig }, signal: request.signal,
    }))
    if (request.signal.aborted) return
    const data = unwrapEnvelope(raw)
    if (!Array.isArray(data?.server_items)) throw new Error('无法加载配置选项')
    const { saved_config: savedConfig, ...metadata } = data
    if (needsConfig && !persistedConfig.value) {
      if (!savedConfig || typeof savedConfig !== 'object' || Array.isArray(savedConfig)) {
        throw new Error('未能确认已保存的插件配置')
      }
      meta.value = { ...meta.value, ...metadata }
      persistedConfig.value = { ...metadata.default_model, ...savedConfig }
      hydrateDraft(persistedConfig.value)
    } else {
      meta.value = { ...meta.value, ...metadata }
    }
    basicReady.value = true
    await nextTick()
    queueBasicWarmup()
  } catch (error) {
    if (request.signal.aborted || error?.name === 'AbortError' || error?.code === 'ABORTED') return
    metaError.value = error?.message || '无法加载配置选项'
  } finally {
    basicRequest = null
    loadingMeta.value = false
  }
}

function loadLibraries() {
  const key = libraryKey.value
  if (!draft.selected_servers.length || key === loadedLibraryKey.value) return Promise.resolve(true)
  if (libraryRequest) return libraryRequest.promise
  const request = { controller: new AbortController() }
  libraryRequest = request
  loadingLibraries.value = true
  librariesError.value = ''
  request.promise = fetchLibraries(key, request)
  return request.promise
}

async function fetchLibraries(key, request) {
  const { signal } = request.controller
  try {
    const data = unwrapEnvelope(await host.apiGet('form_libraries', { params: { servers: key }, signal }))
    if (signal.aborted) return false
    if (!Array.isArray(data?.library_items)) throw new Error('无法加载媒体库')
    meta.value.library_items = data.library_items
    loadedLibraryKey.value = key
    return true
  } catch (error) {
    if (!signal.aborted && error?.name !== 'AbortError' && error?.code !== 'ABORTED') {
      librariesError.value = error?.message || '无法加载媒体库'
    }
    return false
  } finally {
    if (libraryRequest === request) {
      libraryRequest = null
      loadingLibraries.value = false
    }
  }
}

function loadAdvancedMetadata() {
  if (advancedReady.value) return Promise.resolve()
  if (advancedRequest) return advancedRequest
  advancedRequest = host.apiGet('form_meta', { params: { view: 'advanced', include_config: false } })
    .then(unwrapEnvelope)
    .then(data => {
      if (!Array.isArray(data?.styles)) throw new Error('无法加载高级设置选项')
      if (!disposed) {
        meta.value = { ...meta.value, ...data }
        advancedReady.value = true
      }
    })
    .finally(() => { advancedRequest = null })
  return advancedRequest
}

function loadPanel(tab) {
  if (loadedPanels[tab]) return Promise.resolve()
  if (!panelRequests.has(tab)) {
    const request = PANEL_LOADERS[tab]()
      .then(module => { if (!disposed) loadedPanels[tab] = module.default })
      .finally(() => panelRequests.delete(tab))
    panelRequests.set(tab, request)
  }
  return panelRequests.get(tab)
}

function panelReady(tab) {
  return !METADATA_PANELS.has(tab) || advancedReady.value
}

async function loadActivePanel() {
  const tab = activeTab.value
  panelError.value = false
  if (tab === 'basic' || !persistedConfig.value) return
  if (tab === 'title') {
    void loadLibraries()
  }
  try {
    await Promise.all([loadPanel(tab), METADATA_PANELS.has(tab) && loadAdvancedMetadata()])
  } catch {
    if (!disposed && activeTab.value === tab) panelError.value = true
  }
}

function queueBasicWarmup() {
  if (!basicReady.value || disposed || stopWarmup) return
  stopWarmup = scheduleBackground(() => {
    stopWarmup = null
    void loadLibraries().then(ready => {
      if (ready && !disposed) queueAdvancedWarmup()
    })
  })
}

const attemptedPanels = new Set()
let attemptedAdvanced = false

function queueAdvancedWarmup() {
  if (disposed || stopWarmup || (draft.selected_servers.length && loadedLibraryKey.value !== libraryKey.value)) return
  const needsMetadata = !advancedReady.value && !attemptedAdvanced
  const tab = Object.keys(PANEL_LOADERS).find(key => !loadedPanels[key] && !attemptedPanels.has(key))
  if (!needsMetadata && !tab) return
  stopWarmup = scheduleBackground(() => {
    stopWarmup = null
    if (needsMetadata) attemptedAdvanced = true
    else attemptedPanels.add(tab)
    const request = needsMetadata ? loadAdvancedMetadata() : loadPanel(tab)
    void request.catch(() => {}).finally(queueAdvancedWarmup)
  })
}

async function handleTitleTemplate() {
  const key = libraryKey.value
  if (await loadLibraries() && key === libraryKey.value && !disposed) fillTitleFromLibraries()
}

function handleBackPress() {
  if (host.fileBrowserState.value.open) {
    host.closeFileBrowser()
    return true
  }
  if (activeTab.value !== 'basic') {
    activeTab.value = 'basic'
    return true
  }
  return false
}

function focusHeading() {
  heading.value?.focus()
}

defineExpose({ onBack: handleBackPress, focusHeading, markSaved })

watch(
  () => props.initialConfig,
  next => {
    if (!persistedConfig.value && next && Object.keys(next).length) {
      persistedConfig.value = { ...next }
      hydrateDraft(persistedConfig.value)
      meta.value.server_items = draft.selected_servers.map(name => ({ title: name, value: name }))
    }
  },
  { deep: true, immediate: true },
)

watch(libraryKey, () => {
  stopWarmup?.()
  stopWarmup = null
  libraryRequest?.controller.abort()
  libraryRequest = null
  loadingLibraries.value = false
  librariesError.value = ''
  loadedLibraryKey.value = null
  meta.value.library_items = []
  nextTick(queueBasicWarmup)
}, { flush: 'sync' })

watch(activeTab, () => {
  if (host.isAppRuntime.value) {
    window.scrollTo?.({ top: 0 })
  } else {
    formScrollRef.value?.scrollTo?.({ top: 0 })
  }
})

watch([activeTab, persistedConfig], () => { void loadActivePanel() })

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(savedNoticeTimer)
  stopWarmup?.()
  basicRequest?.abort()
  libraryRequest?.controller.abort()
})

onMounted(() => {
  if (!props.inline) {
    emit('layout', { maxWidth: '78rem' })
    host.registerBack(handleBackPress)
  }
  loadMeta()
})
</script>

<template>
  <div
    id="mcg-form"
    class="mcg-shell mcg-theme-scope mcg-form"
    :class="{
      'mcg-app-runtime': host.isAppRuntime.value,
      'mcg-web-app-page': appFullscreen && !host.isAppRuntime.value,
      'mcg-dark': host.isDark.value,
    }"
  >
    <div ref="formScrollRef" class="mcg-form-scroll">
      <header class="mcg-topbar" data-native-dialog-header>
      <div class="mcg-brand">
        <VIcon icon="mdi-cog-outline" :color="ACCENT" size="22" aria-hidden="true" />
        <div>
          <h1 ref="heading" tabindex="-1" class="mcg-brand-title">动态封面工坊 · 设置</h1>
          <div v-if="meta.plugin_version" class="mcg-brand-sub">v{{ meta.plugin_version }}</div>
        </div>
      </div>

      <div class="mcg-topbar-actions">
        <button
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
          :disabled="effectiveSaving"
          @click="emit('switch')"
        >
          <VIcon icon="mdi-palette-swatch-outline" size="16" aria-hidden="true" />
          <span>详情页</span>
        </button>
        <button
          v-if="!host.isAppRuntime.value"
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--icon"
          aria-label="关闭"
          title="关闭"
          @click="inline ? emit('dismiss') : emit('close')"
        >
          <VIcon icon="mdi-close" size="18" aria-hidden="true" />
        </button>
      </div>
    </header>

    <div v-if="metaError" class="mcg-banner mcg-banner--error">
      <div class="mcg-banner-text">{{ metaError }}</div>
      <div class="mcg-banner-actions">
        <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="loadMeta">重试</button>
      </div>
    </div>
    <div v-if="effectiveSaveError" role="alert" class="mcg-banner mcg-banner--error">
      <div class="mcg-banner-text">{{ effectiveSaveError }}</div>
    </div>
    <div v-else-if="savedNotice" role="status" class="mcg-banner mcg-banner--ok">
      <div class="mcg-banner-text">{{ savedNotice }}</div>
    </div>

    <!-- 5 页签（就绪后展示，加载过渡期仅保留居中墨绿四点动画） -->
    <nav v-if="persistedConfig" class="mcg-nav-tabs" role="tablist" aria-label="设置分类">
      <button
        v-for="tab in CONFIG_TABS"
        :key="tab.key"
        type="button"
        role="tab"
        class="mcg-nav-tab"
        :class="{ 'mcg-nav-tab--active': activeTab === tab.key }"
        :aria-selected="activeTab === tab.key"
        @click="activeTab = tab.key"
      >
        <VIcon :icon="tab.icon" size="16" aria-hidden="true" />
        <span>{{ tab.label }}</span>
      </button>
    </nav>

    <WaveLoader v-if="loadingMeta && !persistedConfig" label="正在读取设置" />

    <template v-else-if="persistedConfig">
      <!-- 1. 基础 -->
      <section v-if="activeTab === 'basic'" role="tabpanel">
        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">运行</div>
            <div class="mcg-section-note">启用插件并决定什么时候更新封面</div>
          </div>
          <VRow>
            <VCol cols="12" sm="6" md="4">
              <VSwitch v-model="draft.enabled" label="启用插件" :color="SWITCH_COLOR" hide-details />
            </VCol>
            <VCol cols="12" sm="6" md="4">
              <VSwitch
                v-model="draft.ai_aesthetic"
                label="AI 视觉审美选图"
                :hint="aiAestheticHint"
                persistent-hint
                :color="SWITCH_COLOR"
              />
            </VCol>
            <VCol cols="12" sm="6" md="4">
              <VSwitch
                v-model="draft.notify"
                label="任务完成时通知"
                hint="手动或定时任务结束后发送消息"
                persistent-hint
                :color="SWITCH_COLOR"
              />
            </VCol>
            <VCol cols="12" md="6">
              <VSwitch
                v-model="draft.transfer_monitor"
                label="入库后自动更新"
                hint="媒体入库后延迟刷新所在媒体库封面，批量入库会自动合并防抖"
                persistent-hint
                :color="SWITCH_COLOR"
              />
            </VCol>
            <VCol v-if="draft.transfer_monitor" cols="12" md="6">
              <VTextField
                v-model="draft.delay"
                label="入库更新延迟（默认 60 秒）"
                placeholder="60"
                type="number"
                min="5"
                max="3600"
                :error-messages="delayError"
                prepend-inner-icon="mdi-timer-sand"
                density="comfortable"
                variant="outlined"
                clearable
                hide-details="auto"
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" md="6">
              <VTextField
                v-model="draft.cron"
                label="定时更新现有封面（5 位 Cron）"
                placeholder="例如 0 3 * * *，留空不启用"
                hint="仅按当前风格重新选图更新封面，不会切换风格"
                persistent-hint
                :error-messages="cronError"
                prepend-inner-icon="mdi-clock-outline"
                density="comfortable"
                variant="outlined"
                clearable
                :color="ACCENT"
              />
              <div class="mcg-cron-presets">
                <button
                  v-for="preset in CRON_PRESETS"
                  :key="`cover-${preset.label}`"
                  type="button"
                  class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                  @click="draft.cron = preset.value"
                >
                  {{ preset.label }}
                </button>
              </div>
            </VCol>
            <VCol cols="12" md="6">
              <VSwitch
                v-model="draft.rotate_style"
                label="定时轮换风格"
                :hint="draft.rotate_style
                  ? (draft.rotate_styles.length
                    ? `按自定义顺序（${draft.rotate_styles.length} 款）定时轮换风格并生成封面`
                    : `未指定顺序时，默认风格与各独享库按 01–${meta.style_count || 16} 依次循环轮换`)
                  : '开启后可配置定时轮换计划、全库统一轮换顺序及各媒体库独立轮换顺序'"
                persistent-hint
                :color="SWITCH_COLOR"
              />
            </VCol>
            <VCol v-if="draft.rotate_style" cols="12" md="6">
              <VTextField
                v-model="draft.rotate_cron"
                label="定时轮换风格（5 位 Cron）"
                placeholder="例如 0 3 * * *，留空不启用"
                hint="到期自动按顺序切换至下一风格并重新生成封面"
                persistent-hint
                :error-messages="rotateCronError"
                prepend-inner-icon="mdi-autorenew"
                density="comfortable"
                variant="outlined"
                clearable
                :color="ACCENT"
              />
              <div class="mcg-cron-presets">
                <button
                  v-for="preset in CRON_PRESETS"
                  :key="`rotate-${preset.label}`"
                  type="button"
                  class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                  @click="draft.rotate_cron = preset.value"
                >
                  {{ preset.label }}
                </button>
              </div>
            </VCol>
            <VCol v-if="draft.rotate_style" cols="12">
              <RotateStyleEditor
                v-model="draft.rotate_styles"
                :styles="rotateStyleCatalog"
                :current-style-index="selectedStyleIndex"
                :host="host"
                title="全库统一轮换风格"
                :empty-note="`未添加时默认按 01–${meta.style_count || 16} 依次循环（各媒体库按各自当前风格顺次轮换）；点「添加风格」可从当前风格起按任意顺序循环轮换`"
              />
            </VCol>
          </VRow>
        </div>

        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">媒体服务器</div>
            <div class="mcg-section-note">选择要更新封面的服务器和媒体库</div>
          </div>
          <VRow>
            <VCol cols="12" md="6">
              <VSelect
                v-model="draft.selected_servers"
                label="媒体服务器"
                :items="meta.server_items"
                :loading="loadingMeta"
                :hint="meta.server_hint"
                persistent-hint
                multiple
                clearable
                prepend-inner-icon="mdi-server"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
                :menu-props="host.selectMenuProps.value"
                :list-props="host.selectListProps.value"
              >
                <template #selection="{ index }">
                  <span
                    v-if="index === 0"
                    class="mcg-select-count"
                    :title="formatSelectedSummary(draft.selected_servers, meta.server_items)"
                  >已选 {{ draft.selected_servers.length }} 项</span>
                </template>
              </VSelect>
            </VCol>
            <VCol cols="12" md="6">
              <VSelect
                v-model="draft.sort_by"
                label="选图顺序"
                :items="SORT_ITEMS"
                hint="决定从媒体库里挑选哪些条目的图片"
                persistent-hint
                prepend-inner-icon="mdi-sort"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
                :menu-props="host.selectMenuProps.value"
                :list-props="host.selectListProps.value"
              />
            </VCol>
            <VCol cols="12">
              <VSelect
                v-model="draft.include_libraries"
                label="批量更新的媒体库"
                :items="librarySelectItems"
                :loading="loadingLibraries"
                hint="留空表示全部媒体库；电视直播不包含在内，需要时单独勾选"
                persistent-hint
                multiple
                clearable
                prepend-inner-icon="mdi-folder-multiple-image"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
                :menu-props="host.selectMenuProps.value"
                :list-props="host.selectListProps.value"
                @update:menu="open => { if (open) loadLibraries() }"
              >
                <template #selection="{ index }">
                  <span
                    v-if="index === 0"
                    class="mcg-select-count"
                    :title="formatSelectedSummary(draft.include_libraries, librarySelectItems)"
                  >已选 {{ draft.include_libraries.length }} 项</span>
                </template>
                <template #no-data>
                  <div class="mcg-section-note px-4 py-2" role="status">
                    {{ loadingLibraries ? '正在读取媒体库…' : librariesError ? '读取失败，重新打开列表可重试' : draft.selected_servers.length ? '没有可选的媒体库' : '请先选择媒体服务器' }}
                  </div>
                </template>
              </VSelect>
              <div v-if="librariesError" class="mcg-section-note" role="alert">{{ librariesError }}，重新打开列表可重试。</div>
            </VCol>
          </VRow>
        </div>
      </section>

      <component
        :is="loadedPanels[activeTab]"
        v-else-if="loadedPanels[activeTab] && panelReady(activeTab)"
        :key="activeTab"
        v-bind="panelProps[activeTab]"
      />
      <div v-else-if="panelError" class="mcg-banner mcg-banner--error" role="alert">
        <span>无法加载当前设置页签。</span>
        <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="loadActivePanel">重试</button>
      </div>
      <WaveLoader v-else label="正在打开设置页签" />
    </template>
    </div>

    <!-- 多端底部固定操作栏（Web 端锁定在弹窗底边外层不随内容滚动，App 端固定在屏幕底部安全区） -->
    <footer v-if="persistedConfig" class="mcg-fixed-footer">
      <button type="button" class="mcg-action-btn mcg-action-btn--line" :disabled="effectiveSaving" @click="emit('switch')">
        <VIcon icon="mdi-home-outline" size="15" aria-hidden="true" />
        <span>返回主页</span>
      </button>

      <!-- 保存按钮使用黛青墨黑底配素宣白字；颜色权重由 workshop.css 复合选择器 + vite.config.js 宿主样式护盾双重保障，防止被 MP Web 宿主 [type=button]{color:inherit} 覆盖 -->
      <button type="button" class="mcg-action-btn mcg-action-btn--ink" :disabled="effectiveSaving || !persistedConfig" @click="handleSave">
        <VIcon icon="mdi-content-save-outline" size="15" aria-hidden="true" />
        <span>{{ effectiveSaving ? '正在保存…' : '保存设置' }}</span>
      </button>
    </footer>

    <ServerFileBrowserModal :host="host" />
  </div>
</template>
