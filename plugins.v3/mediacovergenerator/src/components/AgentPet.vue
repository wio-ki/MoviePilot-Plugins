<script setup>
import { inject, onBeforeUnmount, onMounted, ref } from 'vue'
import mountKada from 'virtual:kada-engine'
import { scheduleBackground } from '../utils/background'
import { getNativeWorkshopLoaders } from '../utils/nativeWarmup'

const props = defineProps({
  agent: { type: Object, required: true },
  pet: { type: Object, required: true },
  api: { type: Object, default: null },
  hostSdk: { type: Object, default: null },
  pluginId: { type: String, required: true },
})

const injectedSdk = inject('moviepilot:sdk', null)
const container = ref(null)
const cleanups = []
const requests = new AbortController()
let kada = null
let warmupFrame = 0
let stopWarmup = null

function warmWorkshop(nativeStage) {
  const connection = navigator.connection
  if (connection?.saveData || /^(slow-)?2g$/.test(connection?.effectiveType || '')) return
  const entries = nativeStage
    ? [async () => {
      const loaders = await getNativeWorkshopLoaders(props.api, props.pluginId, import.meta.url, requests.signal)
      if (!requests.signal.aborted) entries.push(...loaders)
    }]
    : [() => import('./WorkshopConfig.vue'), () => import('./WorkshopPage.vue')]
  const loadNext = () => {
    if (requests.signal.aborted) return
    if (!entries.length) return
    if (document.hidden) {
      document.addEventListener('visibilitychange', loadNext, { once: true, signal: requests.signal })
      return
    }
    stopWarmup = scheduleBackground(() => {
      stopWarmup = null
      if (document.hidden) return loadNext()
      void entries.shift()().catch(() => {}).finally(loadNext)
    })
  }
  warmupFrame = requestAnimationFrame(() => {
    warmupFrame = requestAnimationFrame(loadNext)
  })
}

onMounted(() => {
  const sdk = props.hostSdk ?? injectedSdk
  const nativeStage = Boolean(sdk?.native?.device) || window.location.protocol === 'mp-plugin:' ||
    window.location.hostname === 'plugin-shell.moviepilot.local'
  const openWorkshop = !nativeStage && sdk?.navigation?.push
    ? async () => {
      const path = `/plugin-app/${encodeURIComponent(props.pluginId)}/main`
      if (window.location.hash.slice(1).split('?')[0] === path) return true
      try {
        return (await sdk.navigation.push({ path }))?.success === true
      } catch {
        return false
      }
    }
    : null
  kada = mountKada(false, {
    container: container.value,
    native: nativeStage,
    anchor: rect => props.pet.setBubbleAnchor(rect),
    open: () => props.agent.open(),
    openWorkshop,
    async loadState() {
      if (!props.api?.get) return null
      const result = await props.api.get(`plugin/${encodeURIComponent(props.pluginId)}/agent_pet_state`, {
        feedback: 'silent', signal: requests.signal,
      })
      return result?.success === false ? null : (result?.data ?? result)
    },
  })
  cleanups.push(props.agent.subscribe(state => kada?.setAgentState(state)))
  cleanups.push(props.agent.on('agent.done', () => {
    if (props.agent.getState().panelOpen) return
    kada?.dev.face('happy', 1500)
    kada?.dev.clap()
  }))
  warmWorkshop(nativeStage)
})

onBeforeUnmount(() => {
  for (const stop of cleanups) stop()
  requests.abort()
  cancelAnimationFrame(warmupFrame)
  stopWarmup?.()
  kada?.destroy()
})
</script>

<template>
  <div ref="container" class="mcg-kada-stage" />
</template>

<style scoped>
.mcg-kada-stage {
  position: fixed;
  inset: 0;
  pointer-events: none;
}
</style>
