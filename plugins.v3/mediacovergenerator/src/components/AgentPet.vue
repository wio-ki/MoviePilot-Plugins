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

  let canManage = true
  if (sdk?.supports?.('environment') && sdk.environment?.getSnapshot) {
    try {
      const snap = sdk.environment.getSnapshot()
      if (snap) {
        canManage = Boolean(snap.user?.isAdmin ?? snap.permissions?.admin ?? snap.permissions?.manage ?? true)
      }
    } catch {
      canManage = true
    }
  }

  const haptic = (style = 'light') => {
    if (!nativeStage || typeof sdk?.native?.device?.haptic !== 'function') return
    try {
      Promise.resolve(sdk.native.device.haptic(style)).catch(() => {})
    } catch {
      // ignore unsupported haptic
    }
  }

  // App 端 AgentPet 悬浮层暂不提供插件内页跳转，仅在 Web 端暴露跳转入口避免无效点击
  const openWorkshop = (!nativeStage && sdk?.navigation?.push)
    ? async () => {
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

  async function quickAction(action, context = {}) {
    if (action === 'retry_failed') {
      const failedNames = Array.isArray(context.failedLibraries) && context.failedLibraries.length
        ? `（${context.failedLibraries.join('、')}）`
        : ''
      props.agent.open({
        draft: `动态封面工坊最近有封面生成失败的媒体库${failedNames}，请帮我查看原因并重新生成封面`,
      })
      return { success: true, message: '' }
    }
    if (!props.api?.post) {
      return { success: false, message: '宿主接口暂不可用' }
    }
    try {
      if (action === 'generate') {
        const res = await props.api.post(
          `plugin/${encodedId}/generate_now`,
          { library: '', mode: 'update' },
          { feedback: 'silent', signal: requests.signal },
        )
        return { success: res?.success !== false, message: res?.message || '已开始更新封面' }
      }
      if (action === 'stop') {
        const res = await props.api.post(
          `plugin/${encodedId}/stop_task`,
          {},
          { feedback: 'silent', signal: requests.signal },
        )
        return { success: res?.success !== false, message: res?.message || '已发送停止信号' }
      }
      if (action === 'rotate') {
        const res = await props.api.post(
          `plugin/${encodedId}/rotate_styles`,
          {},
          { feedback: 'silent', signal: requests.signal },
        )
        return { success: res?.success !== false, message: res?.message || '已轮换到下一款风格' }
      }
      return { success: false, message: '不支持的快捷操作' }
    } catch (error) {
      return { success: false, message: error?.message || '操作失败，请稍后再试' }
    }
  }

  kada = mountKada({
    container: container.value,
    native: nativeStage,
    canManage,
    haptic,
    storage: props.pet?.storage ?? null,
    anchor: rect => props.pet.setBubbleAnchor(rect),
    setInteracting: active => props.pet.setInteracting?.(active),
    open: options => props.agent.open(options),
    askStylist: () => props.agent.open({
      draft: '帮我查看动态封面工坊当前全部媒体库的风格与设置，并告诉我可以直接让你帮忙做哪些操作',
    }),
    openWorkshop,
    quickAction,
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

  // Web 端若宿主提供 V3 SSE 能力，订阅插件事件实现跨页秒级同步
  if (!nativeStage && sdk?.supports?.('events') && typeof sdk?.events?.subscribe === 'function') {
    try {
      const sub = sdk.events.subscribe({
        path: `plugin/${encodedId}/events`,
        onMessage(msg) {
          if (!msg?.data || document.hidden) return
          try {
            const parsed = JSON.parse(msg.data)
            const eventName = parsed?.event || msg.type || ''
            const payload = parsed && 'payload' in parsed ? parsed.payload : parsed
            if (eventName === 'task_state' && payload && typeof payload === 'object') {
              kada?.onPluginEvent('mcg.task.update', payload)
            } else if (eventName === 'state_changed') {
              kada?.refreshState?.()
            }
          } catch {
            // ignore heartbeat
          }
        },
      })
      if (sub?.close) {
        cleanups.push(() => {
          try { sub.close() } catch { /* ignore */ }
        })
      }
    } catch {
      // ignore unsupported SSE host
    }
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
