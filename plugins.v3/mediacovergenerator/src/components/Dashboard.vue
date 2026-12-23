<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import '../styles/workshop.css'
import { unwrapEnvelope, usePluginHost, versionedStaticUrl } from '../utils/host'

const props = defineProps({
  api: { type: Object, default: null },
  hostSdk: { type: Object, default: null },
  nativeHost: { type: Object, default: null },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
  config: { type: Object, default: () => ({}) },
  allowRefresh: { type: Boolean, default: true },
})

const host = usePluginHost(props)
const state = ref(null)
const loading = ref(false)
const imgFallback = ref(false)
let refreshTimer = null

const currentStyle = computed(() => {
  const index = state.value?.style_index || 1
  return (state.value?.styles || []).find(item => item.index === index) || { index, name: `风格 ${index}` }
})

const previewSrc = computed(() => {
  const index = state.value?.style_index || 1
  if (!state.value) return ''
  if (!imgFallback.value && state.value.static_asset_base) {
    return versionedStaticUrl(state.value.static_asset_base, `style_${index}.webp`, state.value.plugin_version)
  }
  return host.normalizePluginUrl(`${state.value.asset_base}style_${index}.webp`)
})

const running = computed(() => Boolean(state.value?.task?.running))

async function loadStatus() {
  if (document.hidden) return
  if (loading.value || (!props.allowRefresh && state.value)) return
  loading.value = true
  try {
    const raw = await host.apiGet('state', { params: { view: 'dashboard' } })
    const data = unwrapEnvelope(raw)
    if (data && typeof data === 'object') {
      if (data.style_index !== state.value?.style_index) imgFallback.value = false
      state.value = data
      host.syncDesktopWidget(data)
    }
  } catch {
    // keep previous state on transient network glitch
  } finally {
    loading.value = false
  }
}

function startTimer() {
  if (refreshTimer) return
  refreshTimer = window.setInterval(loadStatus, 20000)
}

function stopTimer() {
  if (!refreshTimer) return
  window.clearInterval(refreshTimer)
  refreshTimer = null
}

function onVisibilityChange() {
  if (document.hidden) {
    stopTimer()
  } else {
    void loadStatus()
    startTimer()
  }
}

watch(
  () => props.allowRefresh,
  enabled => {
    if (enabled && !document.hidden) void loadStatus()
  },
)

onMounted(() => {
  void loadStatus()
  if (!document.hidden) startTimer()
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onBeforeUnmount(() => {
  stopTimer()
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<template>
  <div class="mcg-dash mcg-theme-scope" :class="{ 'mcg-dark': host.isDark.value }" @click="host.openPluginPage()">
    <img
      v-if="previewSrc"
      class="mcg-dash-art"
      :src="previewSrc"
      :alt="currentStyle.name"
      @error="imgFallback = true"
    >
    <div class="mcg-dash-body">
      <div class="mcg-dash-title">
        {{ String(currentStyle.index).padStart(2, '0') }} {{ currentStyle.name }} · {{ state?.style_variant === 'static' ? '静态' : '动态' }}
      </div>
      <div class="mcg-dash-line">
        {{ (state?.libraries || []).length }} 个媒体库
      </div>
      <div v-if="running" class="mcg-dash-line">
        正在生成 {{ state?.task?.done || 0 }}/{{ state?.task?.total || 0 }}
      </div>
      <div v-else-if="state?.last_run_text" class="mcg-dash-line">
        上次更新 {{ state.last_run_text }}
      </div>
      <div v-else class="mcg-dash-line">
        {{ state?.enabled ? '已就绪' : '未启用' }}
      </div>
      <VProgressLinear
        v-if="loading || running"
        :indeterminate="!state?.task?.total"
        :model-value="state?.task?.total ? Math.round((state.task.done * 100) / state.task.total) : 0"
        :color="host.accentColor"
        height="3"
        rounded
        class="mt-1"
      />
    </div>
  </div>
</template>
