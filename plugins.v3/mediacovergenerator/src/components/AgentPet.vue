<script setup>
import { inject, onBeforeUnmount, onMounted, ref } from 'vue'
import mountKada from 'virtual:kada-engine'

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
})

onBeforeUnmount(() => {
  for (const stop of cleanups) stop()
  requests.abort()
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
