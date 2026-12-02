<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  draft: { type: Object, required: true },
  meta: { type: Object, required: true },
  host: { type: Object, required: true },
  loadingLibraries: { type: Boolean, required: true },
  librariesError: { type: String, required: true },
  handleTitleTemplate: { type: Function, required: true },
})

const COLOR_SWATCHES = ['', '#58DDA3', '#2FA97C', '#3B82F6', '#8B5CF6', '#EC4899', '#F59E0B', '#EF4444', '#B5845C']
const editMode = ref('visual')
const showTitleRequirements = ref(false)
const rows = ref([])
const parseError = ref('')
let syncingFromVisual = false

function unquoteYamlScalar(raw) {
  const s = String(raw || '').trim()
  if (!s) return ''
  if (s.startsWith('"') && s.endsWith('"') && s.length >= 2) {
    try { return JSON.parse(s) } catch { return s.slice(1, -1) }
  }
  if (s.startsWith("'") && s.endsWith("'") && s.length >= 2) {
    return s.slice(1, -1).replaceAll("''", "'")
  }
  return s
}

function formatYamlScalar(value) {
  const s = String(value ?? '')
  if (s === '') return '""'
  if (/^[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_\s\-\u4e00-\u9fff.]*$/.test(s) && !/^(true|false|null|yes|no|~)$/i.test(s.trim())) {
    return s
  }
  return JSON.stringify(s)
}

function parseTitleYaml(source) {
  const text = String(source || '')
  const lines = text.split(/\r?\n/)
  const parsed = []
  let current = null
  for (let i = 0; i < lines.length; i++) {
    const rawLine = lines[i]
    const trimmed = rawLine.trim()
    if (!trimmed || trimmed.startsWith('#')) continue

    const itemMatch = rawLine.match(/^\s+-\s*(.*)$/)
    if (itemMatch) {
      if (!current) {
        return { rows: [], error: `第 ${i + 1} 行出现未归属任何媒体库的列表项` }
      }
      current.values.push(unquoteYamlScalar(itemMatch[1]))
      continue
    }

    const keyMatch = rawLine.match(/^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^:\s#][^:：]*?)\s*[:：]\s*(.*)$/)
    if (!keyMatch) {
      return { rows: [], error: `第 ${i + 1} 行格式无法识别，请检查冒号或缩进` }
    }
    const key = unquoteYamlScalar(keyMatch[1])
    const rest = keyMatch[2].trim()
    current = { key, values: [] }
    if (rest && !rest.startsWith('#')) {
      if (rest.startsWith('[') && rest.endsWith(']')) {
        const inner = rest.slice(1, -1).trim()
        if (inner) {
          for (const piece of inner.split(',')) current.values.push(unquoteYamlScalar(piece))
        }
      } else {
        current.values.push(unquoteYamlScalar(rest))
      }
    }
    parsed.push(current)
  }

  return {
    error: '',
    rows: parsed.map((entry, idx) => ({
      id: `${idx}-${entry.key}`,
      key: entry.key,
      main: entry.values[0] ?? entry.key,
      sub: entry.values[1] ?? '',
      color: entry.values[2] ?? '',
    })),
  }
}

function serializeRowsToYaml(list) {
  const blocks = []
  for (const row of list) {
    const key = String(row.key || '').trim()
    if (!key) continue
    const main = String(row.main ?? '').trim() || key
    const sub = String(row.sub ?? '').trim()
    const color = String(row.color ?? '').trim()
    const lines = [
      `${formatYamlScalar(key)}:`,
      `  - ${formatYamlScalar(main)}`,
      `  - ${formatYamlScalar(sub)}`,
    ]
    if (color) lines.push(`  - ${formatYamlScalar(color)}`)
    blocks.push(lines.join('\n'))
  }
  return blocks.length ? `${blocks.join('\n\n')}\n` : ''
}

function syncFromYaml() {
  const result = parseTitleYaml(props.draft.title_config)
  parseError.value = result.error
  if (!result.error) {
    rows.value = result.rows
  }
}

function syncToYaml() {
  syncingFromVisual = true
  props.draft.title_config = serializeRowsToYaml(rows.value)
  parseError.value = ''
  window.setTimeout(() => { syncingFromVisual = false }, 0)
}

watch(
  () => props.draft.title_config,
  () => {
    if (!syncingFromVisual) syncFromYaml()
  },
  { immediate: true },
)

const unusedLibraries = computed(() => {
  const existing = new Set(rows.value.map(r => String(r.key || '').trim()))
  return (props.meta.library_items || []).filter(item => item.name && !existing.has(item.name))
})

function addRow(prefill = null) {
  const name = prefill?.name || ''
  rows.value.push({
    id: `${Date.now()}-${Math.random()}`,
    key: name,
    main: name,
    sub: '',
    color: '',
  })
  syncToYaml()
  props.host.haptic('light')
}

function removeRow(index) {
  rows.value.splice(index, 1)
  syncToYaml()
  props.host.haptic('light')
}

function toggleRequirements() {
  showTitleRequirements.value = !showTitleRequirements.value
  props.host.haptic('light')
}
</script>

<template>
  <section role="tabpanel">
    <div class="mcg-section">
      <div class="mcg-bar">
        <div class="mcg-section-head mb-0">
          <div class="mcg-section-title">封面标题</div>
          <div class="mcg-section-note">未配置的媒体库直接使用媒体库名称，副标题留空；第三项可选点缀色，支持可视化卡片与 YAML 双向同步</div>
        </div>
        <div class="mcg-seg" role="group" aria-label="编辑模式">
          <button
            type="button"
            class="mcg-seg-item"
            :class="{ 'mcg-seg-item--on': editMode === 'visual' }"
            @click="editMode = 'visual'"
          >
            可视化编辑
          </button>
          <button
            type="button"
            class="mcg-seg-item"
            :class="{ 'mcg-seg-item--on': editMode === 'yaml' }"
            @click="editMode = 'yaml'"
          >
            YAML 源码
          </button>
        </div>
      </div>

      <div class="mcg-banner-actions mb-3">
        <button type="button" class="mcg-action-btn mcg-action-btn--sm" :disabled="loadingLibraries" @click="handleTitleTemplate">
          <VIcon icon="mdi-auto-fix" size="15" aria-hidden="true" />
          <span>{{ loadingLibraries ? '加载媒体库…' : librariesError ? '重试加载媒体库' : '按媒体库补全模板' }}</span>
        </button>
        <button
          v-if="editMode === 'visual'"
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
          @click="addRow()"
        >
          <VIcon icon="mdi-plus" size="15" aria-hidden="true" />
          <span>新增一条</span>
        </button>
        <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="toggleRequirements">
          <VIcon icon="mdi-text-box-outline" size="15" aria-hidden="true" />
          <span>填写要求</span>
        </button>
      </div>

      <div v-if="parseError" role="alert" class="mcg-banner mcg-banner--error">
        <div class="mcg-banner-text">YAML 语法校验未通过：{{ parseError }}（请切换到「YAML 源码」修正）</div>
      </div>

      <pre v-if="showTitleRequirements" class="mcg-code-hint mb-3">{{ meta.title_example }}</pre>

      <!-- 可视化编辑模式 -->
      <template v-if="editMode === 'visual' && !parseError">
        <div v-if="unusedLibraries.length" class="mcg-quick-libs mb-3">
          <span class="mcg-targets-label">快速添加媒体库：</span>
          <button
            v-for="lib in unusedLibraries.slice(0, 8)"
            :key="lib.value"
            type="button"
            class="mcg-target"
            @click="addRow(lib)"
          >
            <span>+ {{ lib.name }}</span>
          </button>
        </div>

        <div v-if="!rows.length" class="mcg-empty">
          <VIcon icon="mdi-format-title" size="30" aria-hidden="true" />
          <div>暂未配置自定义标题；点击「按媒体库补全模板」或「新增一条」开始编辑。</div>
        </div>

        <div v-else class="mcg-title-cards">
          <div v-for="(row, idx) in rows" :key="row.id" class="mcg-title-card">
            <div class="mcg-title-card-grid">
              <VTextField
                v-model="row.key"
                label="媒体库原名"
                placeholder="需与 Emby/Jellyfin 名称一致"
                density="compact"
                variant="outlined"
                :color="host.accentColor"
                hide-details
                @update:model-value="syncToYaml"
              />
              <VTextField
                v-model="row.main"
                label="主标题"
                placeholder="如 电影"
                density="compact"
                variant="outlined"
                :color="host.accentColor"
                hide-details
                @update:model-value="syncToYaml"
              />
              <VTextField
                v-model="row.sub"
                label="副标题（英文/补充）"
                placeholder="如 MOVIES"
                density="compact"
                variant="outlined"
                :color="host.accentColor"
                hide-details
                @update:model-value="syncToYaml"
              />
              <VTextField
                v-model="row.color"
                label="可选点缀色"
                placeholder="如 #B5845C"
                density="compact"
                variant="outlined"
                clearable
                :color="host.accentColor"
                hide-details
                @update:model-value="syncToYaml"
              />
            </div>
            <div class="mcg-title-card-foot">
              <div class="mcg-swatch-row mt-0">
                <button
                  v-for="hex in COLOR_SWATCHES"
                  :key="hex || 'none'"
                  type="button"
                  class="mcg-swatch mcg-swatch--sm"
                  :class="{ 'mcg-swatch--on': String(row.color || '').toUpperCase() === hex }"
                  :style="hex ? { backgroundColor: hex } : undefined"
                  :title="hex || '清除颜色'"
                  :aria-label="hex || '清除颜色'"
                  @click="row.color = hex; syncToYaml()"
                >
                  <VIcon v-if="!hex" icon="mdi-close" size="12" />
                </button>
              </div>
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                aria-label="删除此条标题配置"
                @click="removeRow(idx)"
              >
                <VIcon icon="mdi-delete-outline" size="15" color="#D9604A" aria-hidden="true" />
                <span>删除</span>
              </button>
            </div>
          </div>
        </div>
      </template>

      <!-- YAML 源码模式 -->
      <VTextarea
        v-else
        v-model="draft.title_config"
        class="mcg-yaml-field"
        label="媒体库标题配置（YAML）"
        rows="12"
        auto-grow
        variant="outlined"
        :color="host.accentColor"
        :error-messages="parseError"
        spellcheck="false"
      />
    </div>
  </section>
</template>
