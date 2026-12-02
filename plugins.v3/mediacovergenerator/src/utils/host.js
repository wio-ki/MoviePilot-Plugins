import { computed, inject, onBeforeUnmount, ref } from 'vue'

const MAX_NATIVE_BASE64_BYTES = 15 * 1024 * 1024
const MAX_UPLOAD_FONT_BYTES = 25 * 1024 * 1024
const WIDGET_KEY = 'overview'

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

function base64ToBlob(base64, mimeType = 'application/octet-stream') {
  const clean = String(base64 || '').replace(/^data:[^;]+;base64,/, '')
  const binary = atob(clean)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i)
  return new Blob([bytes], { type: mimeType })
}

function pickLocalBrowserFile(accept) {
  return new Promise(resolve => {
    const input = document.createElement('input')
    input.type = 'file'
    input.accept = accept
    input.style.position = 'fixed'
    input.style.opacity = '0'
    input.style.pointerEvents = 'none'
    let settled = false
    const finish = file => {
      if (settled) return
      settled = true
      input.remove()
      resolve(file || null)
    }
    input.addEventListener('change', () => finish(input.files?.[0] || null), { once: true })
    input.addEventListener('cancel', () => finish(null), { once: true })
    document.body.appendChild(input)
    input.click()
  })
}

export function versionedStaticUrl(base, filename, version) {
  if (!base || !filename) return ''
  const sep = base.endsWith('/') ? '' : '/'
  const v = version ? `?v=${encodeURIComponent(String(version))}` : ''
  return `${base}${sep}${filename}${v}`
}

export function usePluginHost(props) {
  const candidate = props.hostSdk ?? inject('moviepilot:sdk', null)
  const sdk = candidate?.apiVersion == null || candidate.apiVersion === 1 ? candidate : null
  const native = sdk?.native ?? props.nativeHost ?? inject('moviepilot:native', null)
  const toast = sdk?.ui?.toast ?? inject('moviepilot:toast', null)
  const confirmDialog = sdk?.ui?.confirm ?? inject('moviepilot:confirm', null)
  const agentBus = sdk?.agent ?? inject('moviepilot:agent', null)

  const isAppRuntime = computed(() => detectAppRuntime(native))
  const pluginId = computed(() => props.pluginId || sdk?.context?.pluginId || 'MediaCoverGenerator')
  const sourcePluginId = computed(() => props.sourcePluginId || sdk?.context?.sourcePluginId || pluginId.value)
  const sourceSlug = computed(() => String(sourcePluginId.value || 'mediacovergenerator').toLowerCase())

  const platform = ref(isAppRuntime.value ? 'app' : 'web')
  const isAndroid = computed(() => platform.value === 'android')
  const isHarmony = computed(() => platform.value === 'harmonyos')
  const accentColor = 'var(--mp-accent, #2FA97C)'

  const activeControllers = new Set()
  const cleanups = []
  const widgetActionHandlers = new Set()
  let minimized = false
  let keepOutsideApp = false
  let keepAwakeActive = false

  if (isAppRuntime.value && typeof native?.device?.getInfo === 'function') {
    Promise.resolve(native.device.getInfo())
      .then(info => {
        const raw = String(info?.platform || info?.os || info?.system || '').toLowerCase()
        if (raw.includes('harmony') || raw.includes('ohos') || raw.includes('openharmony')) {
          platform.value = 'harmonyos'
        } else if (raw.includes('android')) {
          platform.value = 'android'
        } else if (raw.includes('ios') || raw.includes('iphone') || raw.includes('ipad')) {
          platform.value = 'ios'
        }
      })
      .catch(() => {})
  }

  // 监听原生壳事件：按官方 { event, data } 契约同步悬浮胶囊真实状态 + 桌面小组件按钮回调
  const dispatchWidgetAction = payload => {
    const actionId = payload?.actionId || payload?.data?.actionId || payload?.payload?.actionId || ''
    if (!actionId) return
    for (const fn of widgetActionHandlers) {
      try {
        fn({ actionId, raw: payload })
      } catch {
        // ignore handler failure
      }
    }
  }

  if (typeof native?.onEvent === 'function') {
    try {
      const offNative = native.onEvent(msg => {
        const type = msg?.event || msg?.type || ''
        const data = msg?.data ?? msg?.payload ?? msg
        if (type === 'capsule.state' || type === 'shell.capsule.state') {
          if (typeof data?.minimized === 'boolean') {
            minimized = data.minimized
          }
        } else if (type === 'widget.action') {
          dispatchWidgetAction(data)
        }
      })
      if (typeof offNative === 'function') cleanups.push(offNative)
    } catch {
      // ignore unsupported native.onEvent
    }
  }

  if (typeof native?.widget?.onEvent === 'function') {
    try {
      const offWidget = native.widget.onEvent(msg => {
        const type = msg?.event || msg?.type || 'widget.action'
        if (type === 'widget.action') {
          dispatchWidgetAction(msg?.data ?? msg?.payload ?? msg)
        }
      })
      if (typeof offWidget === 'function') cleanups.push(offWidget)
    } catch {
      // ignore unsupported native.widget.onEvent
    }
  }

  const apiClient = computed(() => props.api ?? sdk?.api ?? null)
  const canSaveConfig = computed(() => typeof apiClient.value?.put === 'function')
  const canMinimize = computed(() => Boolean(sdk?.supports?.('shell.minimize') && sdk?.shell?.minimize))
  const canBack = computed(() => Boolean(sdk?.supports?.('navigation.back') && sdk?.navigation?.onBack))
  const canHaptic = computed(() => Boolean(native?.device?.haptic))
  const canShare = computed(() => typeof native?.device?.share === 'function')
  const canSelectFiles = computed(() => Boolean(sdk?.supports?.('files.select') && sdk?.files?.select))
  const canDesktopWidget = computed(() => Boolean((sdk?.supports?.('native.widget') || native?.widget) && typeof native?.widget?.update === 'function'))
  const canEvents = computed(() => Boolean(sdk?.supports?.('events') && typeof sdk?.events?.subscribe === 'function'))
  const canPreferences = computed(() => Boolean(sdk?.supports?.('preferences') && typeof sdk?.preferences?.get === 'function'))
  const canHeaderButton = computed(() => Boolean(sdk?.supports?.('shell.button') && typeof sdk?.shell?.registerButton === 'function'))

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

  function emitAgent(eventName, data = {}) {
    if (!agentBus || typeof agentBus.emit !== 'function') return false
    try {
      agentBus.emit(eventName, data)
      return true
    } catch {
      return false
    }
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

  function notifyLocal(title, body) {
    if (!isAppRuntime.value || typeof native?.device?.notify !== 'function') return
    try {
      Promise.resolve(native.device.notify({ title, body })).catch(() => {})
    } catch {
      // ignore unsupported notification API
    }
  }

  function setKeepAwake(enabled) {
    const next = Boolean(enabled)
    if (keepAwakeActive === next) return
    keepAwakeActive = next
    if (!isAppRuntime.value || typeof native?.device?.keepAwake !== 'function') return
    try {
      Promise.resolve(native.device.keepAwake(next)).catch(() => {})
    } catch {
      // ignore
    }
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

  function registerWidgetAction(handler) {
    if (typeof handler !== 'function') return () => {}
    widgetActionHandlers.add(handler)
    const off = () => widgetActionHandlers.delete(handler)
    cleanups.push(off)
    return off
  }

  function registerHeaderButton(spec) {
    if (!canHeaderButton.value) return () => {}
    try {
      const off = sdk.shell.registerButton(spec)
      if (typeof off === 'function') {
        cleanups.push(off)
        return off
      }
    } catch {
      // ignore unsupported route context
    }
    return () => {}
  }

  async function getPreference(key, fallback = null) {
    if (!canPreferences.value) return fallback
    try {
      const value = await sdk.preferences.get(key)
      return value ?? fallback
    } catch {
      return fallback
    }
  }

  async function setPreference(key, value) {
    if (!canPreferences.value) return false
    try {
      await sdk.preferences.set(key, value)
      return true
    } catch {
      return false
    }
  }

  function subscribeEvents(onEvent, onStatus) {
    if (!canEvents.value) return null
    try {
      const sub = sdk.events.subscribe({
        path: endpoint('events'),
        onStatus(status) {
          onStatus?.(status)
        },
        onMessage(msg) {
          if (!msg?.data) return
          try {
            const parsed = JSON.parse(msg.data)
            const eventName = parsed?.event || msg.type || 'message'
            const payload = parsed && 'payload' in parsed ? parsed.payload : parsed
            onEvent?.(eventName, payload)
          } catch {
            // ignore malformed heartbeat / non-json frames
          }
        },
      })
      if (sub?.close) {
        cleanups.push(() => {
          try { sub.close() } catch { /* ignore */ }
        })
      }
      return sub
    } catch {
      return null
    }
  }

  function buildCapsulePayload(state, { outsideApp = keepOutsideApp } = {}) {
    const styles = state?.styles || []
    const currentStyle = styles.find(s => s.index === state?.style_index)
    const styleName = currentStyle ? `${String(currentStyle.index).padStart(2, '0')} ${currentStyle.name}` : '动态封面工坊'
    const task = state?.task || {}
    const running = Boolean(task.running)
    const done = Number(task.done || 0)
    const total = Number(task.total || 0)
    const iconUrl = versionedStaticUrl(
      `/api/v1/plugin/file/${sourceSlug.value}/examples`,
      `style_${state?.style_index || 1}.webp`,
      state?.plugin_version,
    )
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
      keepOutsideApp: Boolean(outsideApp && isAndroid.value),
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

  async function minimizeToCapsule(state, { outsideApp } = {}) {
    if (!canMinimize.value) return { minimized: false }
    haptic('light')
    let allowOutside = false
    if (isAndroid.value && outsideApp !== false) {
      try {
        if (typeof native?.device?.checkPermission === 'function') {
          const perm = await native.device.checkPermission('overlay')
          allowOutside = perm?.status === 'granted' || perm?.granted === true
        }
      } catch {
        allowOutside = false
      }
    }
    keepOutsideApp = allowOutside
    try {
      const result = await sdk.shell.minimize(buildCapsulePayload(state, { outsideApp: allowOutside }))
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

  function syncDesktopWidget(state) {
    if (!canDesktopWidget.value || !state) return
    const styles = state.styles || []
    const index = Number(state.style_index || 1)
    const entry = styles.find(s => s.index === index)
    const styleName = entry?.name || `风格 ${index}`
    const variantLabel = state.style_variant === 'static' ? '静态' : '动态'
    const task = state.task || {}
    const running = Boolean(task.running)
    const done = Number(task.done || 0)
    const total = Number(task.total || 0)
    const libs = state.libraries || []
    const ownCount = libs.filter(item => item.own_style).length
    const lockedCount = libs.filter(item => item.override?.locked).length
    const artworkPath = versionedStaticUrl(
      `/api/v1/plugin/file/${sourceSlug.value}/examples`,
      `style_${index}.webp`,
      state.plugin_version,
    )
    const statusText = running
      ? (total > 0 ? `生成中 ${done}/${total}` : '正在生成…')
      : (state.last_run_text ? `上次 ${state.last_run_text}` : (state.enabled ? '已就绪' : '未启用'))
    const statusTone = running ? 'accent' : (state.enabled ? 'success' : 'warning')
    const progressRatio = Number(Math.min(1, Math.max(0.05, total > 0 ? done / total : 0.15)).toFixed(3))

    const actionRow = {
      type: 'row',
      gap: 8,
      align: 'spaceBetween',
      children: [
        { type: 'button', label: '打开工坊', tone: 'secondary', action: { type: 'openPlugin', surface: 'data' } },
        {
          type: 'button',
          label: running ? '停止生成' : '立即生成',
          tone: running ? 'danger' : 'accent',
          action: { type: 'pluginAction', actionId: running ? 'stop' : 'generate' },
        },
      ],
    }

    const headerRow = {
      type: 'row',
      gap: 8,
      align: 'center',
      children: [
        { type: 'image', url: artworkPath, width: 96, height: 54, cornerRadius: 8 },
        {
          type: 'column',
          gap: 3,
          children: [
            { type: 'text', text: `${String(index).padStart(2, '0')} ${styleName} · ${variantLabel}`, size: 'md', weight: 'bold', maxLines: 1 },
            { type: 'text', text: `${libs.length} 个媒体库${ownCount ? ` · ${ownCount} 独享` : ''}`, size: 'sm', tone: 'secondary', maxLines: 1 },
            { type: 'badge', text: statusText, tone: statusTone },
          ],
        },
      ],
    }

    const smallLayout = {
      type: 'column',
      gap: 4,
      children: [
        { type: 'image', url: artworkPath, width: 120, height: 68, cornerRadius: 10 },
        { type: 'text', text: `${String(index).padStart(2, '0')} ${styleName}`, size: 'sm', weight: 'bold', maxLines: 1 },
        { type: 'badge', text: statusText, tone: statusTone },
      ],
    }

    const mediumLayout = {
      type: 'column',
      gap: 6,
      children: [
        headerRow,
        ...(running
          ? [{ type: 'progress', label: task.library ? `正在处理：${task.library}` : '正在生成…', value: progressRatio, valueText: total > 0 ? `${done}/${total}` : '…', tone: 'accent' }]
          : []),
        actionRow,
      ],
    }

    const largeLayout = {
      type: 'column',
      gap: 6,
      children: [
        headerRow,
        {
          type: 'row',
          gap: 8,
          align: 'spaceBetween',
          children: [
            { type: 'metric', label: '媒体库', value: String(libs.length), tone: 'default' },
            { type: 'metric', label: '独享风格', value: String(ownCount), tone: 'accent' },
            { type: 'metric', label: '锁定保护', value: String(lockedCount), tone: 'secondary' },
          ],
        },
        ...(running
          ? [{ type: 'progress', label: task.library ? `正在处理：${task.library}` : '正在生成…', value: progressRatio, valueText: total > 0 ? `${done}/${total}` : '…', tone: 'accent' }]
          : []),
        actionRow,
      ],
    }

    const snapshot = {
      widgetKey: WIDGET_KEY,
      kind: 'custom',
      title: '动态封面工坊',
      subtitle: `${String(index).padStart(2, '0')} ${styleName} · ${variantLabel}`,
      accentHex: '#2FA97C',
      artworkPath,
      updatedAt: Date.now() / 1000,
      metrics: [
        { label: '媒体库', value: String(libs.length), tone: 'default' },
        { label: '独享风格', value: String(ownCount), tone: 'accent' },
        { label: '锁定保护', value: String(lockedCount), tone: 'secondary' },
      ],
      layout: mediumLayout,
      layouts: {
        small: smallLayout,
        medium: mediumLayout,
        large: largeLayout,
      },
    }

    try {
      Promise.resolve(native.widget.update(snapshot)).catch(() => {})
    } catch {
      // ignore unsupported widget bridge
    }
  }

  async function selectHostDirectory({ title = '选择目录' } = {}) {
    if (!canSelectFiles.value) return null
    try {
      const result = await sdk.files.select({ mode: 'directory', title })
      if (!result) return null
      if (typeof result === 'string') return result
      if (typeof result.path === 'string') return result.path
      if (Array.isArray(result.items) && result.items[0]?.path) return result.items[0].path
      if (Array.isArray(result) && result[0]?.path) return result[0].path
      return null
    } catch {
      return null
    }
  }

  async function pickAndUploadMaterial(libraryKey) {
    let blob = null
    let filename = 'material.jpg'

    if (isAppRuntime.value && typeof native?.device?.pickMedia === 'function') {
      try {
        const picked = await native.device.pickMedia({ source: 'library', mediaType: 'image', multiple: false, includeBase64: true })
        if (!picked || picked.cancelled) return null
        const list = Array.isArray(picked.files) ? picked.files : (Array.isArray(picked.items) ? picked.items : [])
        const item = list[0]
        if (!item) return null
        if (item.truncated || (item.sizeBytes && item.sizeBytes > MAX_NATIVE_BASE64_BYTES) || !item.base64) {
          notify('warning', '所选图片超过 15 MB 上限或未读取到内容，请选择体积更小的图片')
          return null
        }
        blob = base64ToBlob(item.base64, item.mimeType || 'image/jpeg')
        filename = item.name || item.fileName || 'material.jpg'
      } catch (error) {
        if (error?.code === 'CANCELLED') return null
        notify('error', error?.message || '选择图片失败')
        return null
      }
    } else {
      const file = await pickLocalBrowserFile('image/jpeg,image/png,image/webp,image/bmp')
      if (!file) return null
      if (file.size > MAX_NATIVE_BASE64_BYTES) {
        notify('warning', '所选图片超过 15 MB 上限')
        return null
      }
      blob = file
      filename = file.name || 'material.jpg'
    }

    if (!blob) return null
    const formData = new FormData()
    formData.append('library', libraryKey)
    formData.append('file', blob, filename)
    const raw = await apiPost('upload_material', formData, { timeout: 45000 })
    const data = unwrapEnvelope(raw)
    haptic('success')
    notify('success', extractEnvelopeMessage(raw) || '自定义素材上传成功')
    return data
  }

  async function pickAndUploadFont(slot = 'zh') {
    let blob = null
    let filename = 'custom.ttf'

    if (isAppRuntime.value && typeof native?.device?.pickFile === 'function') {
      try {
        const picked = await native.device.pickFile({
          accept: ['font/ttf', 'font/otf', 'font/woff', 'font/woff2', 'font/collection', 'application/octet-stream'],
          multiple: false,
          includeBase64: true,
        })
        if (!picked || picked.cancelled) return null
        const list = Array.isArray(picked.files) ? picked.files : (Array.isArray(picked.items) ? picked.items : [])
        const item = list[0]
        if (!item) return null
        if (item.truncated || (item.sizeBytes && item.sizeBytes > MAX_NATIVE_BASE64_BYTES) || !item.base64) {
          notify('warning', 'App 端单次选择字体文件受 15 MB 桥接上限限制，较大字体请在 Web 端上传')
          return null
        }
        blob = base64ToBlob(item.base64, item.mimeType || 'font/ttf')
        filename = item.name || item.fileName || 'custom.ttf'
      } catch (error) {
        if (error?.code === 'CANCELLED') return null
        notify('error', error?.message || '选择字体文件失败')
        return null
      }
    } else {
      const file = await pickLocalBrowserFile('.ttf,.otf,.woff,.woff2,.ttc')
      if (!file) return null
      if (file.size > MAX_UPLOAD_FONT_BYTES) {
        notify('warning', '字体文件超过 25 MB 上限')
        return null
      }
      blob = file
      filename = file.name || 'custom.ttf'
    }

    if (!blob) return null
    const formData = new FormData()
    formData.append('slot', slot === 'en' ? 'en' : 'zh')
    formData.append('file', blob, filename)
    const raw = await apiPost('upload_font', formData, { timeout: 60000 })
    const data = unwrapEnvelope(raw)
    haptic('success')
    notify('success', extractEnvelopeMessage(raw) || '自定义字体上传成功')
    return data
  }

  async function saveCover(item) {
    if (!item?.name) return false
    const apiPath = normalizePluginUrl(
      item.download_api_path || `/api/v1/plugin/${encodeURIComponent(pluginId.value)}/cover_file?file=${encodeURIComponent(item.name)}`,
    )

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

    try {
      const blob = await apiGet('cover_file', {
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
    if (isHarmony.value) {
      // HarmonyOS 宿主 share() 暂不支持图片二进制 base64，给出明确引导并直接保存到相册
      notify('info', '鸿蒙系统暂不支持直接分享图片二进制，已改为保存到系统相册供转发')
      return saveCover(item)
    }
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
    setKeepAwake(false)
    for (const controller of activeControllers) {
      try { controller.abort() } catch { /* ignore */ }
    }
    activeControllers.clear()
    widgetActionHandlers.clear()
    for (const fn of cleanups.splice(0)) {
      try { fn() } catch { /* ignore */ }
    }
  })

  return {
    sdk,
    native,
    platform,
    isAppRuntime,
    isAndroid,
    isHarmony,
    accentColor,
    pluginId,
    sourcePluginId,
    sourceSlug,
    canMinimize,
    canBack,
    canHaptic,
    canShare,
    canSaveConfig,
    canSelectFiles,
    canDesktopWidget,
    canEvents,
    canPreferences,
    canHeaderButton,
    endpoint,
    normalizePluginUrl,
    versionedStaticUrl,
    apiGet,
    apiPost,
    saveConfig,
    emitAgent,
    haptic,
    notify,
    notifyLocal,
    setKeepAwake,
    requestHostConfirm,
    registerBack,
    registerCapsuleAction,
    registerWidgetAction,
    registerHeaderButton,
    getPreference,
    setPreference,
    subscribeEvents,
    minimizeToCapsule,
    updateCapsule,
    syncDesktopWidget,
    selectHostDirectory,
    pickAndUploadMaterial,
    pickAndUploadFont,
    saveCover,
    shareCover,
    openPluginPage,
  }
}
