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

const COLOR_SWATCHES = ['', '#2FA97C', '#B5845C', '#D9604A', '#5B768F', '#7E6E8E', '#A67C37', '#6C8482', '#3A4240']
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

const unmatchedLibraries = computed(() => {
  const servers = Array.isArray(props.draft.selected_servers) ? props.draft.selected_servers : []
  const existing = new Set(rows.value.map(r => String(r.key || '').trim()))
  const seen = new Set()
  const list = []
  for (const item of props.meta.library_items || []) {
    const name = String(item?.name || '').trim()
    if (!name) continue
    if (item.server && servers.length && !servers.includes(item.server)) continue
    if (item.has_builtin_template !== false) continue
    if (existing.has(name) || seen.has(name)) continue
    seen.add(name)
    list.push(item)
  }
  return list
})

function addRow(prefill = null) {
  const name = prefill?.name || ''
  let main = name
  let sub = ''
  let color = ''
  if (prefill?.template) {
    const parsed = parseTitleYaml(prefill.template)
    const first = parsed.rows?.[0]
    if (first) {
      main = first.main || name
      sub = first.sub || ''
      color = first.color || ''
    }
  }
  rows.value.push({
    id: `${Date.now()}-${Math.random()}`,
    key: name,
    main,
    sub,
    color,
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
          <div class="mcg-section-note">未手动配置的常见媒体库会自动套用内置中英文副标；如需微调标题或指定点缀色，点「按内置模板一键生成」即可可视化编辑，填写点缀色后自动生效</div>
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
          <span>{{ loadingLibraries ? '加载媒体库…' : librariesError ? '重试加载媒体库' : '按内置模板一键生成' }}</span>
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

      <div v-if="unmatchedLibraries.length && !parseError" class="mcg-unmatched-libs mb-3" role="status">
        <div class="mcg-unmatched-head">
          <VIcon icon="mdi-information-outline" size="16" color="#C98A1B" class="mcg-unmatched-icon" aria-hidden="true" />
          <span class="mcg-unmatched-text">内置模板未收录以下 {{ unmatchedLibraries.length }} 个媒体库，点击可直接添加并自定义标题：</span>
        </div>
        <div class="mcg-unmatched-chips">
          <button
            v-for="lib in unmatchedLibraries"
            :key="lib.value || lib.name"
            type="button"
            class="mcg-target mcg-unmatched-chip"
            @click="addRow(lib)"
          >
            <span>+ {{ lib.name }}</span>
          </button>
        </div>
      </div>

      <!-- 可视化编辑模式 -->
      <template v-if="editMode === 'visual' && !parseError">
        <div v-if="!rows.length" class="mcg-empty">
          <VIcon icon="mdi-format-title" size="30" aria-hidden="true" />
          <div>暂未配置自定义标题；点击「按内置模板一键生成」或「新增一条」开始编辑。</div>
        </div>

        <div v-else class="mcg-title-cards">
          <div
            v-for="(row, idx) in rows"
            :key="row.id"
            class="mcg-title-card"
            :class="{ 'mcg-title-card--web': !host.isAppRuntime.value }"
          >
            <!-- App 端保留原生高颜值分组胶囊输入体验 -->
            <template v-if="host.isAppRuntime.value">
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
                  placeholder="留空跟随风格，如 #B5845C"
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
            </template>

            <!-- Web 端：对齐 App 端的柔和软填充胶囊卡片，彻底去除生硬浮标切线外框 -->
            <template v-else>
              <div class="mcg-title-card-head">
                <div class="mcg-title-card-preview">
                  <span class="mcg-title-idx">{{ String(idx + 1).padStart(2, '0') }}</span>
                  <span
                    class="mcg-title-dot"
                    :style="row.color ? { backgroundColor: row.color } : undefined"
                  />
                  <span class="mcg-title-main-preview">{{ row.main || row.key || '未命名媒体库' }}</span>
                  <span v-if="row.sub" class="mcg-title-sub-preview">{{ row.sub }}</span>
                </div>
                <button
                  type="button"
                  class="mcg-title-del-btn"
                  aria-label="删除此条标题配置"
                  title="删除此条"
                  @click="removeRow(idx)"
                >
                  <VIcon icon="mdi-delete-outline" size="15" aria-hidden="true" />
                  <span>删除</span>
                </button>
              </div>

              <div class="mcg-soft-grid">
                <label class="mcg-soft-field">
                  <span class="mcg-soft-label">媒体库原名</span>
                  <input
                    v-model="row.key"
                    type="text"
                    class="mcg-soft-input"
                    placeholder="与媒体服务器名称一致"
                    @input="syncToYaml"
                  >
                </label>
                <label class="mcg-soft-field">
                  <span class="mcg-soft-label">主标题</span>
                  <input
                    v-model="row.main"
                    type="text"
                    class="mcg-soft-input"
                    placeholder="如 电影"
                    @input="syncToYaml"
                  >
                </label>
                <label class="mcg-soft-field">
                  <span class="mcg-soft-label">副标题（英文 / 补充）</span>
                  <input
                    v-model="row.sub"
                    type="text"
                    class="mcg-soft-input"
                    placeholder="如 MOVIES"
                    @input="syncToYaml"
                  >
                </label>
                <label class="mcg-soft-field">
                  <span class="mcg-soft-label">可选点缀色</span>
                  <div class="mcg-soft-color-wrap">
                    <span
                      class="mcg-soft-color-chip"
                      :style="row.color ? { backgroundColor: row.color } : undefined"
                    />
                    <input
                      v-model="row.color"
                      type="text"
                      class="mcg-soft-input mcg-soft-input--color"
                      placeholder="留空跟随风格，如 #B5845C"
                      @input="syncToYaml"
                    >
                    <button
                      v-if="row.color"
                      type="button"
                      class="mcg-soft-clear"
                      title="清除颜色"
                      aria-label="清除颜色"
                      @click.prevent="row.color = ''; syncToYaml()"
                    >
                      <VIcon icon="mdi-close" size="13" aria-hidden="true" />
                    </button>
                  </div>
                </label>
              </div>

              <div class="mcg-title-card-foot mcg-title-card-foot--web">
                <span class="mcg-swatch-caption">点缀色预设</span>
                <div class="mcg-swatch-row mt-0">
                  <button
                    v-for="hex in COLOR_SWATCHES"
                    :key="hex || 'none'"
                    type="button"
                    class="mcg-swatch mcg-swatch--pill"
                    :class="{ 'mcg-swatch--on': String(row.color || '').toUpperCase() === hex }"
                    :style="hex ? { backgroundColor: hex } : undefined"
                    :title="hex || '清除颜色'"
                    :aria-label="hex || '清除颜色'"
                    @click="row.color = hex; syncToYaml()"
                  >
                    <VIcon v-if="!hex" icon="mdi-close" size="12" />
                  </button>
                </div>
              </div>
            </template>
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
