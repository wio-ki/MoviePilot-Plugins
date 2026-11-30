import { computed, inject, onBeforeUnmount } from 'vue'

const MAX_NATIVE_BASE64_BYTES = 15 * 1024 * 1024

function detectAppRuntime(native) {
  if (native?.device) return true
  if (typeof window === 'undefined') return false
  try {
    const protocol = window.location?.protocol || ''
    const host = window.location?.hostname || ''
    return protocol === 'mp-plugin:' || host === 'plugin-shell.moviepilot.local'
  } catch {
    return false
  }
}

export function unwrapEnvelope(payload) {
  if (payload && typeof payload === 'object' && 'success' in payload) {
    if (payload.success === false) {
      throw new Error(payload.message || '操作失败')
    }
    if ('data' in payload && payload.data !== undefined) {
      return payload.data
    }
  }
  return payload
}

export function extractEnvelopeMessage(payload) {
  if (payload && typeof payload === 'object' && typeof payload.message === 'string') {
    return payload.message.trim()
  }
  return ''
}

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer)
  const chunkSize = 0x8000
  let binary = ''
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const chunk = bytes.subarray(i, Math.min(i + chunkSize, bytes.length))
    binary += String.fromCharCode(...chunk)
  }
  return btoa(binary)
}

export function usePluginHost(props) {
  const candidate = props.hostSdk ?? inject('moviepilot:sdk', null)
  const sdk = candidate?.apiVersion == null || candidate.apiVersion === 1 ? candidate : null
  const native = sdk?.native ?? props.nativeHost ?? inject('moviepilot:native', null)
  const toast = sdk?.ui?.toast ?? inject('moviepilot:toast', null)
  const confirmDialog = sdk?.ui?.confirm ?? inject('moviepilot:confirm', null)

  const isAppRuntime = computed(() => detectAppRuntime(native))
  const pluginId = computed(() => props.pluginId || sdk?.context?.pluginId || 'MediaCoverGenerator')
  const sourcePluginId = computed(() => props.sourcePluginId || sdk?.context?.sourcePluginId || pluginId.value)
  const sourceSlug = computed(() => String(sourcePluginId.value || 'mediacovergenerator').toLowerCase())

  const activeControllers = new Set()
  const cleanups = []
  let minimized = false

  const apiClient = computed(() => props.api ?? sdk?.api ?? null)
  const canSaveConfig = computed(() => typeof apiClient.value?.put === 'function')

  const canMinimize = computed(() => Boolean(sdk?.supports?.('shell.minimize') && sdk?.shell?.minimize))
  const canBack = computed(() => Boolean(sdk?.supports?.('navigation.back') && sdk?.navigation?.onBack))
  const canHaptic = computed(() => Boolean(native?.device?.haptic))
  const canShare = computed(() => typeof native?.device?.share === 'function')

  function endpoint(path) {
    const clean = String(path || '').replace(/^\/+/, '')
    return `plugin/${encodeURIComponent(pluginId.value)}/${clean}`
  }

  function normalizePluginUrl(url) {
    if (!url || typeof url !== 'string') return ''
    if (url.startsWith('/api/v1/plugin/file/')) return url
    const match = url.match(/^(\/api\/v1\/plugin\/)([^/?#]+)(.*)$/)
    if (!match) return url
    let owner
    try { owner = decodeURIComponent(match[2]) } catch { return '' }
    if (owner.toLowerCase() !== sourceSlug.value && owner !== pluginId.value) return url
    const targetId = encodeURIComponent(pluginId.value)
    return `${match[1]}${targetId}${match[3]}`
  }

  function trackedController() {
    const controller = new AbortController()
    activeControllers.add(controller)
    return controller
  }

  function releaseController(controller) {
    activeControllers.delete(controller)
  }

  async function request(run, { timeout = 20000, signal, ...options } = {}) {
    const controller = trackedController()
    const abort = () => controller.abort()
    if (signal?.aborted) abort()
    else signal?.addEventListener('abort', abort, { once: true })
    try {
      if (controller.signal.aborted) throw new DOMException('请求已取消', 'AbortError')
      const result = await run({ timeout, feedback: 'silent', ...options, signal: controller.signal })
      if (controller.signal.aborted) throw new DOMException('请求已取消', 'AbortError')
      return result
    } finally {
      signal?.removeEventListener('abort', abort)
      releaseController(controller)
    }
  }

  async function apiGet(path, options) {
    const api = apiClient.value
    if (typeof api?.get !== 'function') throw new Error('宿主 API 不可用')
    return request(config => api.get(endpoint(path), config), options)
  }

  async function apiPost(path, data = {}, options = {}) {
    const api = apiClient.value
    if (typeof api?.post !== 'function') throw new Error('宿主 API 不可用')
    return request(config => api.post(endpoint(path), data, config), { timeout: 30000, ...options })
  }

  async function saveConfig(config) {
    const api = apiClient.value
    if (!canSaveConfig.value) throw new Error('宿主不支持保存插件设置')
    return request(options => api.put(`plugin/${encodeURIComponent(pluginId.value)}`, config, options))
  }

  function haptic(style = 'light') {
    if (!canHaptic.value) return
    try {
      Promise.resolve(native.device.haptic(style)).catch(() => {})
    } catch {
      // ignore unsupported platform haptic
    }
  }

  function notify(level, message) {
    if (!message) return false
    const safeLevel = ['success', 'info', 'warning', 'error'].includes(level) ? level : 'info'
    if (typeof toast?.[safeLevel] === 'function') {
      toast[safeLevel](message)
      return true
    }
    return false
  }

  async function requestHostConfirm(options) {
    if (typeof confirmDialog !== 'function') return null
    try {
      const confirmed = await confirmDialog({
        type: options.type || 'warn',
        title: options.title || '请确认操作',
        content: options.content || '',
        confirmText: options.confirmText || '确认',
        cancelText: options.cancelText || '取消',
      })
      return Boolean(confirmed)
    } catch {
      return null
    }
  }

  function registerBack(handler) {
    if (!canBack.value) return () => {}
    const off = sdk.navigation.onBack(handler)
    if (typeof off === 'function') {
      cleanups.push(off)
      return off
    }
    return () => {}
  }

  function registerCapsuleAction(handler) {
    if (!sdk?.shell?.onCapsuleAction) return () => {}
    const off = sdk.shell.onCapsuleAction(handler)
    if (typeof off === 'function') {
      cleanups.push(off)
      return off
    }
    return () => {}
  }

  function buildCapsulePayload(state) {
    const styles = state?.styles || []
    const currentStyle = styles.find(s => s.index === state?.style_index)
    const styleName = currentStyle ? `${String(currentStyle.index).padStart(2, '0')} ${currentStyle.name}` : '动态封面工坊'
    const task = state?.task || {}
    const running = Boolean(task.running)
    const done = Number(task.done || 0)
    const total = Number(task.total || 0)
    const iconUrl = `/api/v1/plugin/file/${sourceSlug.value}/examples/style_${state?.style_index || 1}.webp`
    const statusText = running
      ? (total > 0 ? `生成中 ${done}/${total}` : '正在生成…')
      : (state?.last_run_text ? `上次 ${state.last_run_text}` : '待命')

    return {
      mode: 'mini',
      title: '动态封面工坊',
      subtitle: running ? (task.library ? `处理：${task.library}` : statusText) : styleName,
      capsuleTitle: '封面工坊',
      capsuleArtist: running ? (total > 0 ? `${done}/${total}` : '生成中') : (currentStyle?.name || '待命'),
      statusText,
      iconUrl,
      isPlaying: running,
      keepOutsideApp: false,
      actions: running
        ? [
            { id: 'refresh', label: '刷新', icon: 'mdi-refresh' },
            { id: 'stop', label: '停止', icon: 'mdi-stop', destructive: true },
          ]
        : [
            { id: 'generate', label: '生成', icon: 'mdi-play', active: true },
            { id: 'refresh', label: '刷新', icon: 'mdi-refresh' },
          ],
    }
  }

  async function minimizeToCapsule(state) {
    if (!canMinimize.value) return { minimized: false }
    haptic('light')
    try {
      const result = await sdk.shell.minimize(buildCapsulePayload(state))
      minimized = Boolean(result?.minimized)
      if (!minimized) {
        notify('info', '当前容器暂未进入最小化胶囊模式')
      }
      return result || { minimized: false }
    } catch (error) {
      notify('error', error?.message || '最小化失败')
      return { minimized: false }
    }
  }

  function updateCapsule(state) {
    if (!minimized || !canMinimize.value || !sdk?.shell?.updateCapsule) return
    try {
      Promise.resolve(sdk.shell.updateCapsule(buildCapsulePayload(state))).catch(() => {})
    } catch {
      // ignore when not minimized
    }
  }

  async function saveCover(item) {
    if (!item?.name) return false
    const apiPath = normalizePluginUrl(item.download_api_path || `/api/v1/plugin/${encodeURIComponent(pluginId.value)}/cover_file?file=${encodeURIComponent(item.name)}`)

    if (isAppRuntime.value && native?.device?.saveMedia) {
      try {
        const res = await native.device.saveMedia({
          apiPath,
          mimeType: item.mime_type || 'image/jpeg',
          fileName: item.name,
        })
        if (res?.saved) {
          haptic('success')
          notify('success', '已保存到系统相册')
          return true
        }
        notify('warning', '未完成保存，请检查相册权限或重试')
        return false
      } catch (error) {
        haptic('error')
        notify('error', error?.message || '保存到相册失败')
        return false
      }
    }

    // Web 端浏览器下载降级
    try {
      const blob = await apiGet(`cover_file`, {
        params: { file: item.name },
        responseType: 'blob',
        timeout: 30000,
      })
      if (blob instanceof Blob) {
        const blobUrl = URL.createObjectURL(blob)
        const link = document.createElement('a')
        link.href = blobUrl
        link.download = item.name
        document.body.appendChild(link)
        link.click()
        link.remove()
        window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1500)
        notify('success', '封面已开始下载')
        return true
      }
    } catch (error) {
      if (error?.code === 'ABORTED' || error?.name === 'AbortError') return false
      // fallback below
    }

    if (item.raw_url) {
      window.open(normalizePluginUrl(item.raw_url), '_blank', 'noopener')
      return true
    }
    notify('error', '无法下载该封面文件')
    return false
  }

  async function shareCover(item) {
    if (!item?.name || !native?.device?.share) return false
    try {
      const buffer = await apiGet('cover_file', {
        params: { file: item.name },
        responseType: 'arraybuffer',
        timeout: 30000,
      })
      if (!(buffer instanceof ArrayBuffer) || buffer.byteLength === 0) {
        notify('error', '无法读取封面文件数据')
        return false
      }
      if (buffer.byteLength > MAX_NATIVE_BASE64_BYTES) {
        notify('warning', '封面文件超过 15 MB 分享上限，请先保存到相册')
        return false
      }
      const base64 = arrayBufferToBase64(buffer)
      await native.device.share({
        title: item.title || item.name,
        text: `${item.title || '媒体库封面'} · 动态封面工坊`,
        base64,
        mimeType: item.mime_type || 'image/jpeg',
        fileName: item.name,
      })
      haptic('light')
      return true
    } catch (error) {
      if (error?.code === 'ABORTED' || error?.name === 'AbortError') return false
      notify('error', error?.message || '分享失败')
      return false
    }
  }

  async function openPluginPage() {
    if (sdk?.navigation?.push) {
      try {
        await sdk.navigation.push({ path: `plugin/${encodeURIComponent(pluginId.value)}`, query: { surface: 'data' } })
        return true
      } catch {
        return false
      }
    }
    return false
  }

  onBeforeUnmount(() => {
    for (const controller of activeControllers) {
      try {
        controller.abort()
      } catch {
        // ignore
      }
    }
    activeControllers.clear()
    for (const fn of cleanups.splice(0)) {
      try {
        fn()
      } catch {
        // ignore
      }
    }
  })

  return {
    sdk,
    native,
    isAppRuntime,
    pluginId,
    sourcePluginId,
    sourceSlug,
    canMinimize,
    canBack,
    canHaptic,
    canShare,
    canSaveConfig,
    endpoint,
    normalizePluginUrl,
    apiGet,
    apiPost,
    saveConfig,
    haptic,
    notify,
    requestHostConfirm,
    registerBack,
    registerCapsuleAction,
    minimizeToCapsule,
    updateCapsule,
    saveCover,
    shareCover,
    openPluginPage,
  }
}
