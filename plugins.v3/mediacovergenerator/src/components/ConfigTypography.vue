<script setup>
import { reactive, ref } from 'vue'
import { unwrapEnvelope, versionedStaticUrl } from '../utils/host'

const props = defineProps({
  draft: { type: Object, required: true },
  meta: { type: Object, required: true },
  host: { type: Object, required: true },
})

const NULLABLE_NUMERIC_KEYS = [
  'zh_font_size',
  'en_font_size',
  'zh_font_offset',
  'title_spacing',
  'en_line_spacing',
  'zh_letter_spacing',
  'en_letter_spacing',
]

const ALLOWED_FONT_RE = /\.(ttf|otf|woff2?|ttc)$/i

const typeImgFallback = reactive({})
const uploadingSlot = ref('')
const browsingSlot = ref('')
const livePreviewUrl = ref('')
const livePreviewMeta = ref('')
const livePreviewLoading = ref(false)
const livePreviewError = ref('')

function parseStyleIndex() {
  const raw = String(props.draft.cover_style_base || props.draft.cover_style || 'static_1')
  const num = Number(raw.split('_').pop())
  return Number.isFinite(num) && num >= 1 ? Math.min(16, Math.max(1, Math.trunc(num))) : 1
}

function toOptNum(val) {
  if (val === '' || val === null || val === undefined) return null
  const num = Number(val)
  return Number.isFinite(num) ? num : null
}

async function runLivePreview() {
  if (livePreviewLoading.value) return
  livePreviewLoading.value = true
  livePreviewError.value = ''
  try {
    const payload = {
      style_index: parseStyleIndex(),
      zh_font_preset: props.draft.zh_font_preset || 'auto',
      en_font_preset: props.draft.en_font_preset || 'auto',
      zh_font_custom: props.draft.zh_font_custom || '',
      en_font_custom: props.draft.en_font_custom || '',
      title_scale: toOptNum(props.draft.title_scale) ?? 1.0,
      zh_font_size: toOptNum(props.draft.zh_font_size),
      en_font_size: toOptNum(props.draft.en_font_size),
      zh_font_offset: toOptNum(props.draft.zh_font_offset),
      title_spacing: toOptNum(props.draft.title_spacing),
      en_line_spacing: toOptNum(props.draft.en_line_spacing),
      zh_letter_spacing: toOptNum(props.draft.zh_letter_spacing),
      en_letter_spacing: toOptNum(props.draft.en_letter_spacing),
      blur_size: toOptNum(props.draft.blur_size),
      color_ratio: toOptNum(props.draft.color_ratio),
      bg_color_mode: props.draft.bg_color_mode || 'auto',
      custom_bg_color: props.draft.custom_bg_color || '',
    }
    const raw = await props.host.apiPost('live_preview', payload, { timeout: 25000 })
    const data = unwrapEnvelope(raw)
    if (data?.data_url) {
      livePreviewUrl.value = data.data_url
      livePreviewMeta.value = `${data.library || '预览'} · 风格 ${String(data.style_index || 1).padStart(2, '0')} · ${data.elapsed_ms || 0}ms`
      props.host.haptic('light')
    }
  } catch (error) {
    livePreviewError.value = error?.message || '实时预览渲染失败'
  } finally {
    livePreviewLoading.value = false
  }
}

function isPresetActive(preset) {
  if (props.draft.zh_font_custom || props.draft.en_font_custom) return false
  return Object.entries(preset.values || {}).every(([k, v]) => props.draft[k] === v)
}

function applyTypographyPreset(preset) {
  Object.entries(preset.values || {}).forEach(([k, v]) => {
    props.draft[k] = v
  })
  props.draft.zh_font_custom = ''
  props.draft.en_font_custom = ''
  if (preset.key === 'auto') {
    NULLABLE_NUMERIC_KEYS.forEach(k => {
      props.draft[k] = null
    })
    props.draft.title_scale = 1.0
  }
  props.host.haptic('light')
}

function typePreviewUrl(key) {
  if (!typeImgFallback[key] && props.meta.static_asset_base) {
    return versionedStaticUrl(props.meta.static_asset_base, `type_${key}.webp`, props.meta.plugin_version)
  }
  if (props.meta.asset_base) {
    return props.host.normalizePluginUrl(`${props.meta.asset_base}type_${key}.webp`)
  }
  return ''
}

function onTypeImgError(key) {
  if (!typeImgFallback[key] && props.meta.asset_base) {
    typeImgFallback[key] = true
  }
}

async function uploadFont(slot) {
  if (uploadingSlot.value) return
  uploadingSlot.value = slot
  try {
    const result = await props.host.pickAndUploadFont(slot)
    if (result?.path) {
      if (slot === 'en') props.draft.en_font_custom = result.path
      else props.draft.zh_font_custom = result.path
    }
  } catch (error) {
    props.host.notify('error', error?.message || '上传字体失败')
  } finally {
    uploadingSlot.value = ''
  }
}

async function browseFont(slot) {
  if (browsingSlot.value) return
  browsingSlot.value = slot
  try {
    const currentValue = String(slot === 'en' ? props.draft.en_font_custom || '' : props.draft.zh_font_custom || '').trim()
    const picked = await props.host.selectHostFile({
      title: slot === 'en' ? '选择副标题字体文件' : '选择主标题字体文件',
      scope: 'font',
      initialPath: props.meta?.font_dir || undefined,
      selectedPath: currentValue,
    })
    if (!picked) return
    if (!ALLOWED_FONT_RE.test(picked)) {
      props.host.notify('warning', '请选择字体文件（.ttf / .otf / .woff / .woff2 / .ttc）')
      return
    }
    if (slot === 'en') props.draft.en_font_custom = picked
    else props.draft.zh_font_custom = picked
    props.host.haptic('light')
  } catch (error) {
    props.host.notify('error', error?.message || '浏览字体目录失败')
  } finally {
    browsingSlot.value = ''
  }
}
</script>

<template>
  <section role="tabpanel">
    <div class="mcg-section">
      <div class="mcg-section-head">
        <div class="mcg-section-title">字体搭配</div>
        <div class="mcg-section-note">每款风格都有设计好的字体和字号；选「跟随风格」会恢复原始排版参数</div>
      </div>
      <div class="mcg-gallery" data-glass-optical-surface data-glass-optical-mode="dynamic">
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
        <div class="mcg-section-note">内置字体会自动下载；也支持直接上传字体文件，或填写链接 / 宿主安全目录内的路径</div>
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
            :color="host.accentColor"
            :menu-props="host.selectMenuProps.value"
            :list-props="host.selectListProps.value"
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
            :color="host.accentColor"
            :menu-props="host.selectMenuProps.value"
            :list-props="host.selectListProps.value"
          />
        </VCol>
        <VCol cols="12" md="6">
          <div class="mcg-inline-field mcg-inline-field--stacked">
            <VTextField
              v-model="draft.zh_font_custom"
              label="自定义主标题字体"
              hint="支持上传字体、点「浏览」选择已上传字体，或填字体链接/路径"
              persistent-hint
              prepend-inner-icon="mdi-link-variant"
              density="comfortable"
              variant="outlined"
              clearable
              :color="host.accentColor"
            />
            <div class="mcg-inline-actions">
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="Boolean(uploadingSlot)"
                @click="uploadFont('zh')"
              >
                <VIcon icon="mdi-upload-outline" size="15" aria-hidden="true" />
                <span>{{ uploadingSlot === 'zh' ? '上传中…' : '上传' }}</span>
              </button>
              <button
                v-if="host.canBrowseServer.value"
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="Boolean(browsingSlot)"
                @click="browseFont('zh')"
              >
                <VIcon icon="mdi-folder-search-outline" size="15" aria-hidden="true" />
                <span>浏览</span>
              </button>
            </div>
          </div>
        </VCol>
        <VCol cols="12" md="6">
          <div class="mcg-inline-field mcg-inline-field--stacked">
            <VTextField
              v-model="draft.en_font_custom"
              label="自定义副标题字体"
              hint="支持上传字体、点「浏览」选择已上传字体，或填字体链接/路径"
              persistent-hint
              prepend-inner-icon="mdi-link-variant"
              density="comfortable"
              variant="outlined"
              clearable
              :color="host.accentColor"
            />
            <div class="mcg-inline-actions">
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="Boolean(uploadingSlot)"
                @click="uploadFont('en')"
              >
                <VIcon icon="mdi-upload-outline" size="15" aria-hidden="true" />
                <span>{{ uploadingSlot === 'en' ? '上传中…' : '上传' }}</span>
              </button>
              <button
                v-if="host.canBrowseServer.value"
                type="button"
                class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
                :disabled="Boolean(browsingSlot)"
                @click="browseFont('en')"
              >
                <VIcon icon="mdi-folder-search-outline" size="15" aria-hidden="true" />
                <span>浏览</span>
              </button>
            </div>
          </div>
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
          <VTextField v-model="draft.title_scale" label="整体缩放" hint="默认 1.0" persistent-hint type="number" min="0.1" step="0.05" density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="6" md="4">
          <VTextField v-model="draft.zh_font_size" label="主标题字号" hint="留空跟随风格" persistent-hint type="number" min="1" clearable density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="6" md="4">
          <VTextField v-model="draft.en_font_size" label="副标题字号" hint="留空跟随风格" persistent-hint type="number" min="1" clearable density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="6" md="4">
          <VTextField v-model="draft.zh_letter_spacing" label="主标题字距" hint="字号百分比，可负" persistent-hint type="number" clearable density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="6" md="4">
          <VTextField v-model="draft.en_letter_spacing" label="副标题字距" hint="字号百分比，可负" persistent-hint type="number" clearable density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="6" md="4">
          <VTextField v-model="draft.title_spacing" label="主副标题间距" hint="留空跟随风格" persistent-hint type="number" min="0" clearable density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="6" md="4">
          <VTextField v-model="draft.en_line_spacing" label="副标题行距" hint="折行时使用" persistent-hint type="number" min="0" clearable density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="6" md="4">
          <VTextField v-model="draft.zh_font_offset" label="标题上下偏移" hint="上移填负值" persistent-hint type="number" clearable density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="12" sm="6" md="4">
          <VTextField v-model="draft.blur_size" label="背景虚化强度" hint="默认 50；仅对带虚化背景的风格生效（预告/景深/详情/扇面/胶卷）" persistent-hint type="number" min="0" density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
      </VRow>

      <div class="mcg-live-preview-box">
        <div class="mcg-live-preview-head">
          <div>
            <div class="mcg-section-title">实时排版预览（WYSIWYG）</div>
            <div class="mcg-section-note">无需保存或全量生成，直接按当前字号、字距、虚化与配色渲染单帧效果</div>
          </div>
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
            :disabled="livePreviewLoading"
            @click="runLivePreview"
          >
            <VIcon icon="mdi-eye-refresh-outline" size="16" aria-hidden="true" />
            <span>{{ livePreviewLoading ? '渲染中…' : (livePreviewUrl ? '刷新预览' : '生成实时预览') }}</span>
          </button>
        </div>
        <div v-if="livePreviewError" role="alert" class="mcg-banner mcg-banner--error mt-2">
          <div class="mcg-banner-text">{{ livePreviewError }}</div>
        </div>
        <div v-if="livePreviewUrl" class="mcg-live-preview-stage">
          <img :src="livePreviewUrl" alt="实时排版预览">
          <div class="mcg-live-preview-meta">{{ livePreviewMeta }}</div>
        </div>
      </div>
    </div>
  </section>
</template>
