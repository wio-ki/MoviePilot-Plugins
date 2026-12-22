/**
 * MoviePilot 联邦插件前端 SDK v1 公开契约与运行时识别工具。
 * 同源于 MoviePilot-Frontend `src/sdk/plugin.ts`，无宿主实现依赖。
 */

import type { Component } from 'vue'
import type { AgentPetContext, MoviePilotAgentHost } from './agent'

export const PLUGIN_HOST_SDK_VERSION = 1 as const
export const PLUGIN_HOST_SDK_KEY = 'moviepilot:sdk' as const
export const PLUGIN_HOST_KEYS = {
  toast: 'moviepilot:toast',
  dialog: 'moviepilot:dialog',
  confirm: 'moviepilot:confirm',
  nativeSubscribe: 'moviepilot:nativeSubscribe',
  subscriptionManager: 'moviepilot:subscriptionManager',
  agent: 'moviepilot:agent',
  native: 'moviepilot:native',
} as const

export type PluginHostSurface = 'page' | 'config' | 'dashboard' | 'app' | 'agent-pet'
export type PluginPermission = 'discovery' | 'search' | 'subscribe' | 'manage' | 'admin'
export type PluginOperationErrorCode =
  | 'INVALID_REQUEST'
  | 'PERMISSION_DENIED'
  | 'CANCELLED'
  | 'BUSY'
  | 'HOST_DISPOSED'
  | 'REQUEST_FAILED'

export type PluginOperationResult<T = undefined> =
  | { success: true; status: 'opened' | 'completed'; data?: T }
  | { success: false; code: PluginOperationErrorCode; message?: string; cancelled?: boolean }

export interface PluginRequestOptions {
  params?: Record<string, unknown>
  headers?: Record<string, string>
  signal?: AbortSignal
  timeout?: number
  feedback?: 'silent' | 'default' | 'all'
  responseType?: 'json' | 'text' | 'blob' | 'arraybuffer'
}

export interface PluginAPI {
  get<T = unknown>(url: string, options?: PluginRequestOptions): Promise<T>
  delete<T = unknown>(url: string, options?: PluginRequestOptions): Promise<T>
  head<T = unknown>(url: string, options?: PluginRequestOptions): Promise<T>
  options<T = unknown>(url: string, options?: PluginRequestOptions): Promise<T>
  post<T = unknown>(url: string, data?: unknown, options?: PluginRequestOptions): Promise<T>
  put<T = unknown>(url: string, data?: unknown, options?: PluginRequestOptions): Promise<T>
  patch<T = unknown>(url: string, data?: unknown, options?: PluginRequestOptions): Promise<T>
}

export interface PluginToast {
  success(message: string): unknown
  info(message: string): unknown
  warning(message: string): unknown
  error(message: string): unknown
}

export interface PluginConfirmOptions {
  type?: 'info' | 'warn' | 'error'
  icon?: string
  title?: string
  content?: string
  confirmText?: string
  cancelText?: string
  width?: string | number
}
export type PluginConfirm = (options?: PluginConfirmOptions) => Promise<boolean>

export interface PluginDialogController {
  id: number
  close(): void
  updateProps(props: Record<string, unknown>): void
}
export type PluginDialog = (
  component: Component,
  props?: Record<string, unknown>,
  events?: Record<string, (...args: unknown[]) => unknown>,
  options?: { closeOn?: string[] | false; replace?: boolean },
) => PluginDialogController

export interface PluginFileItem {
  storage: string
  type: string
  name: string
  path: string
  basename?: string
  extension?: string
  size?: number
  fileid?: string
  parent_fileid?: string
  pickcode?: string
  drive_id?: string
}

export interface PluginFileServices {
  browse(): Promise<PluginOperationResult>
  select(options?: {
    instances?: boolean
    storage?: string
    initial?: PluginFileItem
    kind?: 'file' | 'directory' | 'any'
    multiple?: boolean
  }): Promise<PluginOperationResult<PluginFileItem[]>>
}

export type PluginBackHandler = () => boolean | Promise<boolean>

export interface PluginNavigationServices {
  push(target: { path: string; query?: Record<string, string | number | boolean | undefined> }): Promise<PluginOperationResult>
  replace(target: { path: string; query?: Record<string, string | number | boolean | undefined> }): Promise<PluginOperationResult>
  onBack?(handler: PluginBackHandler): () => void
  close?(): void
}

export interface PluginEnvironmentSnapshot {
  locale: string
  theme: 'light' | 'dark'
  isMobile: boolean
  online: boolean
  user: { id: number; name: string; isAdmin: boolean }
  permissions: Readonly<Record<PluginPermission, boolean>>
  features: Readonly<Record<string, boolean>>
}

export interface PluginEnvironmentServices {
  getSnapshot(): Readonly<PluginEnvironmentSnapshot>
  subscribe(listener: (state: Readonly<PluginEnvironmentSnapshot>) => void): () => void
  hasPermission(permission: PluginPermission, feature?: string): boolean
}

export interface PluginPreferenceServices {
  get<T = unknown>(key: string): Promise<T | null>
  set(key: string, value: unknown): Promise<void>
  remove(key: string): Promise<void>
}

export interface PluginStreamController {
  close(): void
  reconnect(): void
}

export interface PluginEventServices {
  subscribe(options: {
    path: string
    onMessage: (event: { data: string; type: string; lastEventId: string }) => void
    onStatus?: (status: 'idle' | 'connecting' | 'open' | 'error' | 'closed') => void
  }): PluginStreamController
}

export interface PluginShellCommand {
  title: string
  icon: string
  action: () => void
  permission?: PluginPermission
  feature?: string
  disabled?: boolean
}

export interface PluginShellServices {
  registerButton(command: PluginShellCommand & { menuItems?: PluginShellCommand[] }): () => void
  registerTabs(options: {
    items: { title: string; tab: string; icon?: string }[]
    selected: string
    onSelect: (tab: string) => void
    buttons?: PluginShellCommand[]
  }): { update(selected: string): void; dispose(): void }
  close(): void
  minimize(options?: Record<string, unknown>): Promise<{ minimized: boolean; overlaySupported?: boolean; overlayGranted?: boolean }>
  updateCapsule(state: Record<string, unknown>): void
  restore(): Promise<{ restored: boolean }>
  onCapsuleAction(listener: (event: { actionId: string }) => void): () => void
}

export interface PluginWorkflowServices {
  manage(request: {
    action: 'create' | 'edit' | 'design' | 'run' | 'execution' | 'logs'
    workflowId?: number
    fromBeginning?: boolean
    onChanged?: () => unknown
  }): Promise<PluginOperationResult>
}

export interface PluginNativeDeviceEvent {
  event: string
  data: Record<string, unknown>
}

export interface PluginNativeWidgetServices {
  update(payload: Record<string, unknown>): Promise<{ updated: boolean; widgetKey: string }>
  remove(widgetKey?: string): Promise<{ removed: boolean }>
  list(): Promise<{ widgets: Array<Record<string, unknown>> }>
  onEvent(listener: (event: PluginNativeDeviceEvent) => void): () => void
}

export interface PluginNativeDeviceServices {
  getCapabilities?(): Promise<{ platform: string; capabilities: string[]; features?: Record<string, any> }>
  getInfo?(): Promise<{ platform?: string; os?: string; system?: string; appVersion?: string; locale?: string }>
  checkPermission?(permission: string, options?: { request?: boolean }): Promise<{ permission: string; status: string; granted?: boolean }>
  haptic?(style?: string): void
  copyText?(text: string): Promise<{ copied?: boolean }>
  readClipboard?(): Promise<{ text: string }>
  share?(options: Record<string, unknown>): Promise<{ completed?: boolean; cancelled?: boolean; outcome?: 'completed' | 'cancelled' | 'opened' | 'copied' }>
  keepAwake?(enabled: boolean): Promise<{ enabled: boolean }>
  notify?(options: { title: string; body?: string; id?: string; delaySec?: number }): Promise<{ scheduled: boolean; id: string; mechanism?: string; persistent?: boolean }>
  pickMedia?(options?: Record<string, unknown>): Promise<{ cancelled: boolean; files?: Array<Record<string, unknown>>; items?: Array<Record<string, unknown>> }>
  pickFile?(options?: Record<string, unknown>): Promise<{ cancelled: boolean; files?: Array<Record<string, unknown>>; items?: Array<Record<string, unknown>> }>
  saveMedia?(options: Record<string, unknown>): Promise<{ saved: boolean; cancelled?: boolean; mimeType?: string; destination?: string }>
}

export interface PluginNativeHostServices {
  readonly device?: Readonly<PluginNativeDeviceServices>
  readonly widget?: Readonly<PluginNativeWidgetServices>
  onEvent?(listener: (event: PluginNativeDeviceEvent) => void): () => void
}

export interface PluginHostContext {
  pluginId: string
  sourcePluginId?: string
  surface: PluginHostSurface
}

export interface PluginHostUI {
  toast: PluginToast
  dialog: PluginDialog
  confirm: PluginConfirm
}

export interface PluginHostSDK {
  readonly apiVersion: typeof PLUGIN_HOST_SDK_VERSION
  readonly hostVersion: string
  readonly context: Readonly<PluginHostContext>
  readonly capabilities: readonly string[]
  readonly api: PluginAPI
  readonly ui?: Readonly<PluginHostUI>
  readonly agent?: MoviePilotAgentHost
  readonly files?: Readonly<PluginFileServices>
  readonly navigation?: Readonly<PluginNavigationServices>
  readonly environment?: Readonly<PluginEnvironmentServices>
  readonly preferences?: Readonly<PluginPreferenceServices>
  readonly events?: Readonly<PluginEventServices>
  readonly shell?: Readonly<Partial<PluginShellServices>>
  readonly workflows?: Readonly<PluginWorkflowServices>
  readonly pet?: AgentPetContext
  readonly native?: Readonly<PluginNativeHostServices>
  supports(capability: string): boolean
}

export interface PluginHostProps {
  api?: PluginAPI | null
  hostSdk?: PluginHostSDK | null
  nativeHost?: PluginNativeHostServices | null
  pluginId?: string
  sourcePluginId?: string
}

/** 识别可消费的 SDK 主版本；旧宿主或未知版本不会被当作 v1 调用。 */
export function isPluginHostSDK(value: unknown): value is PluginHostSDK {
  if (!value || typeof value !== 'object') return false
  const candidate = value as Partial<PluginHostSDK>
  return (
    candidate.apiVersion === PLUGIN_HOST_SDK_VERSION &&
    typeof candidate.supports === 'function' &&
    !!candidate.context &&
    typeof candidate.context.pluginId === 'string' &&
    !!candidate.api &&
    typeof candidate.api.get === 'function'
  )
}

export type { AgentPetContext, MoviePilotAgentHost }
