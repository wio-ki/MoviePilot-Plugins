<script setup>
import StyleGallery from './StyleGallery.vue'

defineProps({
  draft: { type: Object, required: true },
  meta: { type: Object, required: true },
  host: { type: Object, required: true },
  selectedStyleIndex: { type: Number, required: true },
  selectStyleIndex: { type: Function, required: true },
  setStyleVariant: { type: Function, required: true },
})

const ACCENT = 'var(--mcg-accent, #2A8F6B)'
const COLOR_SWATCHES = ['#58DDA3', '#2FA97C', '#3B82F6', '#8B5CF6', '#EC4899', '#F59E0B', '#EF4444', '#B5845C']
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
]
</script>

<template>
  <section role="tabpanel">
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
        :plugin-version="meta.plugin_version"
        :normalize-url="host.normalizePluginUrl"
        @select="selectStyleIndex"
      />
    </div>

    <div v-if="draft.cover_style_variant === 'static'" class="mcg-section">
      <div class="mcg-section-head">
        <div class="mcg-section-title">静态图输出</div>
        <div class="mcg-section-note">动态封面尺寸请在「动图设置」页调整</div>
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
            :menu-props="host.selectMenuProps.value"
            :list-props="host.selectListProps.value"
          />
        </VCol>
      </VRow>
    </div>

    <div class="mcg-section">
      <div class="mcg-section-head">
        <div class="mcg-section-title">点缀色与画面</div>
        <div class="mcg-section-note">全局默认点缀色（标题线条、胶囊标签等处使用）；海报系列默认跟随每张海报主色；在「标题」或「媒体库」中单独指定点缀色时会自动优先生效</div>
      </div>
      <VRow>
        <VCol cols="12" md="4">
          <VSelect
            v-model="draft.bg_color_mode"
            label="点缀色来源"
            :items="BG_COLOR_MODES"
            prepend-inner-icon="mdi-eyedropper-variant"
            density="comfortable"
            variant="outlined"
            :color="ACCENT"
            :menu-props="host.selectMenuProps.value"
            :list-props="host.selectListProps.value"
          />
        </VCol>
        <VCol cols="12" md="4">
          <VSelect
            v-model="draft.use_primary"
            label="素材图片偏好"
            :items="PRIMARY_ITEMS"
            hint="默认按各风格构图自动匹配海报或横版背景图（动/静态均生效）"
            persistent-hint
            prepend-inner-icon="mdi-image-filter-frames"
            density="comfortable"
            variant="outlined"
            :color="ACCENT"
            :menu-props="host.selectMenuProps.value"
            :list-props="host.selectListProps.value"
          />
        </VCol>
        <VCol cols="12" md="4">
          <VTextField
            v-model="draft.color_ratio"
            label="底色和压暗强度"
            hint="0 到 1，默认 0.8；仅对场景系列生效（海报系列与窥视不适用）"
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
</template>
