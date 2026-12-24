<script setup>
import { computed, reactive, ref } from 'vue'

const props = defineProps({
  libraries: { type: Array, required: true },
  ownStyleCount: { type: Number, required: true },
  state: { type: Object, required: true },
  formatStyleLabel: { type: Function, required: true },
  busyAction: { type: String, required: true },
  running: { type: Boolean, required: true },
  handleResetAllStyles: { type: Function, required: true },
  handleAssignStyles: { type: Function, required: true },
  handleSelectTarget: { type: Function, required: true },
  handleGenerateLibrary: { type: Function, required: true },
  handleSaveLibraryOverride: { type: Function, required: true },
  handleUploadMaterial: { type: Function, required: true },
  openLibraryCover: { type: Function, required: true },
  themePacks: { type: Array, default: () => [] },
  handleApplyThemePack: { type: Function, required: true },
  host: { type: Object, required: true },
})

const SORT_LABELS = {
  Random: '随机',
  DateCreated: '最新入库',
  PremiereDate: '最新发行',
}
const COLLECTION_TYPE_LABELS = {
  homevideos: '家庭视频',
  photos: '照片',
  music: '音乐',
  musicvideos: '音乐视频',
  boxsets: '合集',
  playlists: '播放列表',
  livetv: '电视直播',
  books: '书籍',
  audiobooks: '有声书',
  games: '游戏',
}
const SORT_OPTIONS = [
  { title: '继承全局默认', value: '' },
  { title: '随机', value: 'Random' },
  { title: '最新入库', value: 'DateCreated' },
  { title: '最新发行', value: 'PremiereDate' },
]
const COLOR_SWATCHES = ['', '#2FA97C', '#B5845C', '#B84A3E', '#5B768F', '#7E6E8E', '#A67C37', '#6C8482', '#3A4240']

const editingKey = ref('')
const savingOverride = ref(false)
const uploadingKey = ref('')
const showThemePacks = ref(false)
const copiedTipKey = ref('')
const form = reactive({
  sort_by: '',
  bg_color: '',
  locked: false,
  custom_dir: '',
  pinned_items: [],
  excluded_items: [],
  rotate_styles: [],
})

function hasOverride(lib) {
  const ov = lib?.override || {}
  return Boolean(
    ov.locked
    || ov.sort_by
    || ov.bg_color
    || ov.custom_dir
    || (ov.pinned_items && ov.pinned_items.length)
    || (ov.excluded_items && ov.excluded_items.length)
    || (ov.rotate_styles && ov.rotate_styles.length),
  )
}

function isFailedLibrary(lib) {
  const st = lib?.status
  if (!st) return false
  const outcome = st.outcome || (st.ok ? 'uploaded' : 'failed')
  return outcome === 'failed'
}

function collectionTypeLabel(lib) {
  const raw = String(lib?.type || '').trim().toLowerCase()
  return COLLECTION_TYPE_LABELS[raw] || ''
}

function toggleOverrideEditor(lib) {
  if (editingKey.value === lib.key) {
    editingKey.value = ''
    return
  }
  const ov = lib?.override || {}
  form.sort_by = ov.sort_by || ''
  form.bg_color = ov.bg_color || ''
  form.locked = Boolean(ov.locked)
  form.custom_dir = ov.custom_dir || ''
  form.pinned_items = Array.isArray(ov.pinned_items) ? ov.pinned_items.map(x => ({ ...x })) : []
  form.excluded_items = Array.isArray(ov.excluded_items) ? ov.excluded_items.map(x => ({ ...x })) : []
  form.rotate_styles = Array.isArray(ov.rotate_styles) ? ov.rotate_styles.map(Number).filter(n => Number.isInteger(n) && n >= 1) : []
  editingKey.value = lib.key
  props.host.haptic('light')
}

function styleShortName(index) {
  const num = Number(index)
  const entry = (props.state?.styles || []).find(item => Number(item.index) === num)
  return `${String(num).padStart(2, '0')} ${entry ? entry.name : `风格 ${num}`}`
}

const rotateStyleOptions = computed(() =>
  (props.state?.styles || []).map(entry => ({
    title: `${String(entry.index).padStart(2, '0')} ${entry.name}`,
    value: Number(entry.index),
  })),
)

function addRotateStyle(event) {
  const num = Number(event?.target?.value)
  if (Number.isInteger(num) && num >= 1 && !form.rotate_styles.includes(num)) {
    form.rotate_styles.push(num)
    props.host.haptic('light')
  }
  if (event?.target) event.target.value = ''
}

function removeRotateStyle(index) {
  form.rotate_styles = form.rotate_styles.filter(n => n !== index)
}

function movePinToFront(index) {
  if (index <= 0 || index >= form.pinned_items.length) return
  const [picked] = form.pinned_items.splice(index, 1)
  form.pinned_items.unshift(picked)
  props.host.haptic('light')
}

function removePinned(id) {
  form.pinned_items = form.pinned_items.filter(x => x.id !== id)
}

function removeExcluded(id) {
  form.excluded_items = form.excluded_items.filter(x => x.id !== id)
}

async function copyKadaPinPrompt(lib) {
  const prompt = `把「${lib.name}」封面首位钉选《星际穿越》并重新生成`
  const copied = await props.host.copyText(prompt)
  if (copied) {
    copiedTipKey.value = lib.key
    window.setTimeout(() => {
      if (copiedTipKey.value === lib.key) copiedTipKey.value = ''
    }, 2200)
    props.host.haptic('light')
  }
}

async function pickCustomDir(lib) {
  const initialPath = String(form.custom_dir || '').trim()
    || String(lib?.custom_material_dir || '').trim()
    || undefined
  const picked = await props.host.selectHostDirectory({
    title: `选择「${lib?.name || '媒体库'}」素材目录`,
    scope: 'material',
    libraryName: lib?.name || '',
    initialPath,
  })
  if (picked) form.custom_dir = picked
}

async function submitOverride(lib) {
  if (savingOverride.value) return
  savingOverride.value = true
  try {
    const ok = await props.handleSaveLibraryOverride({
      library: lib.key,
      sort_by: form.sort_by || '',
      bg_color: String(form.bg_color || '').trim(),
      locked: Boolean(form.locked),
      custom_dir: String(form.custom_dir || '').trim(),
      pinned_items: form.pinned_items.map(x => ({ id: x.id, name: x.name, year: x.year || '', type: x.type || '' })),
      excluded_items: form.excluded_items.map(x => ({ id: x.id, name: x.name, year: x.year || '', type: x.type || '' })),
      rotate_styles: form.rotate_styles.map(Number).filter(n => Number.isInteger(n) && n >= 1),
    })
    if (ok) editingKey.value = ''
  } finally {
    savingOverride.value = false
  }
}

async function uploadForLibrary(lib) {
  if (uploadingKey.value) return
  uploadingKey.value = lib.key
  try {
    await props.handleUploadMaterial(lib)
  } finally {
    uploadingKey.value = ''
  }
}
</script>

<template>
  <section role="tabpanel">
    <div v-if="!libraries.length" class="mcg-empty">
      <VIcon icon="mdi-folder-off-outline" size="34" aria-hidden="true" />
      <div>还没有可用的媒体库，请在设置中选择媒体服务器并保存。</div>
    </div>

    <template v-else>
      <div class="mcg-bar">
        <div class="mcg-lead">
          <template v-if="ownStyleCount">
            {{ ownStyleCount }} 个媒体库单独设置了风格，其余跟随默认风格「{{ formatStyleLabel(state.style_index, state.style_variant) }}」。
          </template>
          <template v-else>
            所有媒体库都跟随默认风格「{{ formatStyleLabel(state.style_index, state.style_variant) }}」。
          </template>
          <template v-if="state.rotate_style">
            {{ state.cron ? ' 定时轮换已开启：每次定时更新各换下一款。' : ' 定时轮换已打开，但尚未设置 Cron 表达式。' }}
          </template>
        </div>
        <div class="mcg-banner-actions">
          <button
            v-if="themePacks && themePacks.length"
            type="button"
            class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
            :class="{ 'mcg-action-btn--active': showThemePacks }"
            :disabled="Boolean(busyAction)"
            @click="showThemePacks = !showThemePacks"
          >
            <VIcon icon="mdi-palette-outline" size="15" aria-hidden="true" />
            <span>整库主题套装</span>
          </button>
          <button
            v-if="ownStyleCount"
            type="button"
            class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
            :disabled="Boolean(busyAction)"
            @click="handleResetAllStyles"
          >
            <VIcon icon="mdi-restore" size="15" aria-hidden="true" />
            <span>全部恢复默认</span>
          </button>
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
            :disabled="Boolean(busyAction)"
            @click="handleAssignStyles(false)"
          >
            <VIcon icon="mdi-format-list-numbered" size="15" aria-hidden="true" />
            <span>依次分配 01–{{ String(state.style_count || 16).padStart(2, '0') }}</span>
          </button>
          <button
            v-if="!running"
            type="button"
            class="mcg-action-btn mcg-action-btn--sm"
            :disabled="Boolean(busyAction)"
            @click="handleAssignStyles(true)"
          >
            <VIcon icon="mdi-play" size="15" aria-hidden="true" />
            <span>分配并生成</span>
          </button>
        </div>
      </div>

      <div v-if="showThemePacks && themePacks && themePacks.length" class="mcg-pack-drawer">
        <div class="mcg-pack-head">
          <strong>整库主题套装（一键懒人换装）</strong>
          <span class="mcg-section-note">根据媒体库名称自动配不同动态风格、字体与内置中英标题，16 库以内不重样（已锁定库自动跳过）</span>
        </div>
        <div class="mcg-pack-grid">
          <div v-for="pack in themePacks" :key="pack.id" class="mcg-pack-card">
            <div class="mcg-pack-top">
              <div class="mcg-pack-title">
                <span>{{ pack.name }}</span>
                <span v-if="pack.recommended" class="mcg-chip mcg-chip--accent">推荐</span>
              </div>
              <div class="mcg-pack-swatches" aria-hidden="true">
                <span v-for="(hex, si) in pack.swatches" :key="si" class="mcg-color-dot" :style="{ backgroundColor: hex }" />
              </div>
            </div>
            <div class="mcg-pack-tagline">{{ pack.tagline }}</div>
            <div class="mcg-pack-desc">{{ pack.desc }}</div>
            <div class="mcg-pack-actions">
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="Boolean(busyAction) || !host.isAdmin.value"
                @click="handleApplyThemePack(pack, false)"
              >
                仅套用方案
              </button>
              <button
                v-if="!running"
                type="button"
                class="mcg-action-btn mcg-action-btn--sm"
                :disabled="Boolean(busyAction) || !host.isAdmin.value"
                @click="handleApplyThemePack(pack, true)"
              >
                <VIcon icon="mdi-play" size="14" aria-hidden="true" />
                <span>套用并生成</span>
              </button>
            </div>
          </div>
        </div>
      </div>

      <div class="mcg-libs">
        <div v-for="lib in libraries" :key="lib.key" class="mcg-lib-group">
          <div class="mcg-lib" :class="{ 'mcg-lib--error': isFailedLibrary(lib) }">
            <button
              v-if="lib.thumb"
              type="button"
              class="mcg-lib-art mcg-lib-art--clickable"
              :title="`预览 ${lib.name} 当前封面`"
              @click="openLibraryCover(lib)"
            >
              <img :src="host.normalizePluginUrl(lib.thumb)" :alt="lib.name" loading="lazy">
            </button>
            <div v-else class="mcg-lib-art" aria-hidden="true">
              <VIcon icon="mdi-image-outline" size="22" />
            </div>

            <div class="mcg-lib-info">
              <div class="mcg-lib-name" :title="lib.name">{{ lib.name }}</div>
              <div
                class="mcg-lib-note"
                :class="{ 'mcg-lib-note--error': isFailedLibrary(lib) && Boolean(lib.status?.message) }"
                :title="lib.status?.message || ''"
              >
                <template v-if="lib.status && !lib.status.ok && lib.status.message">
                  {{ lib.status.message }}
                </template>
                <template v-else-if="lib.status">
                  {{ lib.status.time || '' }} · {{ lib.status.style || '' }}
                </template>
                <template v-else>
                  {{ lib.server || '' }} · 尚未生成
                </template>
              </div>
              <div class="mcg-lib-tags">
                <span v-if="collectionTypeLabel(lib)" class="mcg-chip">{{ collectionTypeLabel(lib) }}</span>
                <span v-if="lib.own_style" class="mcg-chip mcg-chip--accent">
                  {{ formatStyleLabel(lib.own_index, lib.own_variant) }}
                </span>
                <span v-else class="mcg-chip">跟随默认</span>

                <span
                  v-if="lib.status"
                  class="mcg-chip"
                  :class="{
                    'mcg-chip--ok': (lib.status.outcome || (lib.status.ok ? 'uploaded' : 'failed')) === 'uploaded',
                    'mcg-chip--bad': (lib.status.outcome || (lib.status.ok ? 'uploaded' : 'failed')) === 'failed',
                  }"
                >
                  {{
                    ({ uploaded: '已上传', failed: '失败', local: '已保存到本地', skipped: '已跳过' })[
                      lib.status.outcome || (lib.status.ok ? 'uploaded' : 'failed')
                    ] || lib.status.outcome
                  }}
                </span>
                <span v-if="!lib.active" class="mcg-chip">不参与批量更新</span>
                <span v-if="lib.override?.locked" class="mcg-chip mcg-chip--warn">
                  <VIcon icon="mdi-lock-outline" size="12" aria-hidden="true" />
                  <span>已锁定</span>
                </span>
                <span v-if="lib.override?.sort_by" class="mcg-chip">
                  选图：{{ SORT_LABELS[lib.override.sort_by] || lib.override.sort_by }}
                </span>
                <span v-if="lib.override?.bg_color" class="mcg-chip">
                  <span class="mcg-color-dot" :style="{ backgroundColor: lib.override.bg_color }" />
                  <span>{{ lib.override.bg_color }}</span>
                </span>
                <span v-if="lib.override?.custom_dir" class="mcg-chip" :title="lib.override.custom_dir">独立素材</span>
                <span v-if="lib.override?.pinned_items?.length" class="mcg-chip mcg-chip--accent" :title="lib.override.pinned_items.map(x => x.name).join('、')">
                  <VIcon icon="mdi-pin-outline" size="12" aria-hidden="true" />
                  <span>钉选 {{ lib.override.pinned_items.length }}</span>
                </span>
                <span v-if="lib.override?.excluded_items?.length" class="mcg-chip" :title="lib.override.excluded_items.map(x => x.name).join('、')">
                  <VIcon icon="mdi-eye-off-outline" size="12" aria-hidden="true" />
                  <span>排除 {{ lib.override.excluded_items.length }}</span>
                </span>
                <span
                  v-if="lib.override?.rotate_styles?.length"
                  class="mcg-chip mcg-chip--accent"
                  :title="`独立轮换：${lib.override.rotate_styles.map(styleShortName).join(' → ')}`"
                >
                  <VIcon icon="mdi-autorenew" size="12" aria-hidden="true" />
                  <span>轮换 {{ lib.override.rotate_styles.map(n => String(n).padStart(2, '0')).join('/') }}</span>
                </span>
              </div>
            </div>

            <div class="mcg-lib-actions">
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="Boolean(busyAction)"
                @click="handleSelectTarget(lib.encoded_key)"
              >
                换风格
              </button>
              <button
                v-if="host.isAdmin.value"
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :class="{ 'mcg-action-btn--active': editingKey === lib.key || hasOverride(lib) }"
                :disabled="Boolean(busyAction)"
                @click="toggleOverrideEditor(lib)"
              >
                <VIcon icon="mdi-tune-variant" size="14" aria-hidden="true" />
                <span>覆写</span>
              </button>
              <button
                v-if="host.isAdmin.value"
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="Boolean(busyAction) || uploadingKey === lib.key"
                @click="uploadForLibrary(lib)"
              >
                <VIcon icon="mdi-image-plus-outline" size="14" aria-hidden="true" />
                <span>{{ uploadingKey === lib.key ? '上传中…' : '传素材' }}</span>
              </button>
              <button
                v-if="!running"
                type="button"
                class="mcg-action-btn mcg-action-btn--sm"
                :disabled="Boolean(busyAction)"
                @click="handleGenerateLibrary(lib, 'update')"
              >
                生成
              </button>
              <template v-if="!running && lib.zspace">
                <button
                  type="button"
                  class="mcg-action-btn mcg-action-btn--sm"
                  :disabled="Boolean(busyAction)"
                  @click="handleGenerateLibrary(lib, 'local')"
                >
                  仅生成本地
                </button>
                <button
                  type="button"
                  class="mcg-action-btn mcg-action-btn--sm"
                  :disabled="Boolean(busyAction)"
                  @click="handleGenerateLibrary(lib, 'retry')"
                >
                  重试上传
                </button>
              </template>
            </div>
          </div>

          <div
            v-if="editingKey === lib.key"
            class="mcg-override-panel"
            :class="{ 'mcg-override-panel--web': !host.isAppRuntime.value }"
          >
            <div class="mcg-override-head">
              <strong>「{{ lib.name }}」单库独立覆写</strong>
              <span class="mcg-section-note">留空项继续继承全局设置；锁定后定时/入库/批量生成会自动跳过此库</span>
            </div>

            <!-- App 端保留原生 Vuetify 表单交互 -->
            <template v-if="host.isAppRuntime.value">
              <VRow dense class="mcg-override-app-row">
                <VCol cols="12" sm="6" md="4">
                  <VSwitch
                    v-model="form.locked"
                    label="锁定当前封面"
                    hint="定时与入库自动更新将跳过"
                    persistent-hint
                    color="var(--mcg-switch, #5E6D55)"
                    density="compact"
                  />
                </VCol>
                <VCol cols="12" sm="6" md="4">
                  <VSelect
                    v-model="form.sort_by"
                    label="选图顺序覆写"
                    :items="SORT_OPTIONS"
                    density="compact"
                    variant="outlined"
                    :color="host.accentColor"
                    :menu-props="host.selectMenuProps.value"
                    :list-props="host.selectListProps.value"
                    hide-details
                  />
                </VCol>
                <VCol cols="12" sm="12" md="4">
                  <VTextField
                    v-model="form.bg_color"
                    label="独立点缀色"
                    placeholder="如 #58DDA3，留空继承"
                    density="compact"
                    variant="outlined"
                    clearable
                    :color="host.accentColor"
                    hide-details
                  />
                  <div class="mcg-swatch-row">
                    <button
                      v-for="hex in COLOR_SWATCHES"
                      :key="hex || 'inherit'"
                      type="button"
                      class="mcg-swatch mcg-swatch--sm"
                      :class="{ 'mcg-swatch--on': String(form.bg_color || '').toUpperCase() === hex }"
                      :style="hex ? { backgroundColor: hex } : undefined"
                      :title="hex || '继承全局'"
                      :aria-label="hex || '继承全局'"
                      @click="form.bg_color = hex"
                    >
                      <VIcon v-if="!hex" icon="mdi-close" size="13" />
                    </button>
                  </div>
                </VCol>
                <VCol cols="12">
                  <div class="mcg-inline-field mcg-inline-field--compact">
                    <VTextField
                      v-model="form.custom_dir"
                      label="独立自定义素材目录（可选）"
                      placeholder="留空自动使用「传素材」目录或媒体服务器图片，点「浏览」直达本库素材目录"
                      density="compact"
                      variant="outlined"
                      clearable
                      :color="host.accentColor"
                      hide-details
                    />
                    <button
                      v-if="host.canBrowseServer.value"
                      type="button"
                      class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                      @click="pickCustomDir(lib)"
                    >
                      <VIcon icon="mdi-folder-search-outline" size="15" aria-hidden="true" />
                      <span>浏览</span>
                    </button>
                  </div>
                </VCol>
                <VCol cols="12">
                  <VSelect
                    v-model="form.rotate_styles"
                    label="独立轮换风格（留空跟随全局）"
                    :items="rotateStyleOptions"
                    multiple
                    clearable
                    density="compact"
                    variant="outlined"
                    :color="host.accentColor"
                    :menu-props="host.selectMenuProps.value"
                    :list-props="host.selectListProps.value"
                    hide-details
                  >
                    <template #selection="{ index }">
                      <span v-if="index === 0" class="mcg-app-select-count">已选 {{ form.rotate_styles.length }} 款</span>
                    </template>
                  </VSelect>
                </VCol>
              </VRow>
            </template>

            <!-- Web 端：对齐封面标题页的柔和软填充胶囊卡片风格 -->
            <template v-else>
              <div class="mcg-soft-grid mcg-override-grid">
                <div class="mcg-soft-field">
                  <span class="mcg-soft-label">锁定状态</span>
                  <button
                    type="button"
                    class="mcg-soft-toggle"
                    :class="{ 'mcg-soft-toggle--on': form.locked }"
                    @click="form.locked = !form.locked"
                  >
                    <span class="mcg-soft-toggle-track" aria-hidden="true">
                      <span class="mcg-soft-toggle-thumb" />
                    </span>
                    <span class="mcg-soft-toggle-text">{{ form.locked ? '已锁定（跳过自动更新）' : '未锁定（随任务更新）' }}</span>
                  </button>
                </div>

                <label class="mcg-soft-field">
                  <span class="mcg-soft-label">选图顺序覆写</span>
                  <select v-model="form.sort_by" class="mcg-soft-input mcg-soft-select">
                    <option v-for="opt in SORT_OPTIONS" :key="opt.value || 'inherit'" :value="opt.value">
                      {{ opt.title }}
                    </option>
                  </select>
                </label>

                <label class="mcg-soft-field">
                  <span class="mcg-soft-label">独立点缀色（留空继承）</span>
                  <div class="mcg-soft-color-wrap">
                    <span
                      class="mcg-soft-color-chip"
                      :style="form.bg_color ? { backgroundColor: form.bg_color } : undefined"
                    />
                    <input
                      v-model="form.bg_color"
                      type="text"
                      class="mcg-soft-input mcg-soft-input--color"
                      placeholder="#58DDA3"
                    >
                    <button
                      v-if="form.bg_color"
                      type="button"
                      class="mcg-soft-clear"
                      title="清除颜色"
                      aria-label="清除颜色"
                      @click="form.bg_color = ''"
                    >
                      <VIcon icon="mdi-close" size="13" />
                    </button>
                  </div>
                </label>

                <div class="mcg-soft-field mcg-override-dir">
                  <span class="mcg-soft-label">独立自定义素材目录（可选）</span>
                  <div class="mcg-inline-field mcg-inline-field--compact">
                    <input
                      v-model="form.custom_dir"
                      type="text"
                      class="mcg-soft-input"
                      placeholder="留空自动使用「传素材」目录或媒体服务器图片，点「浏览」直达本库素材目录"
                    >
                    <button
                      v-if="host.canBrowseServer.value"
                      type="button"
                      class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                      @click="pickCustomDir(lib)"
                    >
                      <VIcon icon="mdi-folder-search-outline" size="15" aria-hidden="true" />
                      <span>浏览</span>
                    </button>
                  </div>
                </div>
              </div>

              <div class="mcg-title-card-foot mcg-title-card-foot--web">
                <span class="mcg-swatch-caption">快捷取色</span>
                <div class="mcg-swatch-row mt-0">
                  <button
                    v-for="hex in COLOR_SWATCHES"
                    :key="hex || 'inherit'"
                    type="button"
                    class="mcg-swatch mcg-swatch--pill"
                    :class="{ 'mcg-swatch--on': String(form.bg_color || '').toUpperCase() === hex }"
                    :style="hex ? { backgroundColor: hex } : undefined"
                    :title="hex || '继承全局'"
                    :aria-label="hex || '继承全局'"
                    @click="form.bg_color = hex"
                  >
                    <VIcon v-if="!hex" icon="mdi-close" size="12" />
                  </button>
                </div>
              </div>
            </template>

            <!-- 轻量单库控图与独立轮换：状态展示 + 咔嗒 AI 托管入口 -->
            <div class="mcg-kada-pin-bar">
              <div v-if="!host.isAppRuntime.value" class="mcg-pin-list">
                <span class="mcg-pin-label">独立轮换：</span>
                <span
                  v-for="idx in form.rotate_styles"
                  :key="idx"
                  class="mcg-chip mcg-chip--accent mcg-pin-chip"
                >
                  <span>{{ styleShortName(idx) }}</span>
                  <button type="button" class="mcg-chip-x" title="移出本库轮换" @click="removeRotateStyle(idx)">×</button>
                </span>
                <span v-if="!form.rotate_styles.length" class="mcg-section-note">跟随全局</span>
                <select
                  class="mcg-ai-chip"
                  aria-label="为本库添加轮换风格"
                  @change="addRotateStyle"
                >
                  <option value="">+ 添加风格</option>
                  <option
                    v-for="entry in (state.styles || []).filter(s => !form.rotate_styles.includes(Number(s.index)))"
                    :key="entry.index"
                    :value="entry.index"
                  >
                    {{ String(entry.index).padStart(2, '0') }} {{ entry.name }}
                  </option>
                </select>
                <button
                  v-if="form.rotate_styles.length"
                  type="button"
                  class="mcg-ai-chip"
                  @click="form.rotate_styles = []"
                >
                  恢复全局
                </button>
              </div>

              <div v-if="form.pinned_items.length" class="mcg-pin-list">
                <span class="mcg-pin-label">已钉选代表作：</span>
                <span v-for="(item, pIdx) in form.pinned_items" :key="item.id" class="mcg-chip mcg-chip--accent mcg-pin-chip">
                  <span>#{{ pIdx + 1 }} {{ item.name }}</span>
                  <button v-if="pIdx > 0" type="button" class="mcg-chip-x" title="移到首位 C 位" @click="movePinToFront(pIdx)">↑</button>
                  <button type="button" class="mcg-chip-x" title="取消钉选" @click="removePinned(item.id)">×</button>
                </span>
              </div>

              <div v-if="form.excluded_items.length" class="mcg-pin-list">
                <span class="mcg-pin-label">已排除剧照：</span>
                <span v-for="item in form.excluded_items" :key="item.id" class="mcg-chip mcg-chip--bad mcg-pin-chip">
                  <span>{{ item.name }}</span>
                  <button type="button" class="mcg-chip-x" title="移出排除" @click="removeExcluded(item.id)">×</button>
                </span>
              </div>

              <div class="mcg-kada-tip">
                <VIcon icon="mdi-sparkles" size="14" :color="host.accentColor" aria-hidden="true" />
                <span>
                  想给本库单独设定轮换风格、钉选 C 位代表作或排除剧照？直接对「咔嗒」说：
                  <strong>「把「{{ lib.name }}」设为 1、3、5 循环轮换，或首位钉选《片名》」</strong>
                </span>
                <button
                  type="button"
                  class="mcg-ai-chip"
                  @click="copyKadaPinPrompt(lib)"
                >
                  <VIcon :icon="copiedTipKey === lib.key ? 'mdi-check' : 'mdi-content-copy'" size="12" aria-hidden="true" />
                  <span>{{ copiedTipKey === lib.key ? '已复制话术' : '复制话术' }}</span>
                </button>
              </div>
            </div>

            <div class="mcg-override-actions">
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="savingOverride"
                @click="editingKey = ''"
              >
                取消
              </button>
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--solid mcg-action-btn--sm"
                :disabled="savingOverride"
                @click="submitOverride(lib)"
              >
                <VIcon icon="mdi-content-save-outline" size="15" aria-hidden="true" />
                <span>{{ savingOverride ? '保存中…' : '保存单库覆写' }}</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    </template>
  </section>
</template>
