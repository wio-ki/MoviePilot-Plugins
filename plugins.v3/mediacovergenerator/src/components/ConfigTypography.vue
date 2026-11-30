<script setup>
import { reactive } from 'vue'

const props = defineProps({
  draft: { type: Object, required: true },
  meta: { type: Object, required: true },
  host: { type: Object, required: true },
})

const ACCENT = '#2FA97C'
const NULLABLE_NUMERIC_KEYS = [
  'zh_font_size',
  'en_font_size',
  'zh_font_offset',
  'title_spacing',
  'en_line_spacing',
  'zh_letter_spacing',
  'en_letter_spacing',
]

const typeImgFallback = reactive({})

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
  if (typeImgFallback[key] && props.meta.static_asset_base) {
    return `${props.meta.static_asset_base}type_${key}.webp`
  }
  if (props.meta.asset_base) {
    return props.host.normalizePluginUrl(`${props.meta.asset_base}type_${key}.webp`)
  }
  return props.meta.static_asset_base ? `${props.meta.static_asset_base}type_${key}.webp` : ''
}

function onTypeImgError(key) {
  if (!typeImgFallback[key] && props.meta.static_asset_base) {
    typeImgFallback[key] = true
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
</template>
