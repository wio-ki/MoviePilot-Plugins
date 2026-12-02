<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { versionedStaticUrl } from '../utils/host'

const props = defineProps({
  styles: { type: Array, default: () => [] },
  selectedIndex: { type: Number, default: 1 },
  variant: { type: String, default: 'animated' },
  assetBase: { type: String, default: '' },
  staticAssetBase: { type: String, default: '' },
  pluginVersion: { type: String, default: '' },
  localStyles: { type: Object, default: null },
  normalizeUrl: { type: Function, default: url => url },
  disabled: { type: Boolean, default: false },
  prime: { type: Boolean, default: false },
  motionConcurrency: { type: Number, default: 0 },
})

const emit = defineEmits(['select', 'hover', 'ready'])

const stillFallback = reactive({})
const motionLoads = reactive({})
const visible = reactive(new Set())
const seen = reactive(new Set())
const stillReady = reactive({})
const cards = new Map()
const observeViewport = typeof IntersectionObserver === 'function'
const motionPreference = window.matchMedia?.('(prefers-reduced-motion: reduce)')
const reduceMotion = ref(Boolean(motionPreference?.matches))
const playMotion = computed(() => props.variant === 'animated' && !reduceMotion.value)
const priming = ref(props.prime)
let observer = null
let readyTimer = null
let paintFrame = null

function finishOpening() {
  if (!priming.value || paintFrame !== null) return
  clearTimeout(readyTimer)
  paintFrame = requestAnimationFrame(() => {
    paintFrame = requestAnimationFrame(() => {
      paintFrame = null
      priming.value = false
      emit('ready')
    })
  })
}

function isLead(entry) {
  return entry.index === props.styles[0]?.index
}

function onStillLoad(entry, event) {
  stillReady[entry.index] = event.target.getAttribute('src')
  if (isLead(entry) && (!playMotion.value || !motionSources(entry).length || motionLoads[entry.index]?.status === 'failed')) {
    finishOpening()
  }
}

function updateMotionPreference() {
  reduceMotion.value = Boolean(motionPreference?.matches)
}

function setCard(index, element) {
  if (!observeViewport) return
  const previous = cards.get(index)
  if (previous === element) return
  if (previous) observer?.unobserve(previous)
  if (!element) {
    cards.delete(index)
    visible.delete(index)
    return
  }
  cards.set(index, element)
  observer?.observe(element)
}

onMounted(() => {
  motionPreference?.addEventListener?.('change', updateMotionPreference)
  if (priming.value) readyTimer = setTimeout(finishOpening, 12000)
  if (!observeViewport) return
  observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      const index = Number(entry.target.dataset.styleIndex)
      if (cards.get(index) !== entry.target) continue
      if (entry.isIntersecting) {
        seen.add(index)
        visible.add(index)
      } else {
        visible.delete(index)
      }
    }
  })
  for (const element of cards.values()) observer.observe(element)
})

onBeforeUnmount(() => {
  observer?.disconnect()
  clearTimeout(readyTimer)
  if (paintFrame !== null) cancelAnimationFrame(paintFrame)
  motionPreference?.removeEventListener?.('change', updateMotionPreference)
})

watch(() => JSON.stringify([props.localStyles, props.assetBase, props.staticAssetBase, props.pluginVersion]), () => {
  for (const key of Object.keys(stillFallback)) delete stillFallback[key]
  for (const key of Object.keys(stillReady)) delete stillReady[key]
  for (const key of Object.keys(motionLoads)) delete motionLoads[key]
})

function stillUrl(entry) {
  const local = props.localStyles?.[String(entry.index)] || props.localStyles?.[entry.index]
  const fallback = stillFallback[entry.index]
  if (local?.still && !fallback) return props.normalizeUrl(local.still)
  if (props.staticAssetBase && fallback !== 'static') {
    return versionedStaticUrl(props.staticAssetBase, `style_${entry.index}.webp`, props.pluginVersion)
  }
  return props.assetBase ? props.normalizeUrl(`${props.assetBase}style_${entry.index}.webp`) : ''
}

function motionSources(entry) {
  const local = props.localStyles?.[String(entry.index)] || props.localStyles?.[entry.index]
  if (local) return [...new Set([local.motion, local.gif].filter(Boolean).map(props.normalizeUrl).filter(Boolean))]
  const urls = []
  // 优先走宿主带 ?v={plugin_version} 的静态产物路由，命中 1 年 immutable 强缓存；失败时自动降级到 /example
  if (props.staticAssetBase) {
    urls.push(versionedStaticUrl(props.staticAssetBase, `style_${entry.index}_motion.webp`, props.pluginVersion))
  }
  if (props.assetBase) {
    urls.push(props.normalizeUrl(`${props.assetBase}style_${entry.index}_motion.webp`))
  }
  return [...new Set(urls.filter(Boolean))]
}

function fillMotionQueue() {
  if (!playMotion.value) return
  let slots = props.motionConcurrency
    ? props.motionConcurrency - Object.values(motionLoads).filter(load => load.status === 'loading').length
    : Infinity
  const entries = props.styles
  const order = [
    entries[0],
    ...entries.slice(1).filter(entry => visible.has(entry.index)),
    ...entries.slice(1).filter(entry => !visible.has(entry.index)),
  ]
  for (const entry of order) {
    if (!entry || slots <= 0 || motionLoads[entry.index]) continue
    if (!props.motionConcurrency && (!canPlayVisible(entry) || stillReady[entry.index] !== stillUrl(entry))) continue
    const urls = motionSources(entry)
    if (!urls.length) continue
    motionLoads[entry.index] = { urls, src: urls[0], status: 'loading' }
    slots--
  }
}

watch(
  () => [
    playMotion.value,
    props.motionConcurrency,
    priming.value,
    props.selectedIndex,
    ...props.styles.map(entry => [
      entry.index,
      visible.has(entry.index),
      stillReady[entry.index],
      motionLoads[entry.index]?.status,
      ...motionSources(entry),
    ]),
  ],
  fillMotionQueue,
  { immediate: true },
)

function canPlayVisible(entry) {
  return (priming.value && isLead(entry))
    || (observeViewport ? visible.has(entry.index) : entry.index === props.selectedIndex)
}

watch(playMotion, enabled => {
  const first = props.styles[0]
  if (!enabled && first && stillReady[first.index] === stillUrl(first)) finishOpening()
})

function shouldShowStill(entry) {
  return !observeViewport || seen.has(entry.index) || (props.prime && isLead(entry)) || motionLoads[entry.index]?.status === 'failed'
}

function onStillError(index) {
  if (props.localStyles?.[index]?.still && !stillFallback[index]) stillFallback[index] = 'local'
  else if (props.staticAssetBase) stillFallback[index] = 'static'
}

function onMotionLoad(entry, event) {
  const load = motionLoads[entry.index]
  if (load?.src !== event.target.getAttribute('src')) return
  load.status = 'loaded'
  if (isLead(entry)) finishOpening()
}

function onMotionError(entry, event) {
  const load = motionLoads[entry.index]
  if (load?.src !== event.target.getAttribute('src')) return
  const fallback = load.urls[load.urls.indexOf(load.src) + 1]
  if (fallback) load.src = fallback
  else {
    load.status = 'failed'
    if (isLead(entry) && stillReady[entry.index] === stillUrl(entry)) finishOpening()
  }
}
</script>

<template>
  <div
    class="mcg-gallery"
    role="group"
    aria-label="封面风格"
    data-glass-optical-surface
    data-glass-optical-mode="dynamic"
  >
    <button
      v-for="entry in styles"
      :key="entry.index"
      :ref="element => setCard(entry.index, element)"
      :data-style-index="entry.index"
      type="button"
      class="mcg-style-card"
      :class="{ 'mcg-style-card--on': entry.index === selectedIndex }"
      :aria-pressed="entry.index === selectedIndex"
      :disabled="disabled"
      @click="emit('select', entry.index)"
      @mouseenter="emit('hover', entry)"
    >
      <div class="mcg-style-media">
        <img
          v-if="shouldShowStill(entry) && stillUrl(entry)"
          :key="stillUrl(entry)"
          :src="stillUrl(entry)"
          :alt="entry.name"
          width="640"
          height="360"
          :loading="!observeViewport && !isLead(entry) ? 'lazy' : undefined"
          :fetchpriority="isLead(entry) ? 'high' : undefined"
          decoding="async"
          @load="onStillLoad(entry, $event)"
          @error="onStillError(entry.index)"
        >
        <img
          v-if="motionLoads[entry.index] && motionLoads[entry.index].status !== 'failed' && (motionConcurrency || canPlayVisible(entry))"
          v-show="playMotion"
          :key="motionLoads[entry.index].src"
          :src="motionLoads[entry.index].src"
          class="mcg-style-motion"
          :class="{ 'mcg-style-motion--loading': motionLoads[entry.index].status === 'loading' }"
          alt=""
          aria-hidden="true"
          width="320"
          height="180"
          :fetchpriority="isLead(entry) ? 'high' : undefined"
          decoding="async"
          @load="onMotionLoad(entry, $event)"
          @error="onMotionError(entry, $event)"
        >
        <span v-if="entry.index === selectedIndex" class="mcg-flag">使用中</span>
      </div>
      <div class="mcg-style-meta">
        <div class="mcg-style-name mcg-style-title">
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
