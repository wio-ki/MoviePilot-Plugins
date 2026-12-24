<script setup>
import { onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import '../styles/workshop.css'
import WorkshopConfig from './WorkshopConfig.vue'
import WaveLoader from './WaveLoader.vue'
import { usePluginHost } from '../utils/host'
import { scheduleBackground } from '../utils/background'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: null },
  hostSdk: { type: Object, default: null },
  nativeHost: { type: Object, default: null },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})

const emit = defineEmits(['save', 'close', 'switch', 'layout'])

const host = usePluginHost(props)
const configRef = ref(null)
const pageRef = ref(null)
const activeView = ref('config')
const hasVisitedPage = ref(false)
const pageComponent = shallowRef(null)
const pageLoadError = ref('')
let stopWarmup = null
let disposed = false

async function loadPageComponent() {
  pageLoadError.value = ''
  if (pageComponent.value) return
  try {
    const mod = await import('./WorkshopPage.vue')
    if (!disposed) pageComponent.value = mod.default
  } catch (error) {
    if (!disposed) pageLoadError.value = error?.message || '详情页加载失败，请重试'
  }
}

function switchToPage() {
  hasVisitedPage.value = true
  activeView.value = 'page'
  emit('layout', { maxWidth: '78rem' })
  void loadPageComponent()
}

function switchToConfig() {
  activeView.value = 'config'
}

function handleBack() {
  if (activeView.value === 'page') {
    if (pageRef.value?.onBack?.()) return true
    switchToConfig()
    return true
  }
  return configRef.value?.onBack?.() ?? false
}

onMounted(() => {
  stopWarmup = scheduleBackground(() => {
    stopWarmup = null
    if (!disposed && !pageComponent.value) {
      void import('./WorkshopPage.vue').then(mod => {
        if (!disposed) pageComponent.value = mod.default
      }).catch(() => {})
    }
  })
})

onBeforeUnmount(() => {
  disposed = true
  stopWarmup?.()
  stopWarmup = null
})

defineExpose({
  onBack: handleBack,
})
</script>

<template>
  <WorkshopConfig
    v-if="activeView === 'config'"
    ref="configRef"
    :initial-config="hasVisitedPage ? {} : initialConfig"
    :api="api"
    :host-sdk="hostSdk"
    :native-host="nativeHost"
    :plugin-id="pluginId"
    :source-plugin-id="sourcePluginId"
    @save="$emit('save', $event)"
    @close="$emit('close')"
    @dismiss="$emit('close')"
    @switch="switchToPage"
    @layout="$emit('layout', $event)"
  />
  <component
    :is="pageComponent"
    v-else-if="pageComponent"
    ref="pageRef"
    :api="api"
    :host-sdk="hostSdk"
    :native-host="nativeHost"
    :plugin-id="pluginId"
    :source-plugin-id="sourcePluginId"
    show-switch
    show-close
    delegate-settings-switch
    @close="$emit('close')"
    @switch="switchToConfig"
    @layout="$emit('layout', $event)"
  />
  <div
    v-else
    class="mcg-shell mcg-theme-scope"
    :class="{ 'mcg-app-runtime': host.isAppRuntime.value, 'mcg-dark': host.isDark.value }"
  >
    <header class="mcg-topbar" data-native-dialog-header>
      <div class="mcg-brand">
        <VIcon icon="mdi-palette-swatch-outline" :color="host.accentColor" size="22" aria-hidden="true" />
        <div>
          <h1 class="mcg-brand-title">动态封面工坊</h1>
        </div>
      </div>
      <div class="mcg-topbar-actions">
        <button
          v-if="!host.isAppRuntime.value"
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--icon"
          aria-label="关闭"
          title="关闭"
          @click="$emit('close')"
        >
          <VIcon icon="mdi-close" size="18" aria-hidden="true" />
        </button>
      </div>
    </header>
    <div v-if="pageLoadError" role="alert" class="mcg-banner mcg-banner--error">
      <div class="mcg-banner-text">{{ pageLoadError }}</div>
      <div class="mcg-banner-actions">
        <button type="button" class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm" @click="loadPageComponent">重试</button>
      </div>
    </div>
    <WaveLoader v-else label="正在打开详情页" />
  </div>
</template>
