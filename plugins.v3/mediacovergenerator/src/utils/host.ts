import { computed, inject, onBeforeUnmount, ref } from 'vue'
import {
  isPluginHostSDK,
  PLUGIN_HOST_KEYS,
  PLUGIN_HOST_SDK_KEY,
  type PluginEnvironmentSnapshot,
  type PluginFileItem,
  type PluginHostProps,
  type PluginHostSDK,
  type PluginNativeHostServices,
  type PluginRequestOptions,
} from '../sdk/moviepilot/v1'

const MAX_NATIVE_BASE64_BYTES = 15 * 1024 * 1024
const WIDGET_KEY = 'overview'

// 插件自持锁定色值通道（严禁回流读取宿主 --mp-accent，避免 MoviePilot 更新或 App 系统色劫持插件配色）
export const MCG_ACCENT_COLOR = 'var(--mcg-accent, #2A8F6B)'
export const MCG_SWITCH_COLOR = 'var(--mcg-switch, #5E6D55)'
export const MCG_BAD_COLOR = 'var(--mcg-bad, #D9604A)'

function parseRgbTriplet(raw: string | null | undefined): [number, number, number] | null {
  const s = String(raw || '').trim()
  if (!s) return null
  const rgbFunc = s.match(/^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+))?/)
  if (rgbFunc) {
    if (rgbFunc[4] !== undefined && Number(rgbFunc[4]) <= 0.5) return null
    return [Number(rgbFunc[1]), Number(rgbFunc[2]), Number(rgbFunc[3])]
  }
  const bare = s.match(/^([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)$/)
  if (bare) return [Number(bare[1]), Number(bare[2]), Number(bare[3])]
  const hex = s.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i)
  if (hex) {
    const h = hex[1]
    if (h.length === 3) {
      return [parseInt(h[0] + h[0], 16), parseInt(h[1] + h[1], 16), parseInt(h[2] + h[2], 16)]
    }
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]
  }
  return null
}

function relativeLuma(rgb: [number, number, number]): number {
  return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255
}

function detectAppRuntime(native: PluginNativeHostServices | null | undefined): boolean {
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

export function unwrapEnvelope<T = any>(payload: any): T {
  if (payload && typeof payload === 'object' && 'success' in payload) {
    if (payload.success === false) {
      throw new Error(payload.message || '操作失败')
    }
    if ('data' in payload && payload.data !== undefined) {
      return payload.data as T
    }
  }
  return payload as T
}

export function extractEnvelopeMessage(payload: any): string {
  if (payload && typeof payload === 'object' && typeof payload.message === 'string') {
    return payload.message.trim()
  }
  return ''
}

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer)
  const chunkSize = 0x8000
  let binary = ''
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const chunk = bytes.subarray(i, Math.min(i + chunkSize, bytes.length))
    binary += String.fromCharCode(...chunk)
  }
  return btoa(binary)
}

function base64ToBlob(base64: string, mimeType = 'application/octet-stream'): Blob {
  const clean = String(base64 || '').replace(/^data:[^;]+;base64,/, '')
  const binary = atob(clean)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i)
  return new Blob([bytes], { type: mimeType })
}

function base64ToUtf8(base64: string): string {
  const clean = String(base64 || '').replace(/^data:[^;]+;base64,/, '')
  const binary = atob(clean)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i)
  return new TextDecoder('utf-8').decode(bytes)
}

function utf8ToBase64(text: string): string {
  const bytes = new TextEncoder().encode(text)
  return arrayBufferToBase64(bytes.buffer)
}

function describePickerError(error: any, fallback: string): string {
  const code = String(error?.code || '').toUpperCase()
  if (code === 'PICKER_BUSY') return '已有文件选择窗口打开，请稍候再试'
  if (code === 'PICKER_INTERRUPTED') return ''
  if (code === 'PICKER_FAILED') return '无法打开系统文件选择器，请稍后重试'
  if (code === 'FILE_TOO_LARGE') return '所选文件超过 App 桥接读取上限，请在 Web 端上传'
  if (code === 'TYPE_MISMATCH') return '所选文件类型不符合要求，请重新选择'
  if (code === 'UNSUPPORTED_PARAMETER') return '当前系统选择器不支持该文件过滤条件，请重试'
  if (code === 'PERMISSION_DENIED') return '缺少访问权限，请在系统设置中授权后重试'
  if (code === 'READ_FAILED') return '读取所选文件失败，请重试'
  if (code === 'NOTIFY_LIMIT_REACHED') return '系统本地通知额度已满，请稍后再试'
  return error?.message || fallback
}

function pickLocalBrowserFile(accept: string): Promise<File | null> {
  return new Promise(resolve => {
    const input = document.createElement('input')
    input.type = 'file'
    input.accept = accept
    input.style.position = 'fixed'
    input.style.opacity = '0'
    input.style.pointerEvents = 'none'
    let settled = false
    const finish = (file: File | null) => {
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

export interface FileBrowserRequest {
  open: boolean
  kind: 'directory' | 'file'
  scope: 'font' | 'material' | 'storage'
  title: string
  initialPath: string
  selectedPath: string
  libraryName: string
}

export function versionedStaticUrl(base: string | undefined, filename: string | undefined, version?: string | number): string {
  if (!base || !filename) return ''
  const sep = base.endsWith('/') ? '' : '/'
  const v = version ? `?v=${encodeURIComponent(String(version))}` : ''
  return `${base}${sep}${filename}${v}`
}

export function usePluginHost(props: PluginHostProps) {
  const candidate = props.hostSdk ?? inject<unknown>(PLUGIN_HOST_SDK_KEY, null)
  const sdk: PluginHostSDK | null = isPluginHostSDK(candidate)
    ? candidate
    : (candidate && typeof candidate === 'object' && (candidate as any).apiVersion == null ? (candidate as PluginHostSDK) : null)

  const native = (sdk?.native ?? props.nativeHost ?? inject<PluginNativeHostServices | null>(PLUGIN_HOST_KEYS.native, null)) as PluginNativeHostServices | null
  const toast = sdk?.ui?.toast ?? inject<any>(PLUGIN_HOST_KEYS.toast, null)
  const confirmDialog = sdk?.ui?.confirm ?? inject<any>(PLUGIN_HOST_KEYS.confirm, null)
  const agentBus = sdk?.agent ?? inject<any>(PLUGIN_HOST_KEYS.agent, null)

  const isAppRuntime = computed(() => detectAppRuntime(native))
  const pluginId = computed(() => props.pluginId || sdk?.context?.pluginId || 'MediaCoverGenerator')
  const sourcePluginId = computed(() => props.sourcePluginId || sdk?.context?.sourcePluginId || pluginId.value)
  const sourceSlug = computed(() => String(sourcePluginId.value || 'mediacovergenerator').toLowerCase())

  const platform = ref<'web' | 'app' | 'ios' | 'android' | 'harmonyos'>(isAppRuntime.value ? 'app' : 'web')
  const deviceCapabilities = ref<Set<string>>(new Set())
  const isAndroid = computed(() => platform.value === 'android')
  const isHarmony = computed(() => platform.value === 'harmonyos')
  const accentColor = MCG_ACCENT_COLOR
  const badColor = MCG_BAD_COLOR

  // V3 Environment 订阅（主题、语言、网络状态与权限快照）
  const envSnapshot = ref<PluginEnvironmentSnapshot | null>(null)
  const isDark = ref(false)
  // Web 与 App 双端统一 VSelect 下拉菜单视觉主题（浅色偏黑深墨绿 + 淡灰底，深色素白 + 柔和灰底）
  // 保留 v-select__content 类名以免覆盖 Vuetify 自身下拉定位与滚动样式，并附带 mcg-theme-scope 隔离全部后代变量
  const selectMenuProps = computed(() => ({
    contentClass: isDark.value
      ? 'v-select__content mcg-theme-scope mcg-dark mcg-select-menu mcg-select-menu--dark'
      : 'v-select__content mcg-theme-scope mcg-select-menu',
  }))
  const selectListProps = computed(() => ({
    class: isDark.value ? 'mcg-select-list mcg-select-list--dark' : 'mcg-select-list',
    // 强制下拉列表走 primary 主题通道并由 .mcg-select-list * 统一覆写 --v-theme-primary，
    // 彻底杜绝 Web 宿主紫色或 App 端蓝色劫持下拉选中色
    color: 'primary',
  }))
  // 供 VDialog（如原图 Lightbox、内置确认框）在 teleport 到 .v-overlay-container 时继续保持主题变量防火墙
  const dialogContentClass = computed(() => (
    isDark.value ? 'mcg-dialog mcg-theme-scope mcg-dark' : 'mcg-dialog mcg-theme-scope'
  ))
  const locale = computed(() => envSnapshot.value?.locale || (typeof navigator !== 'undefined' ? navigator.language : 'zh-CN'))
  const isOnline = computed(() => (envSnapshot.value ? Boolean(envSnapshot.value.online) : (typeof navigator === 'undefined' ? true : navigator.onLine !== false)))
  const isAdmin = computed(() => {
    if (!envSnapshot.value) return true
    if (typeof envSnapshot.value.user?.isAdmin === 'boolean') return envSnapshot.value.user.isAdmin
    if (typeof envSnapshot.value.permissions?.admin === 'boolean') return envSnapshot.value.permissions.admin
    return true
  })
  const canManage = computed(() => {
    if (!envSnapshot.value) return true
    if (isAdmin.value) return true
    return Boolean(envSnapshot.value.permissions?.manage)
  })

  const activeControllers = new Set<AbortController>()
  const cleanups: Array<() => void> = []
  const widgetActionHandlers = new Set<(ev: { actionId: string; raw: unknown }) => void>()
  let minimized = false
  let keepOutsideApp = false
  let keepAwakeActive = false

  function detectThemeDark(): boolean {
    // 1. 优先信任 MoviePilot V3 官方 Environment SDK 契约
    const snapTheme = envSnapshot.value?.theme
    if (snapTheme === 'dark') return true
    if (snapTheme === 'light') return false

    if (typeof document !== 'undefined') {
      const rootEl = document.documentElement
      const appEl = document.querySelector('.v-application')
      // 2. 兼容 MP V3.3+ glass/plain 及各类宿主属性标识
      for (const attr of ['data-glass-color-scheme', 'data-color-scheme', 'data-theme']) {
        const val = String(rootEl.getAttribute(attr) || document.body?.getAttribute(attr) || '').toLowerCase()
        if (val === 'dark') return true
        if (val === 'light') return false
      }
      if (appEl?.classList.contains('v-theme--dark')) return true
      if (appEl?.classList.contains('v-theme--light')) return false
      if (rootEl.classList.contains('dark')) return true

      if (typeof window !== 'undefined') {
        const probeEl = appEl || document.body || rootEl
        const csProbe = window.getComputedStyle(probeEl)
        const csRoot = window.getComputedStyle(rootEl)
        // 3. 标准 CSS color-scheme 探测（不依赖宿主未来是否更改自定义类名/属性名）
        const scheme = String(csProbe.colorScheme || csRoot.colorScheme || '').trim().toLowerCase()
        if (scheme === 'dark' || scheme.startsWith('dark ')) return true
        if (scheme === 'light' || scheme.startsWith('light ')) return false

        // 4. 物理亮度兜底：先测实底背景，透明玻璃态下改测宿主前景文字亮度（深底配亮字 -> 亮字即深色模式）
        const bgRgb = parseRgbTriplet(csProbe.backgroundColor) || parseRgbTriplet(window.getComputedStyle(document.body || rootEl).backgroundColor)
        if (bgRgb) return relativeLuma(bgRgb) < 0.52

        const onSurfaceRgb = parseRgbTriplet(csProbe.getPropertyValue('--v-theme-on-surface'))
          || parseRgbTriplet(csProbe.getPropertyValue('--mp-fg'))
          || parseRgbTriplet(csProbe.color)
        if (onSurfaceRgb) return relativeLuma(onSurfaceRgb) > 0.55
      }
    }
    return typeof window !== 'undefined' ? Boolean(window.matchMedia?.('(prefers-color-scheme: dark)')?.matches) : false
  }

  if (sdk?.supports?.('environment') && sdk.environment) {
    try {
      envSnapshot.value = sdk.environment.getSnapshot() as PluginEnvironmentSnapshot
      const offEnv = sdk.environment.subscribe(nextSnap => {
        envSnapshot.value = nextSnap as PluginEnvironmentSnapshot
        isDark.value = detectThemeDark()
      })
      if (typeof offEnv === 'function') cleanups.push(offEnv)
    } catch {
      // 忽略旧宿主不完整环境实现
    }
  }
  isDark.value = detectThemeDark()
  if (typeof window !== 'undefined') {
    const mq = window.matchMedia?.('(prefers-color-scheme: dark)')
    let themeSyncFrame = 0
    const syncTheme = () => {
      if (themeSyncFrame) return
      themeSyncFrame = window.requestAnimationFrame(() => {
        themeSyncFrame = 0
        isDark.value = detectThemeDark()
      })
    }
    cleanups.push(() => {
      if (themeSyncFrame) {
        window.cancelAnimationFrame(themeSyncFrame)
        themeSyncFrame = 0
      }
    })
    mq?.addEventListener?.('change', syncTheme)
    cleanups.push(() => mq?.removeEventListener?.('change', syncTheme))
    if (typeof MutationObserver === 'function' && typeof document !== 'undefined') {
      const watchAttrs = ['class', 'style', 'data-theme', 'data-color-scheme', 'data-glass-color-scheme']
      const targets = Array.from(new Set([
        document.documentElement,
        document.body,
        document.querySelector('.v-application'),
      ].filter((el): el is Element => Boolean(el))))
      for (const el of targets) {
        const mo = new MutationObserver(syncTheme)
        mo.observe(el, { attributes: true, attributeFilter: watchAttrs })
        cleanups.push(() => mo.disconnect())
      }
    }
  }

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

  if (isAppRuntime.value && typeof native?.device?.getCapabilities === 'function') {
    Promise.resolve(native.device.getCapabilities())
      .then(report => {
        if (Array.isArray(report?.capabilities)) {
          deviceCapabilities.value = new Set(report.capabilities.map(String))
        }
        const raw = String(report?.platform || '').toLowerCase()
        if (platform.value === 'app' && raw) {
          if (raw.includes('harmony') || raw.includes('ohos')) platform.value = 'harmonyos'
          else if (raw.includes('android')) platform.value = 'android'
          else if (raw.includes('ios')) platform.value = 'ios'
        }
      })
      .catch(() => {})
  }

  const dispatchWidgetAction = (payload: any) => {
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
      const offNative = native.onEvent((msg: any) => {
        const type = msg?.event || msg?.type || ''
        const data = msg?.data ?? msg?.payload ?? msg
        if (type === 'capsule.state' || type === 'shell.capsule.state') {
          if (typeof data?.minimized === 'boolean') {
            minimized = data.minimized
          }
        } else if (type === 'widget.action') {
          dispatchWidgetAction(data)
        } else if (type === 'device.notify.error') {
          const msg = describePickerError(data, data?.message || '')
          if (msg && String(data?.code || '').toUpperCase() === 'PERMISSION_DENIED') {
            // 不打断业务流程，仅在权限明确被拒时温和提示一次
            notify('info', '未授予 App 本地通知权限，可前往系统设置开启')
          }
        }
      })
      if (typeof offNative === 'function') cleanups.push(offNative)
    } catch {
      // ignore unsupported native.onEvent
    }
  }

  if (typeof native?.widget?.onEvent === 'function') {
    try {
      const offWidget = native.widget.onEvent((msg: any) => {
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
  const canSaveConfig = computed(() => typeof apiClient.value?.put === 'function' && isAdmin.value)
  const canMinimize = computed(() => Boolean(sdk?.supports?.('shell.minimize') && sdk?.shell?.minimize))
  const canBack = computed(() => Boolean(sdk?.supports?.('navigation.back') && sdk?.navigation?.onBack))
  const canHaptic = computed(() => Boolean(native?.device?.haptic))
  const canShare = computed(() => typeof native?.device?.share === 'function')
  const canSelectFiles = computed(() => Boolean(sdk?.supports?.('files.select') && sdk?.files?.select))
  const canBrowseServer = computed(() => isAdmin.value && (typeof apiClient.value?.get === 'function' || canSelectFiles.value))
  const canDesktopWidget = computed(() => Boolean((sdk?.supports?.('native.widget') || native?.widget) && typeof native?.widget?.update === 'function'))

  const fileBrowserState = ref<FileBrowserRequest>({
    open: false,
    kind: 'directory',
    scope: 'storage',
    title: '',
    initialPath: '',
    selectedPath: '',
    libraryName: '',
  })
  let fileBrowserResolve: ((value: string | null) => void) | null = null
  let fileBrowserMountedCount = 0

  function registerFileBrowserHost() {
    fileBrowserMountedCount += 1
    let active = true
    return () => {
      if (!active) return
      active = false
      fileBrowserMountedCount = Math.max(0, fileBrowserMountedCount - 1)
    }
  }

  function closeFileBrowser() {
    const resolve = fileBrowserResolve
    fileBrowserResolve = null
    if (fileBrowserState.value.open) {
      fileBrowserState.value = { ...fileBrowserState.value, open: false }
    }
    resolve?.(null)
  }

  function confirmFileBrowser(pickedPath: string) {
    const resolve = fileBrowserResolve
    fileBrowserResolve = null
    if (fileBrowserState.value.open) {
      fileBrowserState.value = { ...fileBrowserState.value, open: false }
    }
    const clean = String(pickedPath || '').trim()
    resolve?.(clean || null)
  }

  function openBuiltInFileBrowser(options: {
    kind: 'directory' | 'file'
    scope: 'font' | 'material' | 'storage'
    title?: string
    initialPath?: string
    selectedPath?: string
    libraryName?: string
  }): Promise<string | null> {
    if (fileBrowserResolve) {
      const prev = fileBrowserResolve
      fileBrowserResolve = null
      prev(null)
    }
    return new Promise<string | null>(resolve => {
      fileBrowserResolve = resolve
      fileBrowserState.value = {
        open: true,
        kind: options.kind,
        scope: options.scope,
        title: options.title || (options.kind === 'file' ? '选择字体文件' : '选择服务器目录'),
        initialPath: String(options.initialPath || '').trim(),
        selectedPath: String(options.selectedPath || '').trim(),
        libraryName: String(options.libraryName || '').trim(),
      }
    })
  }
  const canEvents = computed(() => Boolean(sdk?.supports?.('events') && typeof sdk?.events?.subscribe === 'function'))
  const canPreferences = computed(() => Boolean(sdk?.supports?.('preferences') && typeof sdk?.preferences?.get === 'function'))
  const canHeaderButton = computed(() => Boolean(sdk?.supports?.('shell.button') && typeof sdk?.shell?.registerButton === 'function'))
  const canShellTabs = computed(() => Boolean(sdk?.supports?.('shell.tabs') && typeof sdk?.shell?.registerTabs === 'function'))

  function endpoint(path: string): string {
    const clean = String(path || '').replace(/^\/+/, '')
    return `plugin/${encodeURIComponent(pluginId.value)}/${clean}`
  }

  function normalizePluginUrl(url: string): string {
    if (!url || typeof url !== 'string') return ''
    if (url.startsWith('/api/v1/plugin/file/')) return url
    const match = url.match(/^(\/api\/v1\/plugin\/)([^/?#]+)(.*)$/)
    if (!match) return url
    let owner: string
    try { owner = decodeURIComponent(match[2]) } catch { return '' }
    if (owner.toLowerCase() !== sourceSlug.value && owner !== pluginId.value) return url
    const targetId = encodeURIComponent(pluginId.value)
    return `${match[1]}${targetId}${match[3]}`
  }

  function trackedController(): AbortController {
    const controller = new AbortController()
    activeControllers.add(controller)
    return controller
  }

  function releaseController(controller: AbortController) {
    activeControllers.delete(controller)
  }

  async function request<T>(
    run: (config: PluginRequestOptions) => Promise<T>,
    { timeout = 20000, signal, ...options }: PluginRequestOptions = {},
  ): Promise<T> {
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

  async function apiGet<T = any>(path: string, options?: PluginRequestOptions): Promise<T> {
    const api = apiClient.value
    if (typeof api?.get !== 'function') throw new Error('宿主 API 不可用')
    return request(config => api.get<T>(endpoint(path), config), options)
  }

  async function apiPost<T = any>(path: string, data: unknown = {}, options: PluginRequestOptions = {}): Promise<T> {
    const api = apiClient.value
    if (typeof api?.post !== 'function') throw new Error('宿主 API 不可用')
    return request(config => api.post<T>(endpoint(path), data, config), { timeout: 30000, ...options })
  }

  async function saveConfig(config: Record<string, unknown>) {
    const api = apiClient.value
    if (!api || typeof api.put !== 'function') throw new Error('宿主不支持保存插件设置')
    return request(options => api.put(`plugin/${encodeURIComponent(pluginId.value)}`, config, options))
  }

  function emitAgent(eventName: string, data: Record<string, unknown> = {}): boolean {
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
      Promise.resolve(native?.device?.haptic?.(style)).catch(() => {})
    } catch {
      // ignore unsupported platform haptic
    }
  }

  function notify(level: string, message: string): boolean {
    if (!message) return false
    const safeLevel = ['success', 'info', 'warning', 'error'].includes(level) ? level : 'info'
    if (typeof toast?.[safeLevel] === 'function') {
      toast[safeLevel](message)
      return true
    }
    return false
  }

  function notifyLocal(title: string, body: string) {
    if (!isAppRuntime.value || typeof native?.device?.notify !== 'function') return
    try {
      Promise.resolve(native.device.notify({ id: 'mcg_task_done', title, body })).catch(() => {})
    } catch {
      // ignore unsupported notification API
    }
  }

  async function copyText(text: string): Promise<boolean> {
    if (!text) return false
    if (isAppRuntime.value && typeof native?.device?.copyText === 'function') {
      try {
        await native.device.copyText(text)
        return true
      } catch {
        // fallback to Web Clipboard API below
      }
    }
    try {
      if (typeof navigator !== 'undefined' && navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(text)
        return true
      }
    } catch {
      // ignore unavailable clipboard
    }
    return false
  }

  function setKeepAwake(enabled: boolean) {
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

  async function requestHostConfirm(options: {
    type?: 'info' | 'warn' | 'error'
    title?: string
    content?: string
    confirmText?: string
    cancelText?: string
  }): Promise<boolean | null> {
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

  function registerBack(handler: () => boolean | Promise<boolean>) {
    if (!canBack.value || !sdk?.navigation?.onBack) return () => {}
    const off = sdk.navigation.onBack(handler)
    if (typeof off === 'function') {
      cleanups.push(off)
      return off
    }
    return () => {}
  }

  function registerCapsuleAction(handler: (ev: { actionId: string }) => void) {
    if (!sdk?.shell?.onCapsuleAction) return () => {}
    const off = sdk.shell.onCapsuleAction(handler)
    if (typeof off === 'function') {
      cleanups.push(off)
      return off
    }
    return () => {}
  }

  function registerWidgetAction(handler: (ev: { actionId: string; raw: unknown }) => void) {
    if (typeof handler !== 'function') return () => {}
    widgetActionHandlers.add(handler)
    const off = () => widgetActionHandlers.delete(handler)
    cleanups.push(off)
    return off
  }

  function registerHeaderButton(spec: any) {
    if (!canHeaderButton.value || !sdk?.shell?.registerButton) return () => {}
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

  function registerShellTabs(options: {
    items: { title: string; tab: string; icon?: string }[]
    selected: string
    onSelect: (tab: string) => void
  }) {
    if (!canShellTabs.value || !sdk?.shell?.registerTabs) return null
    try {
      const controller = sdk.shell.registerTabs(options)
      if (controller && typeof controller.dispose === 'function') {
        cleanups.push(() => {
          try { controller.dispose() } catch { /* ignore */ }
        })
      }
      return controller
    } catch {
      return null
    }
  }

  async function getPreference<T = unknown>(key: string, fallback: T | null = null): Promise<T | null> {
    if (!canPreferences.value || !sdk?.preferences) return fallback
    try {
      const value = await sdk.preferences.get<T>(key)
      return value ?? fallback
    } catch {
      return fallback
    }
  }

  async function setPreference(key: string, value: unknown): Promise<boolean> {
    if (!canPreferences.value || !sdk?.preferences) return false
    try {
      await sdk.preferences.set(key, value)
      return true
    } catch {
      return false
    }
  }

  function subscribeEvents(onEvent: (name: string, payload: any) => void, onStatus?: (status: string) => void) {
    if (!canEvents.value || !sdk?.events) return null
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
            // ignore malformed heartbeat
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

  function buildCapsulePayload(state: any, { outsideApp = keepOutsideApp } = {}) {
    const styles = state?.styles || []
    const currentStyle = styles.find((s: any) => s.index === state?.style_index)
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
            { id: 'rotate', label: '换风格', icon: 'mdi-palette-swatch-outline' },
            { id: 'refresh', label: '刷新', icon: 'mdi-refresh' },
          ],
    }
  }

  async function minimizeToCapsule(state: any, { outsideApp }: { outsideApp?: boolean } = {}) {
    if (!canMinimize.value || !sdk?.shell?.minimize) return { minimized: false }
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
    } catch (error: any) {
      notify('error', error?.message || '最小化失败')
      return { minimized: false }
    }
  }

  function updateCapsule(state: any) {
    if (!minimized || !canMinimize.value || !sdk?.shell?.updateCapsule) return
    try {
      Promise.resolve(sdk.shell.updateCapsule(buildCapsulePayload(state))).catch(() => {})
    } catch {
      // ignore when not minimized
    }
  }

  function syncDesktopWidget(state: any) {
    if (!canDesktopWidget.value || !state || !native?.widget) return
    const styles = state.styles || []
    const index = Number(state.style_index || 1)
    const entry = styles.find((s: any) => s.index === index)
    const styleName = entry?.name || `风格 ${index}`
    const variantLabel = state.style_variant === 'static' ? '静态' : '动态'
    const task = state.task || {}
    const running = Boolean(task.running)
    const done = Number(task.done || 0)
    const total = Number(task.total || 0)
    const libs = state.libraries || []
    const ownCount = libs.filter((item: any) => item.own_style).length
    const lockedCount = libs.filter((item: any) => item.override?.locked).length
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
      gap: 6,
      justify: 'spaceBetween',
      align: 'center',
      children: [
        { type: 'button', label: '打开工坊', tone: 'secondary', action: { type: 'openPlugin', surface: 'data' } },
        { type: 'button', label: '换风格', tone: 'secondary', action: { type: 'pluginAction', actionId: 'rotate' } },
        {
          type: 'button',
          label: running ? '停止' : '生成',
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
        { type: 'image', url: artworkPath, width: 96, height: 54, radius: 8 },
        {
          type: 'column',
          gap: 3,
          flex: 1,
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
        { type: 'image', url: artworkPath, width: 120, height: 68, radius: 10 },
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
          ? [{ type: 'progress', label: task.library ? `正在处理：${task.library}` : '正在生成…', text: total > 0 ? `${done}/${total}` : '…', value: progressRatio, tone: 'accent' }]
          : []),
        actionRow,
      ],
    }

    const kpiCol = (label: string, value: string, tone: string) => ({
      type: 'column',
      gap: 2,
      flex: 1,
      children: [
        { type: 'text', text: value, size: 'md', weight: 'bold', tone, tabularNums: true, maxLines: 1 },
        { type: 'text', text: label, size: 'xs', tone: 'secondary', maxLines: 1 },
      ],
    })

    const largeLayout = {
      type: 'column',
      gap: 6,
      children: [
        headerRow,
        {
          type: 'row',
          gap: 8,
          justify: 'spaceBetween',
          align: 'center',
          children: [
            kpiCol('媒体库', String(libs.length), 'default'),
            kpiCol('独享风格', String(ownCount), 'accent'),
            kpiCol('锁定保护', String(lockedCount), 'secondary'),
          ],
        },
        ...(running
          ? [{ type: 'progress', label: task.library ? `正在处理：${task.library}` : '正在生成…', text: total > 0 ? `${done}/${total}` : '…', value: progressRatio, tone: 'accent' }]
          : []),
        actionRow,
      ],
    }

    const widgetItems = libs.slice(0, 5).map((item: any, idx: number) => ({
      id: `lib-${idx}`,
      title: String(item.name || ''),
      subtitle: String(item.status?.style || ''),
      trailing: item.override?.locked ? '已锁定' : (item.status?.ok ? '已更新' : '待命'),
    }))

    const snapshot = {
      widgetKey: WIDGET_KEY,
      kind: 'custom',
      title: '动态封面工坊',
      subtitle: `${String(index).padStart(2, '0')} ${styleName} · ${variantLabel}`,
      accentHex: '#2FA97C',
      artworkPath,
      updatedAt: Math.floor(Date.now() / 1000),
      metrics: [
        { id: 'libs', label: '媒体库', value: String(libs.length), tone: 'default' },
        { id: 'own', label: '独享风格', value: String(ownCount), tone: 'accent' },
        { id: 'locked', label: '锁定保护', value: String(lockedCount), tone: 'secondary' },
      ],
      items: widgetItems,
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

  function buildInitialDirItem(initialPath?: string, storage = 'local'): PluginFileItem | undefined {
    const trimmed = String(initialPath || '').trim()
    if (!trimmed) return undefined
    const clean = trimmed.replace(/\/+$/, '') || '/'
    const withSlash = clean === '/' ? '/' : `${clean}/`
    const name = clean === '/' ? '/' : (clean.split('/').pop() || clean)
    return {
      storage: storage || 'local',
      type: 'dir',
      name,
      path: withSlash,
      basename: name,
    }
  }

  /**
   * 跨端服务器目录选择器：
   * 优先使用插件内置跨端目录浏览器（Web 桌面 / 移动 / MoviePilot-App 统一支持直达素材目录、返回上级、一键选中当前目录与快捷跳转）；
   * 若未挂载内置浏览器，则按官方 Frontend SDK v1 契约回退至宿主 `sdk.files.select`。
   */
  async function selectHostDirectory(
    {
      storage = 'local',
      title = '选择服务器目录',
      initialPath,
      scope = 'storage',
      libraryName = '',
    }: {
      storage?: string
      title?: string
      initialPath?: string
      scope?: 'font' | 'material' | 'storage'
      libraryName?: string
    } = {},
  ): Promise<string | null> {
    if (typeof apiClient.value?.get === 'function' && fileBrowserMountedCount > 0) {
      return openBuiltInFileBrowser({
        kind: 'directory',
        scope,
        title,
        initialPath,
        libraryName,
      })
    }
    if (!canSelectFiles.value || !sdk?.files?.select) return null
    try {
      const initial = buildInitialDirItem(initialPath, storage)
      const result = await sdk.files.select({
        kind: 'directory',
        multiple: false,
        ...(storage ? { storage } : {}),
        ...(initial ? { initial } : {}),
      })
      if (!result || result.success !== true) return null
      const items = result.data
      if (Array.isArray(items) && items[0]?.path) {
        const rawPath = String(items[0].path)
        return rawPath.length > 1 ? rawPath.replace(/\/+$/, '') : rawPath
      }
      return null
    } catch {
      return null
    }
  }

  /**
   * 跨端服务器文件选择器（例如浏览字体目录选择字体文件）：
   * 优先使用插件内置跨端文件浏览器（自动过滤字体格式、隐藏 .hash、Web 与 App 全端可用）；
   * 若未挂载内置浏览器，则回退至宿主 `sdk.files.select`。
   */
  async function selectHostFile(
    {
      storage = 'local',
      title = '选择字体文件',
      initialPath,
      selectedPath = '',
      scope = 'font',
    }: {
      storage?: string
      title?: string
      initialPath?: string
      selectedPath?: string
      scope?: 'font' | 'material' | 'storage'
    } = {},
  ): Promise<string | null> {
    if (typeof apiClient.value?.get === 'function' && fileBrowserMountedCount > 0) {
      return openBuiltInFileBrowser({
        kind: 'file',
        scope,
        title,
        initialPath,
        selectedPath,
      })
    }
    if (!canSelectFiles.value || !sdk?.files?.select) return null
    try {
      const initial = buildInitialDirItem(initialPath, storage)
      const result = await sdk.files.select({
        kind: 'file',
        multiple: false,
        ...(storage ? { storage } : {}),
        ...(initial ? { initial } : {}),
      })
      if (!result || result.success !== true) return null
      const items = result.data
      if (Array.isArray(items) && items[0]?.path) {
        return String(items[0].path)
      }
      return null
    } catch {
      return null
    }
  }

  async function pickAndUploadMaterial(libraryKey: string) {
    let blob: Blob | null = null
    let filename = 'material.jpg'

    const hasNativePickMedia =
      isAppRuntime.value
      && typeof native?.device?.pickMedia === 'function'
      && (deviceCapabilities.value.size === 0 || deviceCapabilities.value.has('device.pickMedia'))

    if (hasNativePickMedia && native?.device?.pickMedia) {
      try {
        const picked = await native.device.pickMedia({ source: 'library', mediaType: 'image', multiple: false, includeBase64: true })
        if (!picked || picked.cancelled) return null
        const list = Array.isArray(picked.files) ? picked.files : (Array.isArray(picked.items) ? picked.items : [])
        const item: any = list[0]
        if (!item) return null
        if (item.truncated || !item.base64) {
          notify('warning', 'App 端未能读取完整图片内容，大体积图片请在 Web 端上传')
          return null
        }
        blob = base64ToBlob(item.base64, item.mimeType || 'image/jpeg')
        filename = item.name || item.fileName || 'material.jpg'
      } catch (error: any) {
        if (error?.code === 'CANCELLED') return null
        const errMsg = describePickerError(error, '选择图片失败')
        if (errMsg) notify('error', errMsg)
        return null
      }
    } else {
      const file = await pickLocalBrowserFile('image/jpeg,image/png,image/webp,image/bmp')
      if (!file) return null
      blob = file
      filename = file.name || 'material.jpg'
    }

    if (!blob) return null
    const formData = new FormData()
    formData.append('library', libraryKey)
    formData.append('file', blob, filename)
    const raw = await apiPost('upload_material', formData, { timeout: 300000 })
    const data = unwrapEnvelope(raw)
    haptic('success')
    notify('success', extractEnvelopeMessage(raw) || '自定义素材上传成功')
    return data
  }

  async function pickAndUploadFont(slot: 'zh' | 'en' = 'zh') {
    let blob: Blob | null = null
    let filename = 'custom.ttf'

    if (isAppRuntime.value && typeof native?.device?.pickFile === 'function') {
      const acceptFallbacks: string[][] = [
        ['.ttf', '.otf', '.woff', '.woff2', '.ttc', 'font/ttf', 'font/otf', 'font/woff', 'font/woff2'],
        ['.ttf', '.otf', '.woff', '.woff2'],
        [],
      ]
      try {
        let picked: any = null
        let lastError: any = null
        for (const accept of acceptFallbacks) {
          try {
            picked = await native.device.pickFile({
              accept,
              multiple: false,
              includeBase64: true,
            })
            lastError = null
            break
          } catch (err: any) {
            lastError = err
            if (String(err?.code || '').toUpperCase() !== 'UNSUPPORTED_PARAMETER') {
              throw err
            }
          }
        }
        if (lastError) throw lastError
        if (!picked || picked.cancelled) return null
        const list = Array.isArray(picked.files) ? picked.files : (Array.isArray(picked.items) ? picked.items : [])
        const item: any = list[0]
        if (!item) return null
        if (item.truncated || !item.base64) {
          notify('warning', 'App 端未能读取完整字体内容，大体积字体请在 Web 端上传')
          return null
        }
        blob = base64ToBlob(item.base64, item.mimeType || 'font/ttf')
        filename = item.name || item.fileName || 'custom.ttf'
      } catch (error: any) {
        if (error?.code === 'CANCELLED') return null
        const errMsg = describePickerError(error, '选择字体文件失败')
        if (errMsg) notify('error', errMsg)
        return null
      }
    } else {
      const file = await pickLocalBrowserFile('.ttf,.otf,.woff,.woff2,.ttc')
      if (!file) return null
      blob = file
      filename = file.name || 'custom.ttf'
    }

    if (!blob) return null
    const formData = new FormData()
    formData.append('slot', slot === 'en' ? 'en' : 'zh')
    formData.append('file', blob, filename)
    const raw = await apiPost('upload_font', formData, { timeout: 300000 })
    const data = unwrapEnvelope(raw)
    haptic('success')
    notify('success', extractEnvelopeMessage(raw) || '自定义字体上传成功')
    return data
  }

  async function exportPresetFile(): Promise<boolean> {
    try {
      const raw = await apiGet('export_preset')
      const data = unwrapEnvelope(raw)
      const jsonText = JSON.stringify(data, null, 2)
      const fileName = `mcg-preset-${new Date().toISOString().slice(0, 10)}.json`

      if (isAppRuntime.value) {
        if (isHarmony.value) {
          const copied = await copyText(jsonText)
          if (copied) {
            haptic('success')
            notify('success', '已将风格方案 JSON 复制到剪贴板，可粘贴保存或分享')
            return true
          }
        } else if (typeof native?.device?.share === 'function') {
          const res = await native.device.share({
            title: fileName,
            text: '动态封面工坊风格方案包',
            base64: utf8ToBase64(jsonText),
            mimeType: 'application/json',
            fileName,
          })
          if (res?.cancelled || res?.outcome === 'cancelled') return false
          haptic('success')
          notify('success', res?.outcome === 'copied' ? '已复制风格方案 JSON' : '已调起系统分享/保存方案包')
          return true
        }
        const copied = await copyText(jsonText)
        if (copied) {
          haptic('success')
          notify('success', '已将风格方案 JSON 复制到剪贴板')
          return true
        }
      }

      const blob = new Blob([jsonText], { type: 'application/json;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = fileName
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1500)
      haptic('success')
      notify('success', '已导出风格方案包 JSON')
      return true
    } catch (error: any) {
      notify('error', error?.message || '导出方案失败')
      return false
    }
  }

  async function pickAndImportPresetFile({ merge = false } = {}): Promise<boolean> {
    let text = ''
    if (isAppRuntime.value && typeof native?.device?.pickFile === 'function') {
      try {
        const picked = await native.device.pickFile({
          accept: ['application/json', '.json'],
          multiple: false,
          includeBase64: true,
        })
        if (!picked || picked.cancelled) return false
        const list = Array.isArray(picked.files) ? picked.files : (Array.isArray(picked.items) ? picked.items : [])
        const item: any = list[0]
        if (!item) return false
        if (item.truncated || !item.base64) {
          notify('warning', '未能读取完整方案文件，请确认文件小于 15 MB 后重试')
          return false
        }
        text = base64ToUtf8(item.base64)
      } catch (error: any) {
        if (error?.code === 'CANCELLED') return false
        const errMsg = describePickerError(error, '选择方案文件失败')
        if (errMsg) notify('error', errMsg)
        return false
      }
    } else {
      const file = await pickLocalBrowserFile('.json,application/json')
      if (!file) return false
      text = await file.text()
    }
    try {
      const preset = JSON.parse(text)
      const raw = await apiPost('import_preset', { preset, merge })
      unwrapEnvelope(raw)
      haptic('success')
      notify('success', extractEnvelopeMessage(raw) || '方案包导入成功')
      return true
    } catch (error: any) {
      notify('error', error?.message || '导入方案失败，请确认文件为合法的方案 JSON')
      return false
    }
  }

  async function saveCover(item: any): Promise<boolean> {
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
        if (res?.cancelled) {
          return false
        }
        notify('warning', '未完成保存，请检查相册权限或重试')
        return false
      } catch (error: any) {
        if (error?.code === 'CANCELLED') return false
        haptic('error')
        const msg = error?.code === 'PERMISSION_DENIED'
          ? '缺少相册写入权限，请在系统设置中授权后重试'
          : (error?.message || '保存到相册失败')
        notify('error', msg)
        return false
      }
    }

    try {
      const blob = await apiGet<Blob>('cover_file', {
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
    } catch (error: any) {
      if (error?.code === 'ABORTED' || error?.name === 'AbortError') return false
    }

    if (item.raw_url) {
      window.open(normalizePluginUrl(item.raw_url), '_blank', 'noopener')
      return true
    }
    notify('error', '无法下载该封面文件')
    return false
  }

  async function shareCover(item: any): Promise<boolean> {
    if (!item?.name || !native?.device?.share) return false
    if (isHarmony.value) {
      notify('info', '鸿蒙系统暂不支持直接分享图片二进制，已改为保存到系统相册供转发')
      return saveCover(item)
    }
    try {
      const buffer = await apiGet<ArrayBuffer>('cover_file', {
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
      const res = await native.device.share({
        title: item.title || item.name,
        text: `${item.title || '媒体库封面'} · 动态封面工坊`,
        base64,
        mimeType: item.mime_type || 'image/jpeg',
        fileName: item.name,
      })
      if (res?.cancelled || res?.outcome === 'cancelled') return false
      haptic('light')
      if (res?.outcome === 'copied') notify('success', '已复制到剪贴板')
      return true
    } catch (error: any) {
      if (error?.code === 'ABORTED' || error?.name === 'AbortError') return false
      notify('error', error?.message || '分享失败')
      return false
    }
  }

  async function openPluginPage(): Promise<boolean> {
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
    closeFileBrowser()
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
    deviceCapabilities,
    locale,
    isOnline,
    isAdmin,
    canManage,
    envSnapshot,
    isAppRuntime,
    isAndroid,
    isHarmony,
    isDark,
    accentColor,
    badColor,
    selectMenuProps,
    selectListProps,
    dialogContentClass,
    pluginId,
    sourcePluginId,
    sourceSlug,
    canMinimize,
    canBack,
    canHaptic,
    canShare,
    canSaveConfig,
    canSelectFiles,
    canBrowseServer,
    fileBrowserState,
    registerFileBrowserHost,
    closeFileBrowser,
    confirmFileBrowser,
    canDesktopWidget,
    canEvents,
    canPreferences,
    canHeaderButton,
    canShellTabs,
    endpoint,
    normalizePluginUrl,
    versionedStaticUrl,
    apiGet,
    apiPost,
    saveConfig,
    emitAgent,
    haptic,
    copyText,
    notify,
    notifyLocal,
    setKeepAwake,
    requestHostConfirm,
    registerBack,
    registerCapsuleAction,
    registerWidgetAction,
    registerHeaderButton,
    registerShellTabs,
    getPreference,
    setPreference,
    subscribeEvents,
    minimizeToCapsule,
    updateCapsule,
    syncDesktopWidget,
    selectHostDirectory,
    selectHostFile,
    pickAndUploadMaterial,
    pickAndUploadFont,
    exportPresetFile,
    pickAndImportPresetFile,
    saveCover,
    shareCover,
    openPluginPage,
  }
}
