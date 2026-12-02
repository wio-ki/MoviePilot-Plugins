/**
 * MoviePilot Agent 助手形象扩展契约 v1（同源于 MoviePilot-Frontend src/types/agentHost.ts）。
 */

export interface AgentHostRect {
  x: number
  y: number
  width: number
  height: number
}

export interface AgentHostDock {
  bounds: AgentHostRect
  items: AgentHostRect[]
}

export type AgentHostPhase = 'idle' | 'thinking' | 'tool' | 'awaiting' | 'done' | 'error'

export interface AgentHostState {
  available: boolean
  panelOpen: boolean
  thinking: boolean
  phase: AgentHostPhase
  toolName: string | null
  pageVisible: boolean
  motionAllowed: boolean
  reducedMotion: boolean
  theme: 'light' | 'dark'
  isMobile: boolean
  viewport: {
    width: number
    height: number
    keyboardInset: number
    safeArea: { top: number; right: number; bottom: number; left: number }
  }
  panelRect: AgentHostRect | null
  dock: AgentHostDock | null
}

export interface AgentHostEvent {
  name: string
  source: string
  data: Record<string, unknown>
  at: number
}

export interface AgentHostOpenOptions {
  draft?: string
}

export interface MoviePilotAgentHost {
  version: 1
  getState(): AgentHostState
  subscribe(listener: (state: AgentHostState) => void): () => void
  open(options?: AgentHostOpenOptions): void
  close(): void
  on(event: string, handler: (payload: AgentHostEvent) => void): () => void
  emit(name: string, data?: Record<string, unknown>): void
}

export type AgentPetMode = 'stage' | 'renderer'
export type AgentPetBubbles = 'host' | 'self'

export interface AgentPetSayOptions {
  duration?: number
}

export type AgentPetSayRejectReason =
  | 'empty'
  | 'unavailable'
  | 'hidden'
  | 'busy'
  | 'rate_limited'
  | 'duplicate'

export type AgentPetSayResult = { shown: true } | { shown: false; reason: AgentPetSayRejectReason }

export interface AgentPetContext {
  mode: AgentPetMode
  key: string
  setBubbleAnchor(rect: AgentHostRect | null): void
  setInteracting(value: boolean): void
  say(text: string, options?: AgentPetSayOptions): AgentPetSayResult
  storage: {
    get<T = unknown>(): Promise<T | null>
    set(value: unknown): Promise<void>
  }
}
