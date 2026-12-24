<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { unwrapEnvelope } from '../utils/host'

const props = defineProps({
  host: { type: Object, required: true },
})

const browser = computed(() => props.host.fileBrowserState.value)
const isFileMode = computed(() => browser.value.kind === 'file')
const headingId = `mcg-fb-title-${Math.random().toString(36).slice(2, 8)}`

const loading = ref(false)
const errorText = ref('')
const selectedFilePath = ref('')
const data = ref({
  kind: 'directory',
  scope: 'storage',
  current_path: '',
  parent_path: null,
  can_go_up: false,
  roots: [],
  entries: [],
  dir_count: 0,
  file_count: 0,
  matched_file_count: 0,
  truncated: false,
})

let activeController = null
let unregisterHost = null

function abortActive() {
  if (activeController) {
    try { activeController.abort() } catch { /* ignore */ }
    activeController = null
  }
}

async function fetchDir(targetPath = '') {
  abortActive()
  const controller = new AbortController()
  activeController = controller
  loading.value = true
  errorText.value = ''
  try {
    const raw = await props.host.apiGet('browse_fs', {
      params: {
        path: targetPath,
        kind: browser.value.kind,
        scope: browser.value.scope,
        ...(browser.value.libraryName ? { library: browser.value.libraryName } : {}),
      },
      signal: controller.signal,
      timeout: 15000,
    })
    if (controller.signal.aborted) return
    const result = unwrapEnvelope(raw)
    if (result && typeof result === 'object') {
      data.value = {
        kind: result.kind || browser.value.kind,
        scope: result.scope || browser.value.scope,
        current_path: result.current_path || '',
        parent_path: result.parent_path || null,
        can_go_up: Boolean(result.can_go_up),
        roots: Array.isArray(result.roots) ? result.roots : [],
        entries: Array.isArray(result.entries) ? result.entries : [],
        dir_count: Number(result.dir_count || 0),
        file_count: Number(result.file_count || 0),
        matched_file_count: Number(result.matched_file_count || 0),
        truncated: Boolean(result.truncated),
      }
    }
  } catch (error) {
    if (controller.signal.aborted || error?.name === 'AbortError' || error?.code === 'ABORTED') return
    errorText.value = error?.message || '读取服务器目录失败，请重试'
  } finally {
    if (activeController === controller) {
      activeController = null
      loading.value = false
    }
  }
}

const summaryText = computed(() => {
  if (loading.value && !data.value.current_path) return '正在读取目录…'
  if (isFileMode.value) {
    const parts = [`${data.value.matched_file_count} 个可用字体`]
    if (data.value.dir_count > 0) parts.push(`${data.value.dir_count} 个子目录`)
    return parts.join(' · ')
  }
  const parts = [`${data.value.dir_count} 个子目录`]
  if (data.value.matched_file_count > 0) {
    parts.push(`${data.value.matched_file_count} 张图片素材`)
  } else if (data.value.file_count > 0) {
    parts.push(`${data.value.file_count} 个文件`)
  }
  return parts.join(' · ')
})

const selectedFileName = computed(() => {
  const full = String(selectedFilePath.value || '')
  if (!full) return ''
  const parts = full.split('/')
  return parts[parts.length - 1] || full
})

const canConfirm = computed(() => {
  if (loading.value) return false
  return isFileMode.value ? Boolean(selectedFilePath.value) : Boolean(data.value.current_path)
})

function enterDir(path) {
  if (!path || loading.value) return
  props.host.haptic('light')
  void fetchDir(path)
}

function goUp() {
  if (!data.value.can_go_up || !data.value.parent_path || loading.value) return
  props.host.haptic('light')
  void fetchDir(data.value.parent_path)
}

function refreshDir() {
  if (loading.value) return
  void fetchDir(data.value.current_path || browser.value.initialPath || '')
}

function selectFile(path) {
  selectedFilePath.value = path
  props.host.haptic('light')
}

function confirmFile(path) {
  if (!path) return
  props.host.haptic('light')
  props.host.confirmFileBrowser(path)
}

function handleConfirm() {
  if (!canConfirm.value) return
  props.host.haptic('light')
  if (isFileMode.value) {
    props.host.confirmFileBrowser(selectedFilePath.value)
  } else {
    props.host.confirmFileBrowser(data.value.current_path)
  }
}

function handleClose() {
  abortActive()
  props.host.closeFileBrowser()
}

watch(
  () => browser.value.open,
  open => {
    if (open) {
      selectedFilePath.value = isFileMode.value ? String(browser.value.selectedPath || '') : ''
      errorText.value = ''
      data.value = {
        kind: browser.value.kind,
        scope: browser.value.scope,
        current_path: '',
        parent_path: null,
        can_go_up: false,
        roots: [],
        entries: [],
        dir_count: 0,
        file_count: 0,
        matched_file_count: 0,
        truncated: false,
      }
      void fetchDir(browser.value.initialPath || '')
    } else {
      abortActive()
    }
  },
)

onMounted(() => {
  unregisterHost = props.host.registerFileBrowserHost()
})

onBeforeUnmount(() => {
  abortActive()
  unregisterHost?.()
  unregisterHost = null
})
</script>

<template>
  <VDialog
    :model-value="browser.open"
    :max-width="host.isAppRuntime.value ? 600 : 640"
    :content-class="host.dialogContentClass.value"
    scrollable
    @update:model-value="val => { if (!val) handleClose() }"
  >
    <div v-if="browser.open" class="mcg-fb-card" :aria-labelledby="headingId">
      <header class="mcg-fb-head">
        <div class="mcg-fb-head-main">
          <VIcon
            :icon="isFileMode ? 'mdi-format-font' : 'mdi-folder-search-outline'"
            :color="host.accentColor"
            size="20"
            aria-hidden="true"
          />
          <h2 :id="headingId" class="mcg-fb-title">
            {{ browser.title || (isFileMode ? '选择字体文件' : '选择服务器目录') }}
          </h2>
        </div>
        <button
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--icon"
          aria-label="关闭目录浏览"
          title="关闭"
          @click="handleClose"
        >
          <VIcon icon="mdi-close" size="18" aria-hidden="true" />
        </button>
      </header>

      <div v-if="data.roots.length" class="mcg-fb-roots" role="navigation" aria-label="快捷目录">
        <button
          v-for="root in data.roots"
          :key="root.path"
          type="button"
          class="mcg-fb-root"
          :class="{ 'mcg-fb-root--on': data.current_path === root.path }"
          :disabled="loading"
          @click="enterDir(root.path)"
        >
          <VIcon :icon="root.icon || 'mdi-folder-outline'" size="14" aria-hidden="true" />
          <span>{{ root.label }}</span>
        </button>
      </div>

      <div class="mcg-fb-pathbar">
        <button
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--icon"
          :disabled="!data.can_go_up || loading"
          aria-label="返回上级目录"
          title="返回上级目录"
          @click="goUp"
        >
          <VIcon icon="mdi-arrow-up" size="17" aria-hidden="true" />
        </button>
        <div class="mcg-fb-path-box" :title="data.current_path">
          <div class="mcg-fb-path">{{ data.current_path || '读取中…' }}</div>
          <div class="mcg-fb-summary">{{ summaryText }}</div>
        </div>
        <button
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--icon"
          :disabled="loading"
          aria-label="刷新当前目录"
          title="刷新"
          @click="refreshDir"
        >
          <VIcon icon="mdi-refresh" size="17" aria-hidden="true" />
        </button>
      </div>

      <div class="mcg-fb-body">
        <div v-if="errorText" role="alert" class="mcg-banner mcg-banner--error ma-3">
          <div class="mcg-banner-text">{{ errorText }}</div>
          <div class="mcg-banner-actions">
            <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="refreshDir">
              重试
            </button>
          </div>
        </div>

        <div v-else-if="loading && !data.entries.length" class="mcg-fb-state" role="status">
          <VProgressCircular indeterminate size="26" width="2.5" :color="host.accentColor" />
          <span>正在读取服务器目录…</span>
        </div>

        <div v-else-if="!data.entries.length" class="mcg-fb-state">
          <VIcon :icon="isFileMode ? 'mdi-format-font' : 'mdi-folder-open-outline'" size="32" aria-hidden="true" />
          <div class="mcg-fb-empty-title">{{ isFileMode ? '当前目录暂无字体文件' : '当前目录为空' }}</div>
          <div class="mcg-fb-empty-desc">
            <template v-if="isFileMode">
              可先关闭窗口点击「上传」按钮上传 .ttf / .otf / .woff2 字体文件，或切换到上方系统字体目录。
            </template>
            <template v-else>
              可直接点击下方「选择当前目录」，或返回通过「传素材」先上传自定义封面素材。
            </template>
          </div>
        </div>

        <div v-else class="mcg-fb-list" role="list">
          <template v-for="entry in data.entries" :key="entry.path">
            <button
              v-if="entry.type === 'dir'"
              type="button"
              role="listitem"
              class="mcg-fb-row mcg-fb-row--dir"
              :disabled="loading"
              @click="enterDir(entry.path)"
            >
              <VIcon icon="mdi-folder-outline" :color="host.accentColor" size="20" class="mcg-fb-row-icon" aria-hidden="true" />
              <span class="mcg-fb-row-main">
                <span class="mcg-fb-row-name">{{ entry.name }}</span>
              </span>
              <VIcon icon="mdi-chevron-right" size="18" class="mcg-fb-row-arrow" aria-hidden="true" />
            </button>

            <button
              v-else-if="entry.selectable"
              type="button"
              role="listitem"
              class="mcg-fb-row mcg-fb-row--file"
              :class="{ 'mcg-fb-row--selected': selectedFilePath === entry.path }"
              :aria-pressed="selectedFilePath === entry.path"
              @click="selectFile(entry.path)"
              @dblclick="confirmFile(entry.path)"
            >
              <VIcon
                :icon="selectedFilePath === entry.path ? 'mdi-check-circle' : 'mdi-format-font'"
                :color="selectedFilePath === entry.path ? host.accentColor : undefined"
                size="20"
                class="mcg-fb-row-icon"
                aria-hidden="true"
              />
              <span class="mcg-fb-row-main">
                <span class="mcg-fb-row-name">{{ entry.name }}</span>
                <span class="mcg-fb-row-meta">{{ entry.size_text }}<template v-if="entry.mtime"> · {{ entry.mtime }}</template></span>
              </span>
              <span v-if="entry.ext" class="mcg-fb-ext">{{ entry.ext }}</span>
            </button>

            <div
              v-else
              role="listitem"
              class="mcg-fb-row mcg-fb-row--preview"
            >
              <VIcon icon="mdi-image-outline" size="19" class="mcg-fb-row-icon" aria-hidden="true" />
              <span class="mcg-fb-row-main">
                <span class="mcg-fb-row-name">{{ entry.name }}</span>
                <span class="mcg-fb-row-meta">{{ entry.size_text }}<template v-if="entry.mtime"> · {{ entry.mtime }}</template></span>
              </span>
              <span v-if="entry.ext" class="mcg-fb-ext">{{ entry.ext }}</span>
            </div>
          </template>

          <div v-if="data.truncated" class="mcg-fb-truncated">
            仅展示前 300 项，进入子目录可进一步浏览
          </div>
        </div>
      </div>

      <footer class="mcg-fb-foot">
        <div class="mcg-fb-foot-hint">
          <template v-if="isFileMode">
            <span v-if="selectedFileName" class="mcg-fb-picked" :title="selectedFilePath">已选：{{ selectedFileName }}</span>
            <span v-else>点选上方字体文件后确认</span>
          </template>
          <template v-else>
            <span>进入目标目录后点击确认即可选用</span>
          </template>
        </div>
        <div class="mcg-fb-foot-actions">
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--line"
            @click="handleClose"
          >
            取消
          </button>
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--solid"
            :disabled="!canConfirm"
            @click="handleConfirm"
          >
            <VIcon icon="mdi-check" size="16" aria-hidden="true" />
            <span>{{ isFileMode ? '选择此字体' : '选择当前目录' }}</span>
          </button>
        </div>
      </footer>
    </div>
  </VDialog>
</template>
