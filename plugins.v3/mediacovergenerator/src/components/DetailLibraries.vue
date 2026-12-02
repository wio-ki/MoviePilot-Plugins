<script setup>
import { reactive, ref } from 'vue'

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
  host: { type: Object, required: true },
})

const SORT_LABELS = {
  Random: '随机',
  DateCreated: '最新入库',
  PremiereDate: '最新发行',
}
const SORT_OPTIONS = [
  { title: '继承全局默认', value: '' },
  { title: '随机', value: 'Random' },
  { title: '最新入库', value: 'DateCreated' },
  { title: '最新发行', value: 'PremiereDate' },
]
const COLOR_SWATCHES = ['', '#58DDA3', '#2FA97C', '#3B82F6', '#8B5CF6', '#EC4899', '#F59E0B', '#EF4444', '#B5845C']

const editingKey = ref('')
const savingOverride = ref(false)
const uploadingKey = ref('')
const form = reactive({
  sort_by: '',
  bg_color: '',
  locked: false,
  custom_dir: '',
})

function hasOverride(lib) {
  const ov = lib?.override || {}
  return Boolean(ov.locked || ov.sort_by || ov.bg_color || ov.custom_dir)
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
  editingKey.value = lib.key
  props.host.haptic('light')
}

async function pickCustomDir() {
  const picked = await props.host.selectHostDirectory({ title: '选择独立素材目录' })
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

      <div class="mcg-libs">
        <div v-for="lib in libraries" :key="lib.key" class="mcg-lib-group">
          <div class="mcg-lib">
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
              <div class="mcg-lib-note" :title="lib.status?.message || ''">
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
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="Boolean(busyAction) || uploadingKey === lib.key"
                title="上传自定义图片作为该媒体库封面素材"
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
                  仅生成 GIF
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

          <div v-if="editingKey === lib.key" class="mcg-override-panel">
            <div class="mcg-override-head">
              <strong>「{{ lib.name }}」单库独立覆写</strong>
              <span class="mcg-section-note">留空项继续继承全局设置；锁定后定时/入库/批量生成会自动跳过此库</span>
            </div>
            <VRow dense>
              <VCol cols="12" sm="6" md="4">
                <VSwitch
                  v-model="form.locked"
                  label="锁定当前封面"
                  hint="定时与入库自动更新将跳过"
                  persistent-hint
                  :color="host.accentColor"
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
                <div class="mcg-inline-field">
                  <VTextField
                    v-model="form.custom_dir"
                    label="独立自定义素材目录（可选）"
                    placeholder="如 /mnt/custom/动漫，留空使用全局目录或媒体服务器图片"
                    density="compact"
                    variant="outlined"
                    clearable
                    :color="host.accentColor"
                    hide-details
                  />
                  <button
                    v-if="host.canSelectFiles.value"
                    type="button"
                    class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                    @click="pickCustomDir"
                  >
                    <VIcon icon="mdi-folder-search-outline" size="15" aria-hidden="true" />
                    <span>浏览</span>
                  </button>
                </div>
              </VCol>
            </VRow>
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
