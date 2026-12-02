<script setup>
import { inject, onBeforeUnmount, onMounted, ref } from 'vue'
import mountKada from '../pet/kadaEngine'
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
    if (requests.signal.aborted || !entries.length) return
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
  const nativeStage = Boolean(sdk?.native?.device)
    || window.location.protocol === 'mp-plugin:'
    || window.location.hostname === 'plugin-shell.moviepilot.local'

  const encodedId = encodeURIComponent(props.pluginId)
  let latestPageVisible = true
  const openWorkshop = sdk?.navigation?.push
    ? async () => {
      if (nativeStage) {
        // 先尝试官方标准路由（前向兼容未来已接通 onOpenRoute 的 App 宿主）
        const targets = [
          { path: `plugin/${encodedId}`, query: { surface: 'data' } },
          { path: `/plugin/${encodedId}`, query: { surface: 'data' } },
        ]
        for (const target of targets) {
          try {
            const res = await sdk.navigation.push(target)
            if (res?.success === true || res?.opened === true) break
          } catch {
            // 尝试下一个候选路由
          }
        }
        // App 当前版本 AgentPet 悬浮层宿主未绑定 onOpenRoute，等待短窗验证是否已实际跳转离开
        await new Promise(resolve => window.setTimeout(resolve, 360))
        if (requests.signal.aborted || document.hidden || !latestPageVisible) return true
        return 'native-fallback'
      }
      const target = { path: `/plugin-app/${encodedId}/main` }
      const currentHash = window.location.hash.slice(1).split('?')[0]
      if (currentHash === target.path) return true
      try {
        const res = await sdk.navigation.push(target)
        if (res?.success === true) return true
      } catch {
        // 忽略并交由调用方提示
      }
      return false
    }
    : null

  kada = mountKada({
    container: container.value,
    native: nativeStage,
    storage: props.pet?.storage ?? null,
    anchor: rect => props.pet.setBubbleAnchor(rect),
    setInteracting: active => props.pet.setInteracting?.(active),
    open: options => props.agent.open(options),
    askStylist: () => props.agent.open({
      draft: '帮我查看动态封面工坊当前全部媒体库的风格与设置，并告诉我可以直接让你帮忙做哪些操作',
    }),
    openWorkshop,
    async loadState() {
      if (!props.api?.get) return null
      const result = await props.api.get(`plugin/${encodedId}/agent_pet_state`, {
        feedback: 'silent',
        signal: requests.signal,
      })
      return result?.success === false ? null : (result?.data ?? result)
    },
  })

  cleanups.push(props.agent.subscribe(state => {
    if (state && typeof state.pageVisible === 'boolean') {
      latestPageVisible = state.pageVisible
    }
    kada?.setAgentState(state)
  }))

  const agentEvents = [
    ['agent.tool.start', 'tool.start'],
    ['agent.tool.end', 'tool.end'],
    ['agent.awaiting', 'awaiting'],
    ['agent.done', 'done'],
    ['agent.error', 'error'],
  ]
  for (const [busEvent, shortName] of agentEvents) {
    cleanups.push(props.agent.on(busEvent, ev => kada?.onAgentEvent(shortName, ev)))
  }

  const pluginEvents = [
    'mcg.style.pick',
    'mcg.style.hover',
    'mcg.task.update',
    'mcg.config.saved',
    'mcg.library.select',
    'mcg.cover.applied',
  ]
  for (const eventName of pluginEvents) {
    cleanups.push(props.agent.on(eventName, ev => kada?.onPluginEvent(eventName, ev?.data ?? ev)))
  }

  warmWorkshop(nativeStage)
})

onBeforeUnmount(() => {
  for (const stop of cleanups) {
    try {
      stop?.()
    } catch {
      // ignore cleanup error
    }
  }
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
