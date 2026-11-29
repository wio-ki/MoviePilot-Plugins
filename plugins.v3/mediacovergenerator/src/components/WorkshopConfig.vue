<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import '../styles/workshop.css'
import { unwrapEnvelope, usePluginHost } from '../utils/host'
import StyleGallery from './StyleGallery.vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: null },
  hostSdk: { type: Object, default: null },
  nativeHost: { type: Object, default: null },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
  inline: { type: Boolean, default: false },
  saving: { type: Boolean, default: false },
  saveError: { type: String, default: '' },
})

const emit = defineEmits(['save', 'close', 'switch', 'layout'])

const host = usePluginHost(props)

const ACCENT = '#2FA97C'

const CONFIG_TABS = [
  { key: 'basic', label: '基础', icon: 'mdi-tune-variant' },
  { key: 'style', label: '风格', icon: 'mdi-palette-swatch-outline' },
  { key: 'title', label: '标题', icon: 'mdi-format-title' },
  { key: 'typography', label: '字体排版', icon: 'mdi-format-font' },
  { key: 'motion', label: 'GIF 动图', icon: 'mdi-play-box-multiple-outline' },
  { key: 'storage', label: '目录与历史', icon: 'mdi-folder-outline' },
]

const CRON_PRESETS = [
  { label: '每天 03:00', value: '0 3 * * *' },
  { label: '每周一 03:00', value: '0 3 * * 1' },
  { label: '每 6 小时', value: '0 */6 * * *' },
  { label: '清空', value: '' },
]

const COLOR_SWATCHES = ['#58DDA3', '#2FA97C', '#3B82F6', '#8B5CF6', '#EC4899', '#F59E0B', '#EF4444', '#B5845C']

const SORT_ITEMS = [
  { title: '随机', value: 'Random' },
  { title: '最新入库', value: 'DateCreated' },
  { title: '最新发行', value: 'PremiereDate' },
]

const RESOLUTION_ITEMS = [
  { title: '1080p（1920×1080）', value: '1080p' },
  { title: '720p（1280×720，推荐）', value: '720p' },
  { title: '480p（854×480）', value: '480p' },
]

const PRIMARY_ITEMS = [
  { title: '自动匹配（推荐）', value: 'auto' },
  { title: '强制横版背景图', value: false },
  { title: '强制竖版海报', value: true },
]

const BG_COLOR_MODES = [
  { title: '风格默认', value: 'auto' },
  { title: '从图片提取', value: 'image' },
  { title: '统一使用自定义颜色', value: 'custom' },
  { title: '从标题配置读取', value: 'config' },
]

const ANIM_RES_ITEMS = [
  { title: '480×270（最清晰，部分客户端会变静态）', value: '480x270' },
  { title: '400×225（推荐）', value: '400x225' },
  { title: '320×180（体积最小，兼容最好）', value: '320x180' },
]

const ANIM_COLOR_ITEMS = [
  { title: '256 色（画质最好）', value: 'off' },
  { title: '192 色（推荐）', value: 'medium' },
  { title: '96 色（体积最小）', value: 'strong' },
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
const loadingMeta = ref(true)
const metaError = ref('')
const loadingLibraries = ref(false)
const librariesError = ref('')
const showTitleRequirements = ref(false)
const persistedConfig = ref(null)
const meta = ref({
  plugin_version: '',
  asset_base: '',
  static_asset_base: '',
  server_items: [],
  server_hint: '支持 Emby、Jellyfin 和极影视',
  library_items: [],
  title_example: '',
  zh_font_items: [],
  en_font_items: [],
  styles: [],
  typography_presets: [],
  default_model: {},
})
const typeImgFallback = reactive({})

const draft = reactive({
  enabled: true,
  update_now: false,
  transfer_monitor: true,
  notify: false,
  cron: '',
  rotate_style: false,
  show_sidebar_nav: false,
  delay: 60,
  selected_servers: [],
  include_libraries: [],
  sort_by: 'Random',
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
  animation_reduce_colors: 'medium',
  animation_image_count: 6,
  save_recent_covers: true,
  zspace_scheduled_local: false,
  covers_history_limit_per_library: 10,
  covers_page_history_limit: 50,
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
  draft.include_libraries = Array.isArray(draft.include_libraries) ? [...draft.include_libraries] : []
  if (!draft.cover_style_variant || !['animated', 'static'].includes(draft.cover_style_variant)) {
    draft.cover_style_variant = String(draft.cover_style || '').startsWith('static_') ? 'static' : 'animated'
  }
  const idx = parseStyleIndex(draft.cover_style_base, draft.cover_style)
  draft.cover_style_base = `static_${idx}`
  draft.cover_style = `${draft.cover_style_variant}_${idx}`
}

const selectedStyleIndex = computed(() => parseStyleIndex(draft.cover_style_base, draft.cover_style))

const filteredLibraryItems = computed(() => {
  const servers = Array.isArray(draft.selected_servers) ? draft.selected_servers : []
  return (meta.value.library_items || []).filter(item => !item.server || servers.includes(item.server))
})

const cronError = computed(() => {
  const value = String(draft.cron || '').trim()
  if (!value) return ''
  const parts = value.split(/\s+/)
  if (parts.length !== 5) return 'Cron 表达式需为 5 段（分 时 日 月 周），例如 0 3 * * *'
  return ''
})

function selectStyleIndex(index) {
  draft.cover_style_base = `static_${index}`
  draft.cover_style = `${draft.cover_style_variant}_${index}`
  host.haptic('light')
}

function setStyleVariant(variant) {
  draft.cover_style_variant = variant === 'static' ? 'static' : 'animated'
  draft.cover_style = `${draft.cover_style_variant}_${selectedStyleIndex.value}`
  host.haptic('light')
}

function isPresetActive(preset) {
  if (draft.zh_font_custom || draft.en_font_custom) return false
  return Object.entries(preset.values || {}).every(([k, v]) => draft[k] === v)
}

function applyTypographyPreset(preset) {
  Object.entries(preset.values || {}).forEach(([k, v]) => {
    draft[k] = v
  })
  draft.zh_font_custom = ''
  draft.en_font_custom = ''
  if (preset.key === 'auto') {
    NULLABLE_NUMERIC_KEYS.forEach(k => {
      draft[k] = null
    })
    draft.title_scale = 1.0
  }
  host.haptic('light')
}

function typePreviewUrl(key) {
  if (typeImgFallback[key] && meta.value.static_asset_base) {
    return `${meta.value.static_asset_base}type_${key}.webp`
  }
  if (meta.value.asset_base) {
    return host.normalizePluginUrl(`${meta.value.asset_base}type_${key}.webp`)
  }
  return meta.value.static_asset_base ? `${meta.value.static_asset_base}type_${key}.webp` : ''
}

function onTypeImgError(key) {
  if (!typeImgFallback[key] && meta.value.static_asset_base) {
    typeImgFallback[key] = true
  }
}

function fillTitleFromLibraries() {
  const lines = draft.title_config.trimEnd().split(/\r?\n/)
  const known = new Set()
  const byName = new Map(filteredLibraryItems.value.map(library => [library.name, library]))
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
  for (const library of filteredLibraryItems.value) {
    if (!library.template || known.has(library.name)) continue
    blocks.push(library.template.trimEnd())
    known.add(library.name)
  }
  if (!blocks.length && !filled) {
    host.notify('info', '没有需要补充的媒体库；请先选择服务器')
    return
  }
  draft.title_config = [lines.join('\n'), ...blocks].filter(Boolean).join('\n\n') + '\n'
  host.haptic('light')
}

function fillTitleExample() {
  showTitleRequirements.value = !showTitleRequirements.value
  host.haptic('light')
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
    delay: Math.max(0, Math.trunc(toNumberWithDefault(draft.delay, 60))),
    blur_size: Math.max(0, Math.trunc(toNumberWithDefault(draft.blur_size, 50))),
    color_ratio: Math.min(1, Math.max(0, toNumberWithDefault(draft.color_ratio, 0.8))),
    title_scale: Math.max(0.1, toNumberWithDefault(draft.title_scale, 1.0)),
    animation_duration: Math.min(60, Math.max(1, Math.trunc(toNumberWithDefault(draft.animation_duration, 12)))),
    animation_fps: Math.min(30, Math.max(1, Math.trunc(toNumberWithDefault(draft.animation_fps, 15)))),
    animation_image_count: Math.min(12, Math.max(3, Math.trunc(toNumberWithDefault(draft.animation_image_count, 6)))),
    covers_history_limit_per_library: Math.min(100, Math.max(1, Math.trunc(toNumberWithDefault(draft.covers_history_limit_per_library, 10)))),
    covers_page_history_limit: Math.min(500, Math.max(1, Math.trunc(toNumberWithDefault(draft.covers_page_history_limit, 50)))),
    cover_style_base: `static_${idx}`,
    cover_style_variant: variant,
    cover_style: `${variant}_${idx}`,
    selected_servers: Array.isArray(draft.selected_servers) ? [...draft.selected_servers] : [],
    title_config: String(draft.title_config ?? ''),
    include_libraries: Array.isArray(draft.include_libraries) ? [...draft.include_libraries] : [],
    covers_v3: true,
    covers_v5: true,
    covers_v6: true,
    style_naming_v2: true,
  }
  for (const key of NULLABLE_NUMERIC_KEYS) {
    normalized[key] = toOptionalNumber(draft[key])
  }
  delete normalized.pet_enabled
  return normalized
}

function handleSave() {
  if (props.saving || loadingMeta.value || metaError.value || !persistedConfig.value) return
  if (cronError.value) {
    activeTab.value = 'basic'
    host.haptic('error')
    host.notify('warning', cronError.value)
    return
  }
  const complete = buildCompleteConfig()
  emit('save', complete)
}

async function loadMeta() {
  loadingMeta.value = true
  metaError.value = ''
  try {
    const raw = await host.apiGet('form_meta')
    const data = unwrapEnvelope(raw)
    if (!data?.saved_config || typeof data.saved_config !== 'object') throw new Error('未能确认已保存的插件配置')
    const { saved_config: savedConfig, ...metadata } = data
    meta.value = { ...meta.value, ...metadata }
    persistedConfig.value = { ...props.initialConfig, ...savedConfig }
    hydrateDraft(persistedConfig.value)
    void loadLibraries()
  } catch (error) {
    if (error?.name === 'AbortError' || error?.code === 'ABORTED') return
    metaError.value = error?.message || '无法加载配置选项'
  } finally {
    loadingMeta.value = false
  }
}

async function loadLibraries() {
  if (loadingLibraries.value) return
  loadingLibraries.value = true
  librariesError.value = ''
  try {
    const data = unwrapEnvelope(await host.apiGet('form_libraries'))
    if (!Array.isArray(data?.library_items)) throw new Error('无法加载媒体库')
    meta.value.library_items = data.library_items
  } catch (error) {
    if (error?.name !== 'AbortError' && error?.code !== 'ABORTED') {
      librariesError.value = error?.message || '无法加载媒体库'
    }
  } finally {
    loadingLibraries.value = false
  }
}

function handleBackPress() {
  if (activeTab.value !== 'basic') {
    activeTab.value = 'basic'
    return true
  }
  return false
}

function focusHeading() {
  heading.value?.focus()
}

defineExpose({ onBack: handleBackPress, focusHeading })

watch(
  () => props.initialConfig,
  next => {
    if (!persistedConfig.value) hydrateDraft(next)
  },
  { deep: true, immediate: true },
)

onMounted(() => {
  if (!props.inline) {
    emit('layout', { maxWidth: '72rem' })
    host.registerBack(handleBackPress)
  }
  loadMeta()
})
</script>

<template>
  <div id="mcg-form" class="mcg-shell mcg-form" :class="{ 'mcg-app-runtime': host.isAppRuntime.value }">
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
          :disabled="saving"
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
          @click="emit('close')"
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
    <div v-if="saveError" role="alert" class="mcg-banner mcg-banner--error">
      <div class="mcg-banner-text">{{ saveError }}</div>
    </div>

    <!-- 6 页签 -->
    <nav class="mcg-nav-tabs" role="tablist" aria-label="设置分类">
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

    <div v-if="loadingMeta && !persistedConfig" class="py-4" role="status">
      <div class="mcg-section-note">正在读取已保存的设置…</div>
      <VSkeletonLoader aria-hidden="true" type="list-item-two-line, list-item-two-line, article" />
    </div>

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
              <VSwitch v-model="draft.enabled" label="启用插件" :color="ACCENT" hide-details />
            </VCol>
            <VCol cols="12" sm="6" md="4">
              <VSwitch
                v-model="draft.transfer_monitor"
                label="入库后自动更新"
                hint="媒体入库后刷新其所在媒体库的封面"
                persistent-hint
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" sm="6" md="4">
              <VSwitch
                v-model="draft.notify"
                label="任务完成时通知"
                hint="手动或定时任务结束后发送消息"
                persistent-hint
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" sm="6" md="4">
              <VSwitch v-model="draft.update_now" label="保存后立即更新一次" :color="ACCENT" hide-details />
            </VCol>
            <VCol cols="12" sm="6" md="4">
              <VTextField
                v-model="draft.delay"
                label="入库后等待（秒）"
                hint="等待媒体服务器扫描完成，多次入库会合并处理"
                persistent-hint
                type="number"
                min="0"
                prepend-inner-icon="mdi-timer-sand"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" md="4">
              <VTextField
                v-model="draft.cron"
                label="定时更新（5 位 Cron）"
                placeholder="例如 0 3 * * *，留空不启用"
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
                  :key="preset.label"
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
                :hint="`每次定时更新，默认风格与单独设置的媒体库各换下一款，${meta.styles.length || 16} 款循环`"
                persistent-hint
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" sm="6" md="3">
              <VSwitch
                v-model="draft.show_sidebar_nav"
                label="侧栏快捷入口"
                hint="在侧栏/导航中直接显示封面工坊"
                persistent-hint
                :color="ACCENT"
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
                :hint="meta.server_hint"
                persistent-hint
                multiple
                chips
                clearable
                prepend-inner-icon="mdi-server"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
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
              />
            </VCol>
            <VCol cols="12">
              <VSelect
                v-model="draft.include_libraries"
                label="批量更新的媒体库"
                :items="filteredLibraryItems"
                hint="留空表示全部媒体库；电视直播不包含在内，需要时单独勾选"
                persistent-hint
                multiple
                chips
                clearable
                prepend-inner-icon="mdi-folder-multiple-image"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
          </VRow>
        </div>
      </section>

      <!-- 2. 风格 -->
      <section v-if="activeTab === 'style'" role="tabpanel">
        <div class="mcg-section">
          <div class="mcg-bar">
            <div class="mcg-section-head mb-0">
              <div class="mcg-section-title">封面风格</div>
              <div class="mcg-section-note">这里是所有媒体库的默认风格；保存后也可以在详情页给某个媒体库单独换风格</div>
            </div>
            <div class="mcg-seg" role="group" aria-label="默认封面形态">
              <button
                type="button"
                class="mcg-seg-item"
                :class="{ 'mcg-seg-item--on': draft.cover_style_variant === 'animated' }"
                @click="setStyleVariant('animated')"
              >
                <span>动态</span>
                <span class="mcg-rec">推荐</span>
              </button>
              <button
                type="button"
                class="mcg-seg-item"
                :class="{ 'mcg-seg-item--on': draft.cover_style_variant === 'static' }"
                @click="setStyleVariant('static')"
              >
                <span>静态</span>
              </button>
            </div>
          </div>

          <StyleGallery
            :styles="meta.styles"
            :selected-index="selectedStyleIndex"
            :variant="draft.cover_style_variant"
            :asset-base="meta.asset_base"
            :static-asset-base="meta.static_asset_base"
            :normalize-url="host.normalizePluginUrl"
          :viewport-only="host.isAppRuntime.value"
            @select="selectStyleIndex"
          />
        </div>

        <div v-if="draft.cover_style_variant === 'static'" class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">静态图输出</div>
            <div class="mcg-section-note">动态封面尺寸请在「GIF 动图」页调整</div>
          </div>
          <VRow>
            <VCol cols="12" md="6">
              <VSelect
                v-model="draft.resolution"
                label="分辨率"
                :items="RESOLUTION_ITEMS"
                prepend-inner-icon="mdi-aspect-ratio"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" md="6">
              <VSelect
                v-model="draft.use_primary"
                label="素材图片偏好"
                :items="PRIMARY_ITEMS"
                hint="默认按风格自动匹配海报或横版背景图"
                persistent-hint
                prepend-inner-icon="mdi-image-filter-frames"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
          </VRow>
        </div>

        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">点缀色</div>
            <div class="mcg-section-note">标题线条、胶囊标签等处使用的颜色；海报系列默认跟随每张海报主色</div>
          </div>
          <VRow>
            <VCol cols="12" md="6">
              <VSelect
                v-model="draft.bg_color_mode"
                label="颜色来源"
                :items="BG_COLOR_MODES"
                prepend-inner-icon="mdi-eyedropper-variant"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" md="6">
              <VTextField
                v-model="draft.color_ratio"
                label="底色和压暗强度"
                hint="0 到 1，默认 0.8。越大底色越贴近图片色调，图上压暗越重"
                persistent-hint
                type="number"
                min="0"
                max="1"
                step="0.05"
                prepend-inner-icon="mdi-format-color-fill"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
            <VCol v-if="draft.bg_color_mode === 'custom'" cols="12">
              <VTextField
                v-model="draft.custom_bg_color"
                label="自定义颜色"
                placeholder="#58DDA3"
                hint="支持 #十六进制、rgb(...)、颜色英文名"
                persistent-hint
                prepend-inner-icon="mdi-eyedropper"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
              <div class="mcg-swatch-row">
                <button
                  v-for="hex in COLOR_SWATCHES"
                  :key="hex"
                  type="button"
                  class="mcg-swatch"
                  :class="{ 'mcg-swatch--on': String(draft.custom_bg_color || '').toUpperCase() === hex }"
                  :style="{ backgroundColor: hex }"
                  :aria-label="`选择颜色 ${hex}`"
                  @click="draft.custom_bg_color = hex"
                />
              </div>
              <VColorPicker
                v-model="draft.custom_bg_color"
                mode="hexa"
                show-swatches
                hide-inputs
                elevation="0"
                class="mt-3"
                style="background: transparent;"
              />
            </VCol>
          </VRow>
        </div>
      </section>

      <!-- 3. 标题 -->
      <section v-if="activeTab === 'title'" role="tabpanel">
        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">封面标题（YAML）</div>
            <div class="mcg-section-note">未配置的媒体库直接使用媒体库名称，副标题留空；第三项可选点缀色</div>
          </div>
          <div class="mcg-banner-actions mb-3">
            <button type="button" class="mcg-action-btn mcg-action-btn--sm" :disabled="loadingLibraries" @click="librariesError ? loadLibraries() : fillTitleFromLibraries()">
              <VIcon icon="mdi-auto-fix" size="15" aria-hidden="true" />
              <span>{{ loadingLibraries ? '加载媒体库…' : librariesError ? '重试加载媒体库' : '标题模板' }}</span>
            </button>
            <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="fillTitleExample">
              <VIcon icon="mdi-text-box-outline" size="15" aria-hidden="true" />
              <span>填写要求</span>
            </button>
          </div>
          <pre v-if="showTitleRequirements" class="mb-3" style="white-space: pre-wrap">{{ meta.title_example }}</pre>
          <VTextarea
            v-model="draft.title_config"
            class="mcg-yaml-field"
            label="媒体库标题配置"
            rows="12"
            auto-grow
            variant="outlined"
            :color="ACCENT"
            spellcheck="false"
          />
        </div>
      </section>

      <!-- 4. 字体排版 -->
      <section v-if="activeTab === 'typography'" role="tabpanel">
        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">字体搭配</div>
            <div class="mcg-section-note">每款风格都有设计好的字体和字号；选「跟随风格」会恢复原始排版参数</div>
          </div>
          <div class="mcg-gallery">
            <button
              v-for="preset in meta.typography_presets"
              :key="preset.key"
              type="button"
              class="mcg-style-card"
              :class="{ 'mcg-style-card--on': isPresetActive(preset) }"
              :aria-pressed="isPresetActive(preset)"
              @click="applyTypographyPreset(preset)"
            >
              <div class="mcg-style-media">
                <img
                  :src="typePreviewUrl(preset.key)"
                  :alt="preset.name"
                  loading="lazy"
                  decoding="async"
                  @error="onTypeImgError(preset.key)"
                >
                <span v-if="isPresetActive(preset)" class="mcg-flag">使用中</span>
              </div>
              <div class="mcg-style-meta">
                <div class="mcg-style-name">
                  <span>{{ preset.name }}</span>
                  <span v-if="preset.recommended" class="mcg-rec">推荐</span>
                </div>
                <div class="mcg-style-desc">{{ preset.desc }}</div>
              </div>
            </button>
          </div>
        </div>

        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">字体选择</div>
            <div class="mcg-section-note">内置字体会自动下载；也可以填字体链接或容器内的本地路径</div>
          </div>
          <VRow>
            <VCol cols="12" md="6">
              <VSelect
                v-model="draft.zh_font_preset"
                label="主标题字体"
                :items="meta.zh_font_items"
                hint="标题含中文时请选中文字体"
                persistent-hint
                prepend-inner-icon="mdi-ideogram-cjk"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" md="6">
              <VSelect
                v-model="draft.en_font_preset"
                label="副标题字体"
                :items="meta.en_font_items"
                hint="副标题含中文而字体不支持时会自动切换"
                persistent-hint
                prepend-inner-icon="mdi-format-font"
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" md="6">
              <VTextField
                v-model="draft.zh_font_custom"
                label="自定义主标题字体"
                hint="链接或本地路径，留空使用上面选择"
                persistent-hint
                prepend-inner-icon="mdi-link-variant"
                density="comfortable"
                variant="outlined"
                clearable
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12" md="6">
              <VTextField
                v-model="draft.en_font_custom"
                label="自定义副标题字体"
                hint="链接或本地路径，留空使用上面选择"
                persistent-hint
                prepend-inner-icon="mdi-link-variant"
                density="comfortable"
                variant="outlined"
                clearable
                :color="ACCENT"
              />
            </VCol>
          </VRow>
        </div>

        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">精细调整</div>
            <div class="mcg-section-note">以 1080p 为基准等比缩放；全部留空即跟随各风格默认排版</div>
          </div>
          <VRow>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.title_scale" label="整体缩放" hint="默认 1.0" persistent-hint type="number" min="0.1" step="0.05" density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.zh_font_size" label="主标题字号" hint="留空跟随风格" persistent-hint type="number" min="1" clearable density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.en_font_size" label="副标题字号" hint="留空跟随风格" persistent-hint type="number" min="1" clearable density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.zh_letter_spacing" label="主标题字距" hint="字号百分比，可负" persistent-hint type="number" clearable density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.en_letter_spacing" label="副标题字距" hint="字号百分比，可负" persistent-hint type="number" clearable density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.title_spacing" label="主副标题间距" hint="留空跟随风格" persistent-hint type="number" min="0" clearable density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.en_line_spacing" label="副标题行距" hint="折行时使用" persistent-hint type="number" min="0" clearable density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.zh_font_offset" label="标题上下偏移" hint="上移填负值" persistent-hint type="number" clearable density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.blur_size" label="背景虚化强度" hint="默认 50" persistent-hint type="number" min="0" density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
          </VRow>
        </div>
      </section>

      <!-- 5. GIF 动图 -->
      <section v-if="activeTab === 'motion'" role="tabpanel">
        <div class="mcg-banner">
          <div class="mcg-banner-text">
            Hills、yamby、小幻影视都能播放。客户端请求宽度小于动图宽度时，Emby 会压成静态图，因此尺寸越小越容易动起来。首帧即完整封面，容器内无 ffmpeg 时自动退回静态封面。
          </div>
        </div>
        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">GIF 动图参数</div>
            <div class="mcg-section-note">仅在使用动态封面时生效，320×180 一张通常 1.5–3.5 MB</div>
          </div>
          <VRow>
            <VCol cols="12" md="4">
              <VSelect v-model="draft.animation_resolution" label="尺寸" :items="ANIM_RES_ITEMS" prepend-inner-icon="mdi-aspect-ratio" density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="12" md="4">
              <VSelect v-model="draft.animation_reduce_colors" label="颜色数量" :items="ANIM_COLOR_ITEMS" prepend-inner-icon="mdi-palette-outline" density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="12" md="4">
              <VTextField v-model="draft.animation_image_count" label="轮播图片数量" hint="3 到 12 张，默认 6" persistent-hint type="number" min="3" max="12" prepend-inner-icon="mdi-image-multiple" density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6">
              <VTextField v-model="draft.animation_duration" label="循环时长（秒）" hint="默认 12，范围 1–60" persistent-hint type="number" min="1" max="60" prepend-inner-icon="mdi-clock-outline" density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6">
              <VTextField v-model="draft.animation_fps" label="帧率" hint="默认 15，范围 1–30" persistent-hint type="number" min="1" max="30" prepend-inner-icon="mdi-speedometer" density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
          </VRow>
        </div>
      </section>

      <!-- 6. 目录与历史 -->
      <section v-if="activeTab === 'storage'" role="tabpanel">
        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">自定义图片</div>
            <div class="mcg-section-note">不想用媒体库图片时可指定自己的素材目录（与媒体库同名的子目录）</div>
          </div>
          <VRow>
            <VCol cols="12">
              <VTextField
                v-model="draft.covers_input"
                label="自定义图片目录"
                hint="如 /mnt/custom/电影/a.jpg 则填 /mnt/custom，插件不会改动该目录"
                persistent-hint
                prepend-inner-icon="mdi-folder-image"
                clearable
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
          </VRow>
        </div>

        <div class="mcg-section">
          <div class="mcg-section-head">
            <div class="mcg-section-title">历史封面</div>
            <div class="mcg-section-note">生成结果的本地备份，可在详情页查看、下载、保存到相册或删除</div>
          </div>
          <VRow>
            <VCol cols="12" md="4">
              <VSwitch v-model="draft.save_recent_covers" label="保存生成的封面" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.covers_history_limit_per_library" label="每个媒体库保留" hint="1 到 100 张，默认 10" persistent-hint type="number" min="1" max="100" density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="6" md="4">
              <VTextField v-model="draft.covers_page_history_limit" label="详情页最多显示" hint="1 到 500 张，默认 50" persistent-hint type="number" min="1" max="500" density="comfortable" variant="outlined" :color="ACCENT" />
            </VCol>
            <VCol cols="12">
              <VTextField
                v-model="draft.covers_output"
                label="保存目录"
                hint="留空保存到插件数据目录；清理缓存时只删除插件生成的文件"
                persistent-hint
                prepend-inner-icon="mdi-folder-download"
                clearable
                density="comfortable"
                variant="outlined"
                :color="ACCENT"
              />
            </VCol>
            <VCol cols="12">
              <VSwitch
                v-model="draft.zspace_scheduled_local"
                label="极空间暂停上传时，定时生成本地 GIF"
                hint="默认跳过这些库；开启后定时任务会把 GIF 写入保存目录"
                persistent-hint
                :color="ACCENT"
              />
            </VCol>
          </VRow>
        </div>
      </section>
    </template>

    <!-- 底部安全区吸底保存栏 -->
    <footer class="mcg-sticky-footer">
      <button type="button" class="mcg-action-btn mcg-action-btn--line" :disabled="saving" @click="emit('switch')">
        <VIcon icon="mdi-database-eye-outline" size="16" aria-hidden="true" />
        <span>查看数据</span>
      </button>

      <div class="mcg-footer-right">
        <button type="button" class="mcg-action-btn mcg-action-btn--line" :disabled="saving" @click="emit('close')">
          取消
        </button>
        <button type="button" class="mcg-action-btn mcg-action-btn--solid" :disabled="saving || loadingMeta || !!metaError || !persistedConfig" @click="handleSave">
          <VIcon icon="mdi-content-save-outline" size="16" aria-hidden="true" />
          <span>{{ saving ? '正在保存…' : '保存设置' }}</span>
        </button>
      </div>
    </footer>
  </div>
</template>
