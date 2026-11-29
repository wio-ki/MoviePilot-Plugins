<script setup>
import { reactive } from 'vue'

const props = defineProps({
  styles: { type: Array, default: () => [] },
  selectedIndex: { type: Number, default: 1 },
  variant: { type: String, default: 'animated' },
  assetBase: { type: String, default: '' },
  staticAssetBase: { type: String, default: '' },
  localStyles: { type: Object, default: null },
  normalizeUrl: { type: Function, default: url => url },
  disabled: { type: Boolean, default: false },
})

const emit = defineEmits(['select'])

const stillFallback = reactive({})
const motionFailed = reactive({})

function stillUrl(entry) {
  const local = props.localStyles?.[String(entry.index)] || props.localStyles?.[entry.index]
  if (local?.still) return props.normalizeUrl(local.still)
  if (stillFallback[entry.index] && props.staticAssetBase) {
    return `${props.staticAssetBase}style_${entry.index}.webp`
  }
  if (props.assetBase) {
    return props.normalizeUrl(`${props.assetBase}style_${entry.index}.webp`)
  }
  return props.staticAssetBase ? `${props.staticAssetBase}style_${entry.index}.webp` : ''
}

function motionUrl(entry) {
  if (props.variant !== 'animated' || motionFailed[entry.index]) return ''
  const local = props.localStyles?.[String(entry.index)] || props.localStyles?.[entry.index]
  if (local) return local.gif ? props.normalizeUrl(local.gif) : ''
  if (!props.assetBase) return ''
  return props.normalizeUrl(`${props.assetBase}style_${entry.index}_motion.webp`)
}

function onStillError(index) {
  if (!stillFallback[index] && props.staticAssetBase) {
    stillFallback[index] = true
  }
}

function onMotionError(index) {
  motionFailed[index] = true
}
</script>

<template>
  <div class="mcg-gallery" role="list">
    <button
      v-for="entry in styles"
      :key="entry.index"
      type="button"
      role="listitem"
      class="mcg-style-card"
      :class="{ 'mcg-style-card--on': entry.index === selectedIndex }"
      :aria-pressed="entry.index === selectedIndex"
      :disabled="disabled"
      @click="emit('select', entry.index)"
    >
      <div class="mcg-style-media">
        <img
          :src="stillUrl(entry)"
          :alt="entry.name"
          loading="lazy"
          decoding="async"
          @error="onStillError(entry.index)"
        >
        <img
          v-if="motionUrl(entry)"
          :src="motionUrl(entry)"
          alt=""
          aria-hidden="true"
          loading="lazy"
          decoding="async"
          @error="onMotionError(entry.index)"
        >
        <span v-if="entry.index === selectedIndex" class="mcg-flag">使用中</span>
      </div>
      <div class="mcg-style-meta">
        <div class="mcg-style-name">
          <span class="mcg-no">{{ String(entry.index).padStart(2, '0') }}</span>
          <span>{{ entry.name }}</span>
          <span v-if="entry.is_new" class="mcg-new">NEW</span>
        </div>
        <div class="mcg-style-desc">
          {{ variant === 'animated' ? entry.motion : entry.desc }}
        </div>
      </div>
    </button>
  </div>
</template>
