<script setup>
import { ref } from 'vue'

const props = defineProps({
  draft: { type: Object, required: true },
  meta: { type: Object, required: true },
  host: { type: Object, required: true },
  loadingLibraries: { type: Boolean, required: true },
  librariesError: { type: String, required: true },
  handleTitleTemplate: { type: Function, required: true },
})

const ACCENT = '#2FA97C'

const showTitleRequirements = ref(false)

function fillTitleExample() {
  showTitleRequirements.value = !showTitleRequirements.value
  props.host.haptic('light')
}
</script>

<template>
  <section role="tabpanel">
    <div class="mcg-section">
      <div class="mcg-section-head">
        <div class="mcg-section-title">封面标题（YAML）</div>
        <div class="mcg-section-note">未配置的媒体库直接使用媒体库名称，副标题留空；第三项可选点缀色</div>
      </div>
      <div class="mcg-banner-actions mb-3">
        <button type="button" class="mcg-action-btn mcg-action-btn--sm" :disabled="loadingLibraries" @click="handleTitleTemplate">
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
</template>
