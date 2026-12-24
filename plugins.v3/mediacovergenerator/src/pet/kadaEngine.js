/**
 * 咔嗒（Kada）MoviePilot V3 AgentPet Stage 行为引擎。
 *
 * 完整保留原版全部物理、表情、手势、投喂爆米花、跳舞、上看台、靠边停靠、15 个彩蛋与好感系统；
 * 严格遵循 V3 Stage 契约：
 * - 通过 `pet.storage` 跨端同步偏好与好感（带一次性 localStorage 迁移与防抖写入）；
 * - 拖拽期间平衡调用 `pet.setInteracting(true/false)` 避免与宿主气泡/点击竞争；
 * - 响应完整 `agent.*` 生命周期与 `state.phase`（thinking / tool / awaiting / done / error）；
 * - 优先响应插件前端经 `moviepilot:agent` 总线发出的 `mcg.*` 实时事件，并兼容 Vue 工坊选择器；
 * - 台词剧本按需动态导入 `./quotes.js`，显著缩减 AgentPet 首屏加载体积。
 */

import {
  CHAR_MS,
  CHALK,
  DIRECTOR_LINES,
  EGG_HINTS,
  EGGS,
  EYES,
  FXS,
  G,
  GOLD,
  IDLE_LINES,
  IDLE_POLL_MS,
  INK,
  KONAMI,
  LEVELS,
  mergeCloudStorageState,
  MINT,
  MOUTH_OF,
  MOUTHS,
  normalizeDock,
  normalizeProfileLayout,
  PET_LINES,
  PICK_LINES,
  PINK,
  POKE_LINES,
  POKE_MORE_LINES,
  QUOTE_SWITCH_SPEED,
  REEL_LINES,
  ROUTES,
  RUNNING_POLL_MS,
  SIZES,
  SLEEP_TALK,
  STYLE_LINES,
  TITLES,
  VERSION,
} from './kadaConstants'
import { buildKadaSvg, buildStylesheet } from './kadaAssets'

export default function mountKada(stage) {
  const host = window
  const doc = document
  host.__mcgPet?.destroy?.(true)

  const nativeStage = stage?.native === true
  const profileKey = nativeStage || host.innerWidth < 768 ? 'mobile' : 'desktop'
  const otherProfileKey = profileKey === 'mobile' ? 'desktop' : 'mobile'
  const reducedPreference = host.matchMedia('(prefers-reduced-motion: reduce)')
  let reduced = reducedPreference.matches
  let agentState = null
  let companionMode = false
  let lastAnchor = ''
  let parked = 0
  let anchorAt = 0
  let interacting = false
  let eggsOpen = false
  let quickBusy = false
  let menuAutoCloseTimer = 0

  const now = () => performance.now()
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v))
  const rand = (a, b) => a + Math.random() * (b - a)
  const pick = a => a[Math.floor(Math.random() * a.length)]
  const textOf = el => (el?.textContent || '').replace(/\s+/g, ' ').trim()

  function setInteracting(flagOn) {
    const next = Boolean(flagOn)
    if (interacting === next) return
    interacting = next
    try {
      stage?.setInteracting?.(next)
    } catch {
      // ignore host errors
    }
  }

  // ---- 偏好与记忆（跨端共享人格记忆，按 desktop/mobile 分端隔离尺寸、位置与停靠状态）
  const defaultLayout = {
    size: profileKey === 'mobile' ? 's' : 'm',
    pos: 0.8,
    dock: 0,
  }
  const prefs = { quiet: false, stay: false, hinted: 0, director: false }
  let layout = { ...defaultLayout }
  let otherProfileCache = null

  try {
    const saved = JSON.parse(host.localStorage.getItem('mcgk-prefs') || '{}')
    if (saved && typeof saved === 'object') {
      prefs.quiet = !!saved.quiet
      prefs.stay = !!saved.stay
      prefs.hinted = saved.hinted ? 1 : 0
      prefs.director = !!saved.director
      // 仅桌面端兜底迁移旧版 mcgk-prefs 中的 size/pos，不覆盖移动端默认小尺寸
      if (profileKey === 'desktop' && (saved.size || saved.pos !== undefined)) {
        layout = normalizeProfileLayout(saved, defaultLayout)
      }
    }
  } catch {
    // ignore storage read error
  }
  try {
    const savedLayout = JSON.parse(host.localStorage.getItem(`mcgk-layout-${profileKey}`) || 'null')
    if (savedLayout && typeof savedLayout === 'object') {
      layout = normalizeProfileLayout(savedLayout, layout)
    }
  } catch {
    // ignore layout storage read error
  }
  let SIZE = SIZES[layout.size]
  let GROUND = 6

  const mem = { first: 0, day: '', days: 0, love: 0, gain: 0, eggs: {}, note: '' }
  try {
    const saved = JSON.parse(host.localStorage.getItem('mcgk-mem') || '{}')
    if (saved && typeof saved === 'object') Object.assign(mem, saved)
  } catch {
    // ignore storage read error
  }
  mem.first = +mem.first || 0
  mem.days = +mem.days || 0
  mem.love = Math.max(0, +mem.love || 0)
  mem.gain = +mem.gain || 0
  if (!mem.eggs || typeof mem.eggs !== 'object') mem.eggs = {}

  let cloudSaveTimer = 0
  function scheduleCloudSync() {
    if (!stage?.storage?.set) return
    host.clearTimeout(cloudSaveTimer)
    cloudSaveTimer = host.setTimeout(() => {
      cloudSaveTimer = 0
      if (!k.alive) return
      const profiles = {
        [profileKey]: {
          size: layout.size,
          pos: layout.pos,
          dock: normalizeDock(layout.dock),
        },
      }
      if (otherProfileCache) profiles[otherProfileKey] = otherProfileCache
      const payload = {
        v: 2,
        prefs: {
          quiet: prefs.quiet,
          stay: prefs.stay,
          hinted: prefs.hinted ? 1 : 0,
          director: !!k.director,
        },
        profiles,
        mem: {
          first: mem.first,
          day: mem.day,
          days: mem.days,
          love: mem.love,
          gain: mem.gain,
          eggs: mem.eggs,
          note: mem.note,
        },
      }
      Promise.resolve(stage.storage.set(payload)).catch(() => {})
    }, 1200)
  }

  function savePrefs() {
    prefs.director = !!k.director
    try {
      host.localStorage.setItem('mcgk-prefs', JSON.stringify(prefs))
      host.localStorage.setItem(`mcgk-layout-${profileKey}`, JSON.stringify(layout))
    } catch {
      // ignore localStorage failure
    }
    scheduleCloudSync()
  }

  function saveMem() {
    try {
      host.localStorage.setItem('mcgk-mem', JSON.stringify(mem))
    } catch {
      // ignore localStorage failure
    }
    scheduleCloudSync()
  }

  async function hydrateFromCloudStorage() {
    if (!stage?.storage?.get) return
    try {
      const remote = await stage.storage.get()
      if (!k.alive) return
      if (remote && typeof remote === 'object' && (remote.prefs || remote.profiles || remote.mem)) {
        const merged = mergeCloudStorageState(remote, profileKey, prefs, layout, mem)
        Object.assign(prefs, merged.prefs)
        k.director = !!prefs.director
        if (merged.otherProfile) otherProfileCache = merged.otherProfile
        const prevSize = layout.size
        layout = merged.layout
        if (layout.size !== prevSize) {
          SIZE = SIZES[layout.size]
          root.style.setProperty('--mcgk-s', `${SIZE}px`)
          k.x = clamp(k.x, 0, maxX())
        }
        Object.assign(mem, merged.mem)
        try {
          host.localStorage.setItem('mcgk-prefs', JSON.stringify(prefs))
          host.localStorage.setItem(`mcgk-layout-${profileKey}`, JSON.stringify(layout))
          host.localStorage.setItem('mcgk-mem', JSON.stringify(mem))
        } catch {
          // ignore
        }
        dress()
        if (layout.dock && !parked && !k.drag && !k.menu) {
          dock(layout.dock, true)
        } else if (!layout.dock && parked && !k.drag) {
          undock(true)
        } else if (!parked && !k.drag && !companionMode) {
          k.x = clamp(maxX() * layout.pos, 0, maxX())
        }
        if (k.menu) drawMenu()
      } else {
        const hasLocal = mem.love > 0 || Object.keys(mem.eggs).length > 0 || prefs.hinted || prefs.quiet || prefs.stay || layout.dock !== 0
        if (hasLocal) scheduleCloudSync()
      }
    } catch {
      // 无云端存储或网络异常时静默使用本地存储
    }
  }

  const date = new Date()
  const hour = date.getHours()
  const md = `${date.getMonth() + 1}-${date.getDate()}`
  const dayKey = `${date.getFullYear()}-${md}`
  const firstMeet = !mem.first
  if (firstMeet) mem.first = Date.now()
  const newDay = mem.day !== dayKey
  if (newDay) {
    mem.day = dayKey
    mem.days++
    mem.gain = 0
  }
  const met = Math.max(0, Math.floor((Date.now() - mem.first) / 864e5))
  const level = () => LEVELS.reduce((n, v, i) => (mem.love >= v ? i : n), 0)

  let dayAcc = ''
  let dayLine = ''
  const HOLI = {
    '12-24': ['santa', '平安夜，今晚放哪部圣诞电影？'],
    '12-25': ['santa', '圣诞快乐！礼物是一整套新封面。'],
    '1-1': ['party', '新年第一场，第一条！'],
    '12-28': ['', '今天是电影的生日：1895 年的今天，卢米埃尔兄弟第一次公开放映。'],
    '10-31': ['', '不给片看就捣蛋！'],
    '4-1': ['', '今天我说的每一条都算 NG。'],
    '2-14': ['', '情人节，适合两个人看一部老电影。'],
  }[md]
  if (HOLI) {
    dayAcc = HOLI[0]
    dayLine = HOLI[1]
  }
  if (['2027-2-6', '2028-1-26', '2029-2-13', '2030-2-3'].includes(dayKey)) {
    dayAcc = 'party'
    dayLine = '过年好！新的一年，好片连连。'
  }
  if ([7, 30, 100, 365, 730].includes(met)) {
    dayAcc = 'party'
    dayLine = `我们认识 ${met} 天了！谢谢你一直带着我。`
  }

  const styleEl = doc.createElement('style')
  styleEl.id = 'mcgk-style'
  styleEl.textContent = buildStylesheet()
  doc.head.appendChild(styleEl)

  const ICON = '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">'
  const ICON_UP = `${ICON}<rect x="2.5" y="11" width="13" height="4.5" rx="1"/><path d="M5.4 13.2h.9M8.6 13.2h.9M11.8 13.2h.9M9 8V2.6M6.6 5L9 2.6L11.4 5"/></svg>`
  const ICON_DOWN = `${ICON}<rect x="2.5" y="2.5" width="13" height="4.5" rx="1"/><path d="M5.4 4.8h.9M8.6 4.8h.9M11.8 4.8h.9M9 10v5.4M6.6 13L9 15.4L11.4 13"/></svg>`
  const ICON_PET = `${ICON}<path d="M9 14.5S3.4 11 3.4 6.8a3.2 3.2 0 0 1 5.6-2.1a3.2 3.2 0 0 1 5.6 2.1C14.6 11 9 14.5 9 14.5z"/></svg>`
  const ICON_CLOSE = `${ICON}<path d="M5 5l8 8M13 5l-8 8"/></svg>`
  const workshopTitle = `<span class="m-icon" aria-hidden="true">${ICON}<rect x="2.5" y="4" width="13" height="10" rx="2"/><path d="m7.5 6.8 4 2.2-4 2.2z"/></svg></span><span>动态封面工坊</span>`
  const menuHeading = `<div class="m-h"><div class="m-title-static">${workshopTitle}<small class="m-style-tag"></small></div><button type="button" class="m-close" data-act="dismiss" title="关闭互动菜单" aria-label="关闭互动菜单">${ICON_CLOSE}</button></div>`
  const thirdActionHtml = nativeStage
    ? `<button type="button" role="menuitem" data-act="pet" title="摸摸咔嗒的头">${ICON_PET}<span>摸摸头</span></button>`
    : `<button type="button" role="menuitem" data-act="perch">${ICON_UP}<span>上看台</span></button>`

  const menuHtml = `<div class="mcgk-menu" role="${nativeStage ? 'group' : 'menu'}" aria-label="咔嗒的菜单">${menuHeading}
<button type="button" class="m-b" data-act="eggs" aria-expanded="false"><b></b><em></em><small></small></button>
<div class="m-eggs" aria-label="彩蛋线索"></div>
<div class="m-task"><div class="m-task-top"><span class="m-task-lib">正在拍摄…</span><strong class="m-task-pct"></strong></div><div class="m-task-bar"><b></b></div><button type="button" data-act="quick-stop">停止拍摄</button></div>
<div class="m-quick"><button type="button" data-act="quick-generate">拍全部封面</button><button type="button" data-act="quick-second">轮换风格</button></div>
<div class="m-do"><button type="button" role="menuitem" data-act="feed" title="扔一颗爆米花给它">${ICON}<path d="M4.6 8.2l1.3 7.3h6.2l1.3-7.3z"/><path d="M7.4 8.6l.5 6.6M10.6 8.6l-.5 6.6"/><path d="M4.7 8a2 2 0 0 1 1.8-3.2a2.6 2.6 0 0 1 5-.1A2 2 0 0 1 13.3 8"/></svg><span>爆米花</span></button>
<button type="button" role="menuitem" data-act="dance" title="让它跳一段">${ICON}<path d="M7 13V4.3l6.5-1.5v8.5"/><ellipse cx="5.2" cy="13.2" rx="1.9" ry="1.6"/><ellipse cx="11.7" cy="11.4" rx="1.9" ry="1.6"/></svg><span>跳一段</span></button>
${thirdActionHtml}
<button type="button" role="menuitem" data-act="recite" title="念一句「星游记」">${ICON}<path d="M5.2 3.4v11.2L14 9z"/></svg><span>念一句</span></button></div>
<button type="button" role="menuitemcheckbox" data-act="quiet" title="只在开拍、进度和收工时说话"><span>安静模式</span><span class="m-sw"></span></button>
<button type="button" role="menuitemcheckbox" data-act="stay" title="站在原地，不到处走"><span>原地待命</span><span class="m-sw"></span></button>
<div class="m-seg"><span>个头</span><div><button type="button" data-size="s">小</button><button type="button" data-size="m">中</button><button type="button" data-size="l">大</button></div></div>
<div class="m-sep"></div>
<button type="button" role="menuitem" data-act="stylist" title="让智能助手帮你查看媒体库并推荐封面风格"><span>问助手挑封面</span></button>
<button type="button" role="menuitem" data-act="assistant"><span>打开智能助手</span></button>
<button type="button" role="menuitem" class="m-q" data-act="leave" title="靠边停靠，点一下随时回来"><span>靠边休息</span><small>轻点唤回</small></button></div>`

  const root = doc.createElement('div')
  root.className = nativeStage ? 'mcgk mcgk-stage native-stage' : 'mcgk mcgk-stage'
  root.dataset.eyes = 'open'
  root.dataset.mouth = 'smile'
  root.setAttribute('aria-label', nativeStage ? '咔嗒：可拖动、原地轻揉抚摸，长按打开互动菜单' : '咔嗒：可拖动，右键或长按打开互动菜单')
  root.style.setProperty('--mcgk-s', `${SIZE}px`)
  root.innerHTML = `${buildKadaSvg()}${menuHtml}<div class="mcgk-bubble" aria-hidden="true"><span class="b-t"><span></span><span class="b-g"></span></span><span class="b-q"></span><i><b></b></i><button type="button" tabindex="-1"></button></div><span class="mcgk-live" role="status" aria-live="polite"></span>`

  const fx = doc.createElement('div')
  fx.className = 'mcgk-fx'
  fx.setAttribute('aria-hidden', 'true')
  const dim = doc.createElement('div')
  dim.className = 'mcgk-dim'
  dim.setAttribute('aria-hidden', 'true')
  const live = root.lastElementChild

  const chat = doc.createElement('button')
  chat.type = 'button'
  chat.className = 'mcgk-chat'
  chat.title = '打开智能助手'
  chat.setAttribute('aria-label', '打开智能助手，方向键移动咔嗒，Shift+F10 打开互动菜单')
  chat.innerHTML = `${ICON}<path d="M3 4h12v8H8l-3 2v-2H3z"/><path d="M6 8h6"/></svg>`

  const dockHit = doc.createElement('button')
  dockHit.type = 'button'
  dockHit.className = 'mcgk-dock-hit'
  dockHit.setAttribute('aria-label', '唤回咔嗒')

  if (nativeStage) root.insertBefore(chat, root.querySelector('.mcgk-menu'))
  else root.append(chat)
  root.append(dockHit)

  dockHit.addEventListener('click', event => {
    event.stopPropagation()
    undock()
    if (event.detail === 0) chat.focus()
  })
  chat.addEventListener('click', event => {
    event.stopPropagation()
    closeMenu()
    stage.open()
  })
  chat.addEventListener('keydown', onStageKey)

  ;(stage?.container || doc.body).append(dim, root, fx)

  const bubble = root.querySelector('.mcgk-bubble')
  const bubbleShown = bubble.querySelector('.b-t').firstElementChild
  const bubbleGhost = bubble.querySelector('.b-g')
  const bubbleBar = bubble.querySelector('b')
  const bubbleBtn = bubble.querySelector('button')
  const bubbleQ = bubble.querySelector('.b-q')
  const menu = root.querySelector('.mcgk-menu')
  const bond = menu.querySelector('.m-b')
  const eggsBox = menu.querySelector('.m-eggs')
  const taskBox = menu.querySelector('.m-task')
  const taskLibEl = taskBox.querySelector('.m-task-lib')
  const taskPctEl = taskBox.querySelector('.m-task-pct')
  const taskBarEl = taskBox.querySelector('.m-task-bar b')
  const quickBox = menu.querySelector('.m-quick')
  const quickGenBtn = quickBox.querySelector('[data-act="quick-generate"]')
  const quickSecondBtn = quickBox.querySelector('[data-act="quick-second"]')
  const styleTagEl = menu.querySelector('.m-style-tag')
  const P = {}

  if (nativeStage) menu.querySelectorAll('button[role]').forEach(btn => btn.removeAttribute('role'))
  const dragHandles = root.querySelectorAll('.k-hit')
  root.querySelectorAll('[data-k]').forEach(n => { P[n.dataset.k] = n })
  let bubbleAct = null

  const maxX = () => Math.max(0, host.innerWidth - SIZE)
  const timers = new Set()
  function later(fn, ms) {
    const id = host.setTimeout(() => {
      timers.delete(id)
      if (k.alive) fn()
    }, ms)
    timers.add(id)
  }

  function put(node, name, value) {
    const memo = node.__mcgk || (node.__mcgk = {})
    if (memo[name] !== value) {
      memo[name] = value
      node.setAttribute(name, value)
    }
  }
  function flag(name, on) {
    const memo = root.__mcgkc || (root.__mcgkc = {})
    if (memo[name] !== on) {
      memo[name] = on
      root.classList.toggle(name, on)
    }
  }
  const bmemo = {}
  function bflag(name, on) {
    if (bmemo[name] !== on) {
      bmemo[name] = on
      bubble.classList.toggle(name, on)
    }
  }

  const k = {
    version: VERSION,
    alive: true,
    stage: true,
    state: {},
    raf: 0,
    slow: 0,
    menu: false,
    menuBelow: false,
    x: clamp(maxX() * layout.pos, 0, maxX()),
    y: 0,
    base: 0,
    vx: 0,
    vy: 0,
    dir: 1,
    mode: 'idle',
    target: null,
    onArrive: null,
    onLand: null,
    willTrip: false,
    hop: 0,
    tilt: 0,
    spin: 0,
    sway: 0,
    squash: 0,
    squashV: 0,
    fat: 0,
    eyes: 'open',
    eyesUntil: 0,
    mouth: '',
    mouthUntil: 0,
    shyUntil: 0,
    blinkAt: now() + 2500,
    lookX: 0,
    lookY: 0,
    lookAt: null,
    act: null,
    perched: false,
    perchLost: 0,
    perchUntil: 0,
    lastPerch: -1e9,
    sitAt: 0,
    noPerch: false,
    leaping: false,
    fromDrag: false,
    said: [],
    typed: 0,
    typeAt: 0,
    typeEnd: 0,
    talkUntil: 0,
    talkPrio: 0,
    lastChat: -1e9,
    bubbleW: 0,
    bubbleH: 0,
    clapAt: -1e9,
    clapSpark: false,
    catchAt: -1e9,
    lastInput: now(),
    lastTouch: now(),
    nextAct: now() + 6000,
    started: now(),
    mouse: null,
    hover: false,
    petDist: 0,
    petAt: 0,
    petStart: 0,
    lastPet: -1e9,
    petRun: [],
    pokes: [],
    throws: [],
    clicks: [],
    feeds: [],
    shakes: [],
    sulkUntil: 0,
    cursorStill: 0,
    lastNuzzle: -1e9,
    lastBonk: -1e9,
    lastBeg: now(),
    orbit: 0,
    orbitAt: 0,
    orbitLast: null,
    sleepTalk: 0,
    showUntil: 0,
    director: !!prefs.director,
    light: null,
    scroll: 0,
    scrollAt: 0,
    keys: '',
    konami: 0,
    seen: {},
    drag: null,
    wasRunning: false,
    runTotal: 0,
    lastDone: -1,
    curLib: '',
    doneLibs: [],
    route: '',
    away: false,
    perf: null,
    perfTok: 0,
    nextAutoQuote: now() + rand(25000, 40000),
    quoteQueue: [],
    deferSay: null,
    downAt: -1e9,
    gesture: null,
    lastTap: null,
    stickTaps: [],
  }
  host.__mcgPet = k

  const cx = () => k.x + SIZE / 2
  const topY = () => host.innerHeight - GROUND - k.y - SIZE * 0.84
  const midY = () => host.innerHeight - GROUND - k.y - SIZE * 0.42
  const feetY = () => host.innerHeight - GROUND - k.y - SIZE * 0.04

  // ---- 特效粒子
  const parts = []
  function emit(type, x, y, o = {}) {
    if (reduced || k.away || parts.length >= 64) return null
    const el = doc.createElement('i')
    const size = o.size || 14
    el.innerHTML = type === 'conf' ? FXS.conf.replace('COLOR', o.color || MINT) : FXS[type]
    el.style.width = el.style.height = `${size}px`
    fx.appendChild(el)
    const p = {
      el, x, y,
      vx: o.vx || 0, vy: o.vy || 0, g: o.g || 0,
      life: o.life || 1200, age: 0, rot: o.rot || 0, vr: o.vr || 0,
      size, wob: o.wob || 0, seed: Math.random() * 6.28,
      solid: !!o.solid, path: null, done: null,
    }
    parts.push(p)
    return p
  }
  function stepFx(dt) {
    for (let i = parts.length - 1; i >= 0; i--) {
      const p = parts[i]
      p.age += dt * 1000
      if (p.age >= p.life) {
        p.el.remove()
        parts.splice(i, 1)
        p.done?.()
        continue
      }
      const a = p.age / p.life
      if (p.path) p.path(p, a)
      else {
        p.vy += p.g * dt
        p.x += p.vx * dt
        p.y += p.vy * dt
      }
      p.rot += p.vr * dt
      const wx = p.wob ? Math.sin(p.seed + p.age / 260) * p.wob : 0
      p.el.style.transform = `translate(${(p.x + wx - p.size / 2).toFixed(1)}px,${(p.y - p.size / 2).toFixed(1)}px) rotate(${p.rot.toFixed(0)}deg) scale(${Math.min(1, p.age / 150).toFixed(2)})`
      p.el.style.opacity = !p.solid && a > 0.68 ? ((1 - a) / 0.32).toFixed(2) : '1'
    }
  }
  function clearFx() {
    for (const p of parts) p.el.remove()
    parts.length = 0
  }
  function puff(type, n, size) {
    for (let i = 0; i < n; i++) {
      emit(type, cx() + rand(-SIZE * 0.32, SIZE * 0.32), topY() + rand(-6, SIZE * 0.16), {
        vx: rand(-22, 22), vy: rand(-64, -34), life: rand(950, 1500), wob: 5, size: size || rand(12, 17),
      })
    }
  }
  function sparkle() {
    for (let i = 0; i < 6; i++) {
      emit('spark', cx() + rand(-SIZE * 0.55, SIZE * 0.55), topY() + rand(-12, SIZE * 0.5), {
        vy: rand(-46, -18), life: rand(700, 1200), size: rand(9, 17), vr: rand(-120, 120),
      })
    }
  }
  function dust(n = 2) {
    for (let i = 0; i < n; i++) {
      const side = i % 2 ? 1 : -1
      emit('dust', cx() + side * SIZE * 0.26, feetY() - 2, {
        vx: side * rand(30, 60), vy: rand(-34, -12), life: rand(380, 560), size: rand(8, 12),
      })
    }
  }
  function sweat() {
    emit('sweat', cx() + k.dir * SIZE * 0.34, topY() + SIZE * 0.2, {
      vx: k.dir * 26, vy: -30, g: 170, life: 800, size: 11,
    })
  }
  function confetti(n) {
    for (let i = 0; i < n; i++) {
      emit('conf', cx() + rand(-24, 24), topY() + SIZE * 0.1, {
        color: pick([MINT, PINK, GOLD, '#7cc8ff', CHALK]),
        vx: rand(-230, 230), vy: rand(-540, -250), g: 900,
        vr: rand(-600, 600), rot: rand(0, 360), life: rand(1300, 1900), size: rand(7, 11),
      })
    }
  }

  function runQuoteFx(fxName) {
    switch (fxName) {
      case 'sparkle': sparkle(); break
      case 'confetti_glow': confetti(10); puff('glow', 3, 16); break
      case 'glow2': puff('glow', 2, 14); break
      case 'ring_love': puff('ring', 2, 13); love(1); break
      case 'confetti12_love': confetti(12); love(1); break
      case 'glow4': puff('glow', 4, 16); break
      case 'glow3_sparkle': puff('glow', 3, 15); sparkle(); break
      case 'clap_kick': clap(); kick(-1.2); break
      case 'heart_love': puff('heart', 2, 15); love(1); break
      case 'confetti8': confetti(8); break
      case 'heart2': puff('heart', 2, 15); break
      case 'sparkle_confetti14': sparkle(); confetti(14); break
      case 'kick': kick(-1.1); break
      case 'confetti14_glow_love': confetti(14); puff('glow', 3, 16); love(1); break
      default: break
    }
  }

  // ---- 好感与彩蛋
  function love(n) {
    const before = level()
    const add = Math.min(n, Math.max(0, 16 - mem.gain))
    if (add <= 0) return
    mem.gain += add
    mem.love += add
    saveMem()
    if (level() > before) {
      later(() => {
        dress()
        confetti(16)
        face('star', 2200)
        act('cheer', 1000)
        say(`我们现在是「${TITLES[level()]}」了！`, 3600, 3)
      }, 1400)
    } else if (k.menu) {
      drawMenu()
    }
  }

  function found(key) {
    if (mem.eggs[key]) return false
    mem.eggs[key] = 1
    saveMem()
    love(3)
    sparkle()
    const n = EGGS.filter(e => mem.eggs[e]).length
    later(() => {
      say(
        n >= EGGS.length
          ? '（悄悄说：彩蛋全被你找到了，你是最懂我的人。）'
          : `（悄悄说：这是第 ${n} 个彩蛋，一共 ${EGGS.length} 个。）`,
        3200,
        1,
      )
    }, 3000)
    return true
  }

  function dress() {
    const acc = k.director ? 'beret' : dayAcc
    if (acc) root.dataset.acc = acc
    else delete root.dataset.acc
    root.dataset.lv = String(level())
  }

  // ---- 表情、气泡与动作
  function face(name, ms) {
    k.eyes = name
    k.eyesUntil = ms ? now() + ms : 0
  }
  function mouth(name, ms) {
    k.mouth = name
    k.mouthUntil = now() + ms
  }
  function say(text, ms, prio = 2, opt) {
    const t = now()
    if (k.away || stageHidden()) return false
    // 宿主 Agent 正在思考或执行工具且非陪聊态时，避免低优先级自绘气泡与宿主气泡重叠
    if (!companionMode && prio <= 1 && (agentState?.thinking || agentState?.phase === 'thinking' || agentState?.phase === 'tool')) {
      return false
    }
    if (prefs.quiet && prio <= 1 && !opt?.perf) return false
    if (k.perf && !opt?.perf) {
      if (k.perf.auto && prio >= 2) stopAutoQuote()
      else {
        if (prio >= 2) k.deferSay = { text, ms, prio, opt }
        return false
      }
    }
    if (t < k.talkUntil && prio < k.talkPrio && !opt?.perf) return false
    if (prio <= 1 && t - k.lastChat < 3000) return false
    const chars = Array.from(text)
    for (const key in bmemo) delete bmemo[key]
    // App 端禁止气泡按钮拦截底层触摸，仅在 Web 端显示可点击气泡动作按钮
    const effectiveAct = nativeStage ? null : (opt?.act || null)
    bubble.className = 'mcgk-bubble on'
      + (opt?.st ? ' st' : '')
      + (opt?.bad ? ' bad' : '')
      + (opt?.prog ? ' prog' : '')
      + (effectiveAct ? ' act' : '')
      + (opt?.perf ? ' warm' : '')
    bubbleQ.textContent = opt?.by || ''
    flag('qt', !!opt?.perf)
    bubbleAct = effectiveAct
    bubbleBtn.textContent = bubbleAct ? `${bubbleAct.label} ›` : ''
    k.said = chars
    k.typed = reduced ? chars.length : 0
    k.typeAt = t
    bubbleShown.textContent = reduced ? text : ''
    bubbleGhost.textContent = reduced ? '' : text
    live.textContent = text
    k.bubbleW = bubble.offsetWidth
    k.bubbleH = bubble.offsetHeight
    k.talkPrio = prio
    k.lastChat = t
    k.typeEnd = t + (reduced ? 900 : chars.length * CHAR_MS)
    k.talkUntil = t + Math.max(ms || clamp(1000 + chars.length * 120, 1900, 5200), bubbleAct ? 6500 : 0)
    return true
  }
  function hush() {
    if (k.perf) return
    k.talkUntil = 0
    k.typeEnd = 0
    bubbleAct = null
  }
  function clap() { k.clapAt = now() }
  function kick(amount) { k.squashV += amount }
  function walk(x, cb) {
    k.onArrive = cb || null
    if (reduced && k.mode === 'idle') {
      k.x = x
      k.target = null
      if (cb) {
        k.onArrive = null
        cb()
      }
    } else {
      k.target = x
    }
  }
  function go(x) {
    if (!k.perched) walk(clamp(x, 4, Math.max(4, maxX() - 4)))
  }
  function hopTo(x) {
    if (!reduced && !prefs.stay && k.mode === 'idle' && !k.perched && !k.act) {
      walk(clamp(x - SIZE / 2, 4, maxX() - 4))
    }
  }
  function look(target, ms) {
    k.lookAt = target
    later(() => { if (k.lookAt === target) k.lookAt = null }, ms)
  }
  function act(name, dur, o) {
    if (reduced) {
      o?.end?.()
      return false
    }
    k.act = { name, t0: now(), dur, ...(o || {}) }
    k.target = null
    return true
  }
  function once(key, ms) {
    const t = now()
    if (t - (k.seen[key] ?? -1e9) < ms) return false
    k.seen[key] = t
    return true
  }
  function sayOnce(key, ms, line, dur, prio) {
    if (now() - (k.seen[key] ?? -1e9) < ms) return false
    if (!say(line, dur, prio)) return false
    k.seen[key] = now()
    return true
  }

  const lv0 = level()
  const GREET = firstMeet
    ? '嗨，我是咔嗒，片场场记。以后封面的事交给我盯着。'
    : hour < 6
      ? '这么晚还在调封面？我陪你熬。'
      : hour < 11
        ? pick(['早！今天也拍几条好封面。', '早安，场记板擦好了。'])
        : hour >= 22
          ? '夜场开始了，我在。'
          : lv0 >= 2
            ? pick(['搭档来啦！今天拍哪个库？', '你来了！我刚把黑板擦干净。'])
            : '嗨，我是咔嗒，今天拍点什么？'

  // ---- Vue 工坊页面与看台检测（同时兼容 V3 Vue `.mcg-shell` 与旧版 `.mcg`）
  const page = () => doc.querySelector('.mcg-shell, .mcg:not(.mcg-form)')
  function openTab(name) {
    const pg = page()
    if (!pg) return
    const vueTab = pg.querySelector(`[data-mcg-tab="${name}"]`)
    if (vueTab) {
      vueTab.click()
      return
    }
    pg.querySelector(`label[for="mcg-tab-${name}"]`)?.click()
  }

  let reelEl = null
  let reelScroller = null
  function findReel() {
    const el = doc.querySelector('.mcg-reel')
    reelEl = el
    reelScroller = null
    if (!el) return
    for (let p = el.parentElement; p && p !== doc.body; p = p.parentElement) {
      const o = host.getComputedStyle(p).overflowY
      if ((o === 'auto' || o === 'scroll') && p.scrollHeight > p.clientHeight + 4) {
        reelScroller = p
        break
      }
    }
  }

  function perch() {
    const el = reelEl
    if (!el?.isConnected) return null
    const o = el.getBoundingClientRect()
    const c = el.querySelector('.mcg-frame')?.getBoundingClientRect()
    const r = c && c.height ? { left: o.left + 16, right: o.right - 16, top: c.top, width: o.width - 32, height: c.height } : o
    if (r.width < SIZE * 2.2 || r.height < 20) return null
    if (r.top < SIZE * 0.86 || r.top > host.innerHeight - GROUND - SIZE * 1.7) return null
    if (reelScroller?.isConnected && r.top < reelScroller.getBoundingClientRect().top - 1) return null
    const min = r.left - SIZE * 0.14
    const max = r.right - SIZE * 0.86
    if (max - min < SIZE * 0.5) return null
    return { min, max, y: host.innerHeight - GROUND - r.top - SIZE * 0.04, right: r.right }
  }

  function walkToCard(f) {
    const pr = perch()
    if (!pr || !k.perched || k.mode !== 'idle' || k.drag || k.act) return
    if (!f?.isConnected) return
    const r = f.getBoundingClientRect()
    if (!r.width) return
    look(f, 6000)
    walk(clamp(r.left + r.width / 2, pr.min + 10, pr.max - 10))
  }

  // ---- 状态同步（总线即时推 + 低频轮询兜底）
  let prior = ''
  let lastTs = 0
  let pollTimer = 0
  let ticks = 0
  let polling = false
  let lastRefreshAt = 0

  function pollIn(ms) {
    host.clearTimeout(pollTimer)
    pollTimer = host.setTimeout(poll, ms)
  }

  function refreshState(force = false) {
    const t = now()
    if (!force && t - lastRefreshAt < 1500) return
    lastRefreshAt = t
    poll()
  }

  function apply(s) {
    if (!s || typeof s !== 'object') return
    const ts = +s.ts || 0
    if (ts && ts < lastTs) return
    if (ts > lastTs) lastTs = ts

    const failedLibraries = Array.isArray(s.failedLibraries)
      ? s.failedLibraries.map(x => String(x || '').trim()).filter(Boolean).slice(0, 5)
      : (Array.isArray(k.state.failedLibraries) ? k.state.failedLibraries : [])
    const c = {
      enabled: s.enabled !== false,
      noServer: !!s.noServer,
      running: !!s.running,
      done: +s.done || 0,
      total: +s.total || 0,
      failed: +s.failed || 0,
      failedLibraries,
      style: String(s.style ?? k.state.style ?? ''),
      styleIndex: +(s.styleIndex ?? k.state.styleIndex ?? 1) || 1,
      styleVariant: String(s.styleVariant ?? k.state.styleVariant ?? 'animated'),
      library: String(s.library || ''),
      lastRunText: String(s.lastRunText ?? k.state.lastRunText ?? ''),
      lastMessage: String(s.lastMessage ?? k.state.lastMessage ?? ''),
      auto: !!s.auto,
    }
    const key = JSON.stringify(c)
    if (key === prior) return
    const first = prior === ''
    const t = now()
    const lib = c.library ? `《${c.library.slice(0, 14)}》` : ''
    prior = key
    k.state = c

    if (c.running && !k.wasRunning) {
      k.runTotal = 0
      k.lastDone = c.done
      k.lastProgress = t
      k.doneLibs = []
      k.curLib = c.library
      if (k.mode === 'sleep') wake()
      clap()
      face('wow', 600)
      pollIn(RUNNING_POLL_MS)
      say(
        c.auto ? `有新片入库，我去补拍${lib || '封面'}。` : lib ? `Action！先拍${lib}。` : 'Action！开拍啦。',
        null,
        3,
        { st: 1, prog: 1 },
      )
    } else if (c.running) {
      if (c.library && c.library !== k.curLib) {
        if (k.curLib) {
          k.doneLibs.push(k.curLib)
          quoteForCover()
        }
        k.curLib = c.library
        const activeCell = !nativeStage ? doc.querySelector('.mcg-frame[data-now]') : null
        if (activeCell) {
          later(() => walkToCard(activeCell), 430)
        }
      }
      if (c.total && c.done !== k.lastDone && t - (k.lastProgress || 0) > 2000) {
        k.lastProgress = t
        k.lastDone = c.done
        say(`第 ${c.done} / ${c.total} 条${lib ? `，在拍${lib}` : ''}`, 2200, 3, { st: 1, prog: 1 })
        if (Math.random() < 0.5) clap()
      }
    }

    if (c.running) k.runTotal = Math.max(k.runTotal, c.total)
    if (k.wasRunning && !c.running) {
      if (k.mode === 'sleep') wake()
      k.doneLibs = []
      k.curLib = ''
      if (!c.failed && k.runTotal > 1) quoteForCover()
      if (c.failed) {
        face('sad', 2600)
        sweat()
        const failedHint = c.failedLibraries.length ? `（${c.failedLibraries.slice(0, 2).join('、')}）` : ''
        say(`这次有 ${c.failed} 条 NG${failedHint}。`, null, 3, {
          st: 1,
          bad: 1,
          act: page()
            ? { label: '看是哪个库', run: () => openTab('libraries') }
            : { label: '让助手排查', run: () => void runQuickAction('retry_failed') },
        })
      } else {
        const n = k.runTotal
        clap()
        later(() => {
          face('star', 1900)
          kick(-1.6)
          confetti(14)
          act('cheer', 1000)
          love(1)
          say(n > 1 ? `Cut！${n} 个库的封面全部一条过。` : 'Cut！封面一条过。', null, 3, {
            st: 1,
            act: page() && { label: '看成品', run: () => openTab('history') },
          })
        }, 320)
      }
    }

    if (first && !c.running) {
      if (c.noServer) later(() => say('先在设置里选个媒体服务器，我才能开拍。', 4200, 3), 2600)
      else if (!c.enabled) later(() => say('插件还没启用，打开开关我就开工。', 3800, 3), 2600)
    }

    k.wasRunning = c.running
    if (k.menu) drawMenu()
  }

  function sync() {
    if (!k.alive) return
    if (!nativeStage) {
      const route = location.pathname + location.hash
      if (route !== k.route) {
        const firstRoute = !k.route
        k.route = route
        if (!firstRoute && !page()) {
          const hit = ROUTES.find(([re]) => re.test(route))
          if (hit) later(() => sayOnce(`route${hit[1]}`, 60000, hit[1], 2800, 1), 600)
        }
      }
      findReel()
    }
    if (ticks++ % 5 === 0) surroundings()
    later(sync, nativeStage ? 1000 : 500)
  }

  function poll() {
    if (!k.alive) return
    if (doc.hidden || agentState?.pageVisible === false) {
      pollIn(5000)
      return
    }
    if (polling) return
    polling = true
    Promise.resolve()
      .then(() => stage.loadState?.())
      .then(state => {
        if (k.alive && state) apply(state)
      })
      .catch(() => {})
      .finally(() => {
        polling = false
        if (k.alive) pollIn(k.state.running ? RUNNING_POLL_MS : IDLE_POLL_MS)
      })
  }

  function surroundings() {
    let light = !host.matchMedia('(prefers-color-scheme: dark)').matches
    if (!nativeStage) {
      const rootEl = doc.documentElement
      const appEl = doc.querySelector('.v-application')
      let resolved = null
      for (const attr of ['data-glass-color-scheme', 'data-color-scheme', 'data-theme']) {
        const val = String(rootEl?.getAttribute(attr) || doc.body?.getAttribute(attr) || '').toLowerCase()
        if (val === 'light') { resolved = true; break }
        if (val === 'dark') { resolved = false; break }
      }
      if (resolved === null && appEl) {
        if (appEl.classList.contains('v-theme--light')) resolved = true
        else if (appEl.classList.contains('v-theme--dark')) resolved = false
      }
      if (resolved === null) {
        const cs = host.getComputedStyle(appEl || doc.body || rootEl)
        const scheme = String(cs.colorScheme || '').trim().toLowerCase()
        if (scheme === 'light' || scheme.startsWith('light ')) resolved = true
        else if (scheme === 'dark' || scheme.startsWith('dark ')) resolved = false
      }
      if (resolved === null) {
        for (let el = appEl || doc.body, i = 0; el && i < 4; el = el.parentElement, i++) {
          const m = (host.getComputedStyle(el).backgroundColor || '').match(/^rgba?\(([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+))?/)
          if (m && (m[4] === undefined || +m[4] > 0.5)) {
            resolved = (0.2126 * m[1] + 0.7152 * m[2] + 0.0722 * m[3]) / 255 > 0.55
            break
          }
        }
      }
      if (resolved === null) {
        const onSurf = String(host.getComputedStyle(appEl || doc.body || rootEl).getPropertyValue('--v-theme-on-surface') || '').trim()
        const m = onSurf.match(/^([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)$/)
        if (m) resolved = (0.2126 * m[1] + 0.7152 * m[2] + 0.0722 * m[3]) / 255 < 0.45
      }
      if (resolved !== null) light = resolved
    }
    if (agentState?.theme) light = agentState.theme === 'light'
    flag('on-light', light)
    if (k.light !== null && k.light !== light && k.mode === 'idle') {
      if (light) {
        face('squeeze', 1600)
        say('好亮！谁把灯打开了。', 2200, 1)
      } else {
        face('star', 1600)
        say('关灯——放映开始。', 2200, 1)
      }
    }
    k.light = light

    let ground = 6
    const viewport = agentState?.viewport
    const dockBounds = agentState?.dock?.bounds
    if (viewport) {
      ground = Math.max(ground, (viewport.safeArea?.bottom || 0) + 6, viewport.keyboardInset || 0)
      if (dockBounds?.height && dockBounds.y >= 0) {
        ground = Math.max(ground, (viewport.height || host.innerHeight) - dockBounds.y + 6)
      }
      ground = clamp(ground, 6, Math.max(6, host.innerHeight - SIZE - 8))
    }
    if (!nativeStage) {
      for (const nav of doc.querySelectorAll('.footer-nav-card,.v-bottom-navigation')) {
        const r = nav.getBoundingClientRect()
        if (r.height > 0 && r.height < 140 && r.bottom >= host.innerHeight - 40 && host.getComputedStyle(nav).visibility !== 'hidden') {
          ground = Math.max(ground, Math.round(host.innerHeight - r.top) + 4)
        }
      }
    }
    if (ground !== GROUND) {
      GROUND = ground
      root.style.bottom = `${ground}px`
      if (parked) reportAnchor(true)
    }
    if (!parked && !companionMode && k.mode === 'idle' && k.target === null && !k.drag && !k.perched && !k.act && k.y === 0 && maxX() > 0 && k.x >= 0) {
      const p = +(k.x / maxX()).toFixed(3)
      if (Math.abs(p - layout.pos) > 0.02) {
        layout.pos = p
        savePrefs()
      }
    }
  }

  // ---- 右键/长按菜单与封面副驾快捷动作
  function resetMenuAutoClose() {
    host.clearTimeout(menuAutoCloseTimer)
    if (!nativeStage || !k.menu) return
    // App 端无操作 15 秒自动收起菜单，避免遗留菜单挡住底层 MP 按钮
    menuAutoCloseTimer = host.setTimeout(() => {
      if (k.alive && k.menu) closeMenu()
    }, 15000)
  }

  function renderEggsDrawer() {
    eggsBox.classList.toggle('on', eggsOpen)
    bond.setAttribute('aria-expanded', String(eggsOpen))
    if (!eggsOpen) return
    const clueKey = nativeStage ? 'mobile' : 'desktop'
    eggsBox.innerHTML = EGG_HINTS.map(entry => {
      const unlocked = Boolean(mem.eggs[entry.key])
      return `<div class="m-egg-row${unlocked ? ' done' : ''}"><i>${unlocked ? '✓' : '·'}</i><span><b>${entry.name}</b>${unlocked ? '已解锁' : entry[clueKey]}</span></div>`
    }).join('')
  }

  function drawMenu() {
    const lv = level()
    const foundCount = EGGS.filter(e => mem.eggs[e]).length
    bond.children[0].textContent = TITLES[lv]
    bond.children[1].innerHTML = `<u>${'♥'.repeat(lv + 1)}</u>${'♥'.repeat(4 - lv)}`
    bond.children[2].textContent = `彩蛋 ${foundCount}/${EGGS.length} ${eggsOpen ? '▴' : '▾'}`
    bond.title = `认识第 ${met + 1} 天。点击展开/收起彩蛋线索`
    renderEggsDrawer()

    if (styleTagEl) {
      styleTagEl.textContent = k.state.style ? `· ${k.state.style}` : ''
    }

    const running = Boolean(k.state.running)
    taskBox.classList.toggle('on', running)
    if (running) {
      const done = +k.state.done || 0
      const total = +k.state.total || 0
      taskLibEl.textContent = k.state.library ? `正在拍《${k.state.library}》` : '正在生成封面…'
      taskPctEl.textContent = total > 0 ? `${done}/${total}` : '进行中'
      taskBarEl.style.width = `${total > 0 ? clamp((done / total) * 100, 4, 100).toFixed(0) : 25}%`
    }

    const showQuick = !running && stage?.canManage !== false && typeof stage?.quickAction === 'function' && k.state.enabled !== false && !k.state.noServer
    quickBox.classList.toggle('hidden', !showQuick)
    if (showQuick) {
      quickGenBtn.disabled = quickBusy
      quickGenBtn.textContent = quickBusy ? '提交中…' : '拍全部封面'
      const hasFailed = (k.state.failedLibraries?.length || 0) > 0 || (k.state.failed || 0) > 0
      quickSecondBtn.disabled = quickBusy
      quickSecondBtn.classList.toggle('warn', hasFailed)
      quickSecondBtn.dataset.mode = hasFailed ? 'retry_failed' : 'rotate'
      quickSecondBtn.textContent = hasFailed ? `排查失败(${k.state.failed || k.state.failedLibraries.length})` : '轮换风格'
    }

    const pb = menu.querySelector('[data-act=perch]')
    if (pb) {
      const can = k.perched || (!!perch() && k.mode === 'idle')
      pb.disabled = !can
      pb.innerHTML = `${k.perched ? ICON_DOWN : ICON_UP}<span>${k.perched ? '下来' : '上看台'}</span>`
      pb.title = k.perched ? '从封面上跳下来' : can ? '跳到页头那排封面上坐着' : '打开插件详情页、页头有那排封面时才上得去'
    }
    const toggleAttribute = nativeStage ? 'aria-pressed' : 'aria-checked'
    menu.querySelector('[data-act=quiet]').setAttribute(toggleAttribute, String(prefs.quiet))
    menu.querySelector('[data-act=stay]').setAttribute(toggleAttribute, String(prefs.stay))
    menu.querySelectorAll('[data-size]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.size === layout.size)))
  }

  function layoutMenuBounds() {
    const headroom = host.innerHeight - GROUND - k.y - SIZE
    menu.style.maxHeight = ''
    k.menuBelow = headroom < menu.offsetHeight + 16 && GROUND + k.y > headroom
    menu.classList.toggle('below', k.menuBelow)
    menu.style.maxHeight = `${Math.max(60, (k.menuBelow ? GROUND + k.y : headroom) - 16)}px`
    menu.style.overflowY = 'auto'
    root.style.setProperty('--mcgk-mh', `${menu.offsetHeight}px`)
    placeMenu()
  }

  function openMenu() {
    if (parked) undock()
    if (k.menu || k.away || stageHidden()) return
    if (k.mode === 'sleep') wake()
    stopAutoQuote()
    k.menu = true
    k.target = null
    k.act = null
    k.sulkUntil = 0
    if (k.eyes === 'back') face('open')
    drawMenu()
    menu.classList.add('on')
    layoutMenuBounds()
    hush()
    touched()
    resetMenuAutoClose()
    reportAnchor(true)
  }

  function closeMenu() {
    host.clearTimeout(menuAutoCloseTimer)
    menuAutoCloseTimer = 0
    if (!k.menu) return
    k.menu = false
    eggsOpen = false
    eggsBox.classList.remove('on')
    menu.classList.remove('on')
    k.nextAct = now() + 4000
    reportAnchor(true)
  }

  function placeMenu() {
    const width = menu.offsetWidth
    menu.style.left = `${(clamp(cx() - width / 2, 8, Math.max(8, host.innerWidth - width - 8)) - k.x).toFixed(1)}px`
  }

  function setSize(key) {
    if (!SIZES[key] || key === layout.size) return
    const center = k.x + SIZE / 2
    layout.size = key
    SIZE = SIZES[key]
    root.style.setProperty('--mcgk-s', `${SIZE}px`)
    k.x = clamp(center - SIZE / 2, 0, maxX())
    kick(key === 's' ? 1.6 : -1.6)
    face('happy', 1200)
    say(key === 's' ? '缩小！这样更不挡路。' : key === 'l' ? '变大！看得更清楚了吧。' : '还是这个个头顺眼。', 2200, 3)
  }

  async function runQuickAction(action) {
    if (quickBusy || typeof stage?.quickAction !== 'function') return
    quickBusy = true
    if (k.menu) drawMenu()
    try {
      const res = await stage.quickAction(action, {
        failedLibraries: k.state.failedLibraries || [],
        style: k.state.style || '',
      })
      if (!k.alive) return
      if (action === 'retry_failed') return
      if (res?.success) {
        stage?.haptic?.('success')
        clap()
        face('star', 1600)
        say(res.message || (action === 'stop' ? 'Cut！正在收工。' : '收到，这就去办！'), 2800, 3, { st: 1 })
        later(() => refreshState(true), 600)
      } else {
        face('sad', 1800)
        sweat()
        say(res?.message || '操作没成功，可以打开助手帮我看看。', 3200, 3, { st: 1, bad: 1 })
      }
    } finally {
      quickBusy = false
      if (k.alive && k.menu) drawMenu()
    }
  }

  function doPetting(fast = false) {
    const t = now()
    k.lastPet = t
    k.petDist = 0
    k.petStart = t
    touched()
    if (t < k.sulkUntil) {
      k.sulkUntil = 0
      face('happy', 1800)
      kick(-1)
      say('……好吧，原谅你了。')
      return
    }
    if (fast) {
      face('happy', 1500)
      k.sway = t
      kick(-0.6)
      k.shyUntil = t + 1500
      say(pick(['哈哈哈好痒！', '停停停——痒！']), 1500)
      return
    }
    k.petRun = k.petRun.filter(x => t - x < 18000)
    k.petRun.push(t)
    puff('heart', 2)
    love(1)
    k.shyUntil = t + 1900
    if (k.petRun.length >= 4 && !k.state.running && !k.act) {
      k.petRun = []
      face('sleepy', 2600)
      say('好舒服……眼皮好重……', 2400)
      later(() => {
        if (k.mode === 'idle' && !k.drag && !k.menu) {
          k.mode = 'sleep'
          k.act = null
          k.target = null
          face('sleep')
          k.sleepTalk = now() + rand(12000, 24000)
          found('lullaby')
        }
      }, 2400)
    } else {
      face(Math.random() < 0.4 ? 'love' : 'happy', 1800)
      kick(-0.9)
      say(pick(PET_LINES))
    }
  }

  function onMenu(e) {
    const b = e.target.closest?.('button')
    if (!b || b.disabled) return
    e.stopPropagation()
    touched()
    resetMenuAutoClose()
    const what = b.dataset.act
    if (what === 'eggs') {
      eggsOpen = !eggsOpen
      drawMenu()
      layoutMenuBounds()
      reportAnchor(true)
      return
    }
    if (what === 'quick-generate') {
      closeMenu()
      void runQuickAction('generate')
      return
    }
    if (what === 'quick-stop') {
      closeMenu()
      void runQuickAction('stop')
      return
    }
    if (what === 'quick-second') {
      const mode = b.dataset.mode || 'rotate'
      closeMenu()
      void runQuickAction(mode)
      return
    }
    if (what === 'pet') {
      closeMenu()
      stage?.haptic?.('light')
      doPetting(false)
      return
    }
    if (what === 'assistant') {
      closeMenu()
      stage?.open()
      return
    }
    if (what === 'stylist') {
      closeMenu()
      stage?.askStylist?.()
      return
    }
    if (what === 'dismiss') {
      closeMenu()
      return
    }
    if (b.dataset.size) setSize(b.dataset.size)
    else if (what === 'feed') { closeMenu(); feed(); return }
    else if (what === 'dance') { closeMenu(); dance(); return }
    else if (what === 'recite') { closeMenu(); haltPerf(); void recite(); return }
    else if (what === 'perch') { closeMenu(); if (k.perched) hopDown(); else leapUp(); return }
    else if (what === 'quiet') {
      prefs.quiet = !prefs.quiet
      face(prefs.quiet ? 'open' : 'happy', 1400)
      say(prefs.quiet ? '好，我只在开拍和收工的时候出声。' : '解除静音！憋坏我了。', 2600, 3)
    } else if (what === 'stay') {
      prefs.stay = !prefs.stay
      k.target = null
      say(prefs.stay ? '收到，我就站这儿不乱跑。' : '可以到处走啦～', 2400, 3)
      if (!prefs.stay) kick(-1)
    } else if (what === 'leave') {
      closeMenu()
      dock(k.x + SIZE / 2 < host.innerWidth / 2 ? -1 : 1)
      return
    }
    savePrefs()
    drawMenu()
  }

  function onOutside(e) {
    k.downAt = now()
    if (k.menu && !e.target?.closest?.('.mcgk')) closeMenu()
  }

  // ---- 投喂、跳舞、上看台
  function feed() {
    const t = now()
    if (k.away || k.mode === 'drag') return
    if (k.mode === 'sleep') wake()
    if (t < k.sulkUntil) {
      k.sulkUntil = 0
      face('open')
    }
    k.feeds = k.feeds.filter(x => t - x < 120000)
    touched()
    if (k.feeds.length >= 4) {
      face('squeeze', 1800)
      k.fat = Math.max(k.fat, 0.16)
      say(pick(['不行了……一粒都吃不下了。', '再吃拍板就合不上了！']), 2400, 2)
      found('full')
      return
    }
    k.feeds.push(t)
    k.target = null
    k.act = null
    face('wow', 900)
    const side = Math.random() < 0.5 ? -1 : 1
    const sx = clamp(cx() + side * rand(90, 150), 12, host.innerWidth - 12)
    const sy = topY() - rand(110, 160)
    const corn = emit('corn', sx, sy, { life: 760, size: 16, vr: side * -420, solid: 1 })
    if (!corn) {
      munched()
      return
    }
    k.lookAt = corn
    k.catchAt = t
    corn.path = (p, a) => {
      const tx = cx()
      const ty = topY() + SIZE * 0.14
      p.x = sx + (tx - sx) * a
      p.y = sy + (ty - sy) * a - Math.sin(a * Math.PI) * 64
    }
    corn.done = () => {
      if (k.lookAt === corn) k.lookAt = null
      if (k.alive) munched()
    }
  }

  function munched() {
    const n = k.feeds.length
    clap()
    kick(1.1)
    face('happy', 1700)
    act('munch', 1200)
    puff('heart', 1)
    love(1)
    say(
      n >= 4 ? '嗝——这是最后一粒，真的。' : pick(['接住了！', '爆米花！看片必备。', '咔嚓咔嚓……还要。', '是焦糖味的！']),
      1800,
      2,
    )
    if (n >= 4) k.fat = 0.16
  }

  function dance(ms) {
    if (k.away || k.mode === 'drag') return
    if (k.mode === 'sleep') wake()
    if (k.mode !== 'idle') return
    if (now() < k.sulkUntil) k.sulkUntil = 0
    touched()
    face('happy', ms || 3400)
    if (!act('dance', ms || 3400, { beat: -1 })) kick(-1.2)
    say(pick(['♪ 当当当～', '这段我练了很久！', '音乐，起！']), 1700, 2)
  }

  function leapUp() {
    const pr = perch()
    if (!pr || k.perched || k.mode !== 'idle' || k.away) return false
    k.lastPerch = now()
    k.act = null
    const tx = clamp(k.x, pr.min + 12, pr.max - 12)
    if (reduced) {
      k.x = tx
      k.y = k.base = pr.y
      k.perched = true
      k.perchLost = 0
      k.perchUntil = now() + rand(25000, 60000)
      k.sitAt = now()
      return true
    }
    const launch = () => act('crouch', 190, {
      end() {
        const p2 = perch()
        if (!p2 || k.mode !== 'idle' || k.drag) return
        k.leaping = true
        k.noPerch = false
        k.fromDrag = false
        k.mode = 'air'
        k.vx = 0
        k.vy = Math.sqrt(2 * G * (p2.y - k.y + SIZE * 0.32))
        face('happy', 1000)
        say(pick(['嘿咻！', '看我的——', '上去坐坐。']), 1000, 1)
      },
    })
    if (Math.abs(tx - k.x) > 6) walk(tx, launch)
    else launch()
    return true
  }

  function hopDown(cb) {
    if (!k.perched) return
    k.perched = false
    k.act = null
    k.noPerch = true
    k.mode = 'air'
    k.vy = 330
    k.vx = (Math.random() < 0.5 ? -1 : 1) * rand(40, 110)
    k.onLand = cb || null
    k.lastPerch = now()
  }

  function drop() {
    k.perched = false
    k.act = null
    k.noPerch = true
    k.mode = 'air'
    k.vx = 0
    k.vy = 0
    k.onLand = null
    face('wow', 900)
    k.lastPerch = now()
  }

  // ---- 台词按需懒加载
  let quotesCache = null
  let quotesLoading = null
  let bag = []

  async function loadQuotes() {
    if (quotesCache) return quotesCache
    if (!quotesLoading) {
      quotesLoading = import('./quotes.js').then(mod => {
        quotesCache = mod
        return mod
      })
    }
    return quotesLoading
  }

  function nextQuoteKey(keys) {
    if (!bag.length) {
      bag = keys.slice()
      for (let i = bag.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1))
        ;[bag[i], bag[j]] = [bag[j], bag[i]]
      }
    }
    return bag.pop()
  }

  function playScene(seg, tok) {
    const chars = Array.from(seg.t || '')
    if (k.perfTok !== tok) return
    if (seg.face) face(seg.face, 1800)
    k.gesture = { name: seg.g || '', until: now() + 2200 }
    if (!seg.keep) k.target = null
    say(seg.t, seg.ms ?? clamp(1100 + chars.length * 150, 1900, 6000), 3, { perf: 1, by: seg.by })
    if (seg.fx) {
      later(() => {
        if (k.perfTok === tok) runQuoteFx(seg.fx)
      }, 260)
    }
  }

  async function recite(key, auto = false) {
    if (k.away || k.mode === 'drag' || k.mode === 'air') return false
    if (k.perf) {
      if (k.quoteQueue.length < 2) k.quoteQueue.push(key || '')
      return false
    }
    const mod = await loadQuotes().catch(() => null)
    if (!k.alive || !mod || k.perf) return false
    if (k.mode === 'sleep') wake()
    const { LINES, QUOTE_KEYS } = mod
    const name = key && LINES[key] ? key : nextQuoteKey(QUOTE_KEYS)
    const line = LINES[name]
    if (!line) return false
    if (name === 'fly' && k.perched) {
      later(() => {
        if (k.perched && k.alive) {
          hopDown()
          later(() => leapUp(), 1500)
        }
      }, 1500)
    }
    const segs = line.segs.map(([t, faceName, g, o]) => ({ t, face: faceName, g, by: line.by, ...(o || {}) }))
    const tok = ++k.perfTok
    const startedAt = now()
    k.perf = { key: name, by: line.by, at: startedAt, tok, pending: segs, due: startedAt, endAt: 0, auto }
    k.nextAutoQuote = startedAt + rand(90000, 150000)
    foundPerf(name)
    return true
  }

  function tryAutoQuote(time) {
    if (time < k.nextAutoQuote || prefs.quiet || doc.hidden || agentState?.pageVisible === false || agentState?.panelOpen || agentState?.thinking) return
    if (k.away || parked || k.drag || k.menu || k.act || k.perf || k.perched || k.leaping || k.target !== null || k.quoteQueue.length || k.state.running || k.showUntil) return
    if ((k.mode !== 'idle' && k.mode !== 'sleep') || time < k.sulkUntil || time < k.talkUntil || time - k.lastChat < 3000 || time - k.downAt < 3000) return
    void recite(undefined, true)
  }

  function stepPerf(t) {
    const p = k.perf
    if (!p || k.perfTok !== p.tok) return
    if (t < p.due) return
    const seg = p.pending.shift()
    if (seg) {
      playScene(seg, p.tok)
      const length = Array.from(seg.t || '').length
      const typing = reduced ? 0 : (length - 1) * CHAR_MS
      const originalDue = Math.max(k.talkUntil, k.typeEnd + 520 + length * 70) + 120
      const typedAt = k.typeAt + typing
      p.due = p.pending.length ? typedAt + (originalDue - typedAt) / QUOTE_SWITCH_SPEED : originalDue
      return
    }
    p.endAt ||= t
    if (t > Math.max(p.endAt, k.talkUntil) + 1100) endPerf(p.tok)
  }

  function endPerf(tok) {
    if (k.perfTok !== tok || !k.perf) return
    k.perf = null
    flag('qt', false)
    bubbleQ.textContent = ''
    const queued = k.quoteQueue.shift()
    if (queued !== undefined) {
      later(() => { if (k.alive) void recite(queued || undefined) }, 420)
      return
    }
    const d = k.deferSay
    k.deferSay = null
    if (d) later(() => { if (k.alive && !k.perf) say(d.text, d.ms, d.prio, d.opt) }, 1500)
  }

  function quoteForCover() {
    if (k.perf) {
      if (k.quoteQueue.length < 2) k.quoteQueue.push('')
      return
    }
    void recite()
  }

  function meteor() {
    const sx = rand(60, host.innerWidth * 0.3)
    const sy = rand(40, 160)
    found('moon')
    for (let i = 0; i < 9; i++) {
      later(() => emit('spark', sx + (host.innerWidth * 0.5 - sx) * (i / 9), sy + i * 9, {
        vx: 120, vy: -40, life: 900, size: rand(8, 15), vr: 80,
      }), i * 90)
    }
    face('wow', 3000)
    k.lookAt = { x: sx + host.innerWidth * 0.4, y: sy, until: now() + 3200 }
    later(() => { void recite('miracle') }, 1800)
  }

  function foundPerf(name) {
    if (!mem.eggs.cite) {
      mem.eggs.cite = 1
      saveMem()
      love(2)
    }
    if (name === 'name' && !mem.eggs.name) found('name')
    if (name === 'fly' && !mem.eggs.fly) found('fly')
  }

  function haltPerf() {
    k.perfTok++
    k.perf = null
    k.gesture = null
    flag('qt', false)
    bubbleQ.textContent = ''
  }

  function stopAutoQuote() {
    if (!k.perf?.auto) return
    haltPerf()
    hush()
  }

  function showtime() {
    if (k.away || k.mode === 'drag') return
    if (k.mode === 'sleep') wake()
    if (k.mode !== 'idle') return
    k.showUntil = now() + 5400
    dim.classList.add('on')
    clap()
    face('star', 1300)
    found('action')
    later(() => {
      say('Action！', 1500, 3)
      act('dance', 3800, { beat: -1 })
    }, 380)
    later(endShow, 5400)
  }

  function endShow() {
    if (!k.showUntil) return
    k.showUntil = 0
    dim.classList.remove('on')
    if (k.mode === 'idle') {
      k.act = null
      act('bow', 1100)
    }
    face('happy', 1600)
    say(pick(['谢谢，谢谢大家！', 'Cut！这条过了。']), 2200, 2)
  }

  function director() {
    k.director = !k.director
    prefs.director = k.director
    savePrefs()
    dress()
    if (k.mode === 'sleep') wake()
    clap()
    if (k.director) {
      face('star', 1800)
      say('导演模式！从现在起，我说 Action 才能动。', 3200, 3)
      found('konami')
    } else {
      face('happy', 1400)
      say('导演下班，我还是当场记自在。', 2600, 3)
    }
  }

  // ---- 拖拽、停靠与指针交互（含严格平衡的 pet.setInteracting 与移动端三态防误触）
  function cancelDrag() {
    if (k.drag) onUp({ pointerId: k.drag.id, type: 'pointercancel' })
    setInteracting(false)
  }

  function dockY() {
    const maxBottomOffset = Math.max(
      0,
      host.innerHeight - GROUND - SIZE - (agentState?.viewport?.safeArea?.top || 0) - 8,
    )
    return clamp(nativeStage ? 26 : 10, 0, maxBottomOffset)
  }

  function dockOffsetX(side) {
    // App 端停靠更贴边，最小化露出面积避免遮挡页面按钮或与边缘操作冲突
    const factor = nativeStage ? 0.56 : 0.46
    return side < 0 ? -SIZE * factor : maxX() + SIZE * factor
  }

  function dock(side, silent = false) {
    closeMenu()
    const normSide = side < 0 ? -1 : 1
    parked = normSide
    if (layout.dock !== normSide) {
      layout.dock = normSide
      if (!silent) savePrefs()
    }
    k.mode = 'idle'
    k.target = null
    k.act = null
    k.perched = false
    k.spin = 0
    k.vx = 0
    k.vy = 0
    stopAutoQuote()
    k.dir = -normSide
    k.x = dockOffsetX(normSide)
    k.y = dockY()
    k.tilt = 0
    k.squash = k.squashV = 0
    root.dataset.dock = normSide < 0 ? 'left' : 'right'
    face('wink')
    mouth('cat', 1200)
    hush()
    bubble.classList.remove('on')
    reportAnchor(true)
  }

  function undock(silent = false) {
    if (!parked) return
    const side = parked
    parked = 0
    if (layout.dock !== 0) {
      layout.dock = 0
      if (!silent) savePrefs()
    }
    delete root.dataset.dock
    k.x = side < 0 ? 8 : Math.max(0, maxX() - 8)
    k.y = 0
    k.mode = 'idle'
    k.nextAct = now() + 3500
    face('happy', 1000)
    if (!reduced) act('peek', 650)
    reportAnchor(true)
  }

  function onStageKey(event) {
    if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
      event.preventDefault()
      openMenu()
      menu.querySelector('button:not(:disabled)')?.focus()
      return
    }
    const shift = { ArrowLeft: [-15, 0], ArrowRight: [15, 0], ArrowUp: [0, 15], ArrowDown: [0, -15] }[event.key]
    if (!shift) return
    if (parked) undock()
    event.preventDefault()
    event.stopPropagation()
    wake()
    k.mode = 'idle'
    k.target = null
    k.act = null
    k.perched = false
    k.x = clamp(k.x + shift[0], 0, maxX())
    k.y = clamp(k.y + shift[1], 0, Math.max(0, host.innerHeight - SIZE - GROUND))
  }

  function triggerRoll(dirn = 1) {
    if (k.mode !== 'idle' || k.act || k.menu || reduced || now() <= k.sulkUntil || !once('roll', 1300)) return false
    touched()
    face('happy', 1300)
    act('roll', 820, {
      dir: dirn || 1,
      end() {
        k.spin = 0
        kick(0.9)
        say(pick(['骨碌碌——', '再来一圈？', '场记板也是会打滚的。']), 1500, 2)
        found('roll')
      },
    })
    return true
  }

  function triggerSpin() {
    if (k.mode !== 'idle' || k.menu || reduced || now() <= k.sulkUntil) return false
    k.act = null
    k.target = null
    k.mode = 'spin'
    k.spin = 0
    k.vx = 0
    k.vy = 520
    k.y += 1
    face('happy', 1200)
    touched()
    return true
  }

  function onDown(e) {
    const handle = e.target.closest?.('.k-hit')
    if ((e.pointerType === 'mouse' && e.button !== 0) || !handle || k.drag) return
    e.preventDefault()
    e.stopPropagation()
    wake()
    stopAutoQuote()
    const isTouch = nativeStage || e.pointerType === 'touch'
    const d = (k.drag = {
      id: e.pointerId,
      captureEl: handle,
      isTouch,
      sx: e.clientX,
      sy: e.clientY,
      ox: k.x,
      oy: k.y,
      moved: false,
      held: false,
      rubbing: false,
      rubDist: 0,
      rubReversals: 0,
      lastDx: 0,
      lastRubAt: 0,
      lx: e.clientX,
      ly: e.clientY,
      lt: now(),
      vx: 0,
      vy: 0,
      start: now(),
      sgn: 0,
    })
    d.press = host.setTimeout(() => {
      if (k.alive && k.drag === d && !d.moved && !d.rubbing) {
        d.held = true
        setInteracting(false)
        stage?.haptic?.('light')
        openMenu()
      }
    }, isTouch ? 420 : 580)
    root.classList.add('drag')
    try {
      handle.setPointerCapture?.(e.pointerId)
    } catch {
      // 部分移动端浏览器对 SVG 节点捕获抛错，依靠 document 捕获阶段监听兜底
    }
  }

  function onTouchMove(e) {
    if (k.drag && !k.drag.held && e.cancelable) {
      e.preventDefault()
    }
  }

  function onMove(e) {
    const p = { x: e.clientX, y: e.clientY }
    const t = now()
    const prev = k.mouse
    k.mouse = p
    k.lastInput = t
    k.cursorStill = t
    if (!nativeStage && k.mode === 'sleep' && Math.hypot(p.x - cx(), p.y - midY()) < 220) wake(true)

    const d = k.drag
    if (d && d.id === e.pointerId) {
      if (d.held) return
      const dt = Math.max(1, t - d.lt)
      const dx = p.x - d.lx
      const dy = p.y - d.ly
      d.vx = d.vx * 0.6 + (dx / dt) * 1000 * 0.4
      d.vy = d.vy * 0.6 + (dy / dt) * 1000 * 0.4
      d.lx = p.x
      d.ly = p.y
      d.lt = t

      // 移动端原地轻揉抚摸识别：在咔嗒本体半径内左右来回轻搓 -> 抚摸/转晕，不误拖起
      if (!d.moved && d.isTouch && !parked && !companionMode) {
        const distFromStart = Math.hypot(p.x - d.sx, p.y - d.sy)
        if (distFromStart < SIZE * 0.56) {
          d.rubDist += Math.abs(dx) + Math.abs(dy)
          if (Math.abs(dx) > 3) {
            const curDir = Math.sign(dx)
            if (d.lastDx && curDir !== d.lastDx) d.rubReversals++
            d.lastDx = curDir
          }
          if (d.rubReversals >= 2 && d.rubDist > 52) {
            d.rubbing = true
            host.clearTimeout(d.press)
            if (d.rubReversals >= 8 && d.rubDist > 260 && once('orbit', 12000)) {
              d.rubReversals = 0
              d.rubDist = 0
              face('dizzy', 3200)
              say('别转了别转了，我眼睛跟不上——', 2400)
              found('orbit')
            } else if (t - d.lastRubAt > 900) {
              d.lastRubAt = t
              stage?.haptic?.('light')
              doPetting(false)
            }
            return
          }
        }
      }

      const moveThreshold = d.isTouch ? 14 : 6
      if (!d.moved && !d.rubbing && Math.abs(p.x - d.sx) + Math.abs(p.y - d.sy) > moveThreshold) {
        d.moved = true
        setInteracting(true)
        host.clearTimeout(d.press)
        if (parked) undock()
        closeMenu()
        k.mode = 'drag'
        k.target = null
        k.act = null
        k.perched = false
        k.sulkUntil = 0
        face('wow', 500)
        say(pick(['哇——放我下来！', '飞起来了！', '慢点慢点！']), 1600)
      }
      if (d.moved) {
        k.x = clamp(d.ox + p.x - d.sx, -SIZE * 0.4, maxX() + SIZE * 0.4)
        k.y = clamp(d.oy - (p.y - d.sy), 0, Math.max(0, host.innerHeight - SIZE - GROUND))
        const sgn = Math.sign(d.vx)
        if (Math.abs(d.vx) > 750 && sgn !== d.sgn) {
          d.sgn = sgn
          k.shakes = k.shakes.filter(x => t - x < 1600)
          k.shakes.push(t)
          if (k.shakes.length >= 6 && once('shake', 8000)) {
            k.shakes = []
            face('dizzy', 3400)
            say('别摇了别摇了——粉笔灰都掉了！', 2400)
            for (let i = 0; i < 7; i++) {
              emit('dust', cx() + rand(-SIZE * 0.4, SIZE * 0.4), midY() + rand(-10, 20), {
                vx: rand(-40, 40), vy: rand(10, 50), g: 260, life: rand(600, 1000), size: rand(5, 9),
              })
            }
            found('shake')
          }
        }
        if (t - d.start > 4500 && sayOnce('hold', 15000, '抱够了没～放我下来嘛。', 2200)) face('love', 1500)
      }
      return
    }

    if (nativeStage) return

    const over = !!e.target?.closest?.('.mcgk')
    if (over && !k.hover && k.mode === 'idle' && !k.act && !k.menu && t > k.sulkUntil && once('hover', 9000)) {
      act('wiggle', 440)
      k.shyUntil = t + 1300
    }
    k.hover = over
    if (parked || !prev || k.mode !== 'idle' || k.menu) return

    const mx = cx()
    const my = midY()
    const dist = Math.hypot(p.x - mx, p.y - my)
    if (e.buttons === 0 && over) {
      if (t - k.petAt > 500) {
        k.petDist = 0
        k.petStart = t
      }
      k.petDist += Math.abs(p.x - prev.x) + Math.abs(p.y - prev.y)
      k.petAt = t
      if (k.petDist > 240 && (t - k.lastPet > 2600 || t < k.sulkUntil)) {
        const fast = t - k.petStart < 380
        doPetting(fast)
      }
      return
    }

    if (t < k.sulkUntil) return
    if (dist > 26 && dist < 300) {
      const ang = Math.atan2(p.y - my, p.x - mx)
      if (k.orbitLast !== null) {
        let da = ang - k.orbitLast
        if (da > Math.PI) da -= 2 * Math.PI
        if (da < -Math.PI) da += 2 * Math.PI
        if (t - k.orbitAt > 700 || (k.orbit && Math.sign(da) !== Math.sign(k.orbit) && Math.abs(da) > 0.2)) k.orbit = 0
        k.orbit += da
        k.orbitAt = t
      }
      k.orbitLast = ang
      if (Math.abs(k.orbit) > Math.PI * 4.6 && once('orbit', 12000)) {
        k.orbit = 0
        face('dizzy', 3200)
        say('别转了别转了，我眼睛跟不上——', 2400)
        found('orbit')
        return
      }
    } else {
      k.orbitLast = null
    }
    if (k.act || k.perched || companionMode) return

    const vy = p.y - prev.y
    if (!reduced && vy > 18 && dist < 110 && p.y < my && t - k.lastBonk > 6000) {
      k.lastBonk = t
      k.target = null
      k.mode = 'air'
      k.vy = 560
      k.vx = prefs.stay ? 0 : (p.x - mx) * 2
      face('happy', 900)
      say(pick(['嘿！', '顶！', '抓不到我～']), 1200)
      return
    }
    if (!reduced && !prefs.stay && Math.abs(p.x - prev.x) > 35 && p.y > host.innerHeight - 170 && once('chase', 9000)) {
      hopTo(p.x)
      say(pick(['等等我！', '追～', '别跑！']), 1300, 1)
    }
  }

  function onUp(e) {
    const d = k.drag
    if (!d || d.id !== e.pointerId) return
    k.drag = null
    setInteracting(false)
    host.clearTimeout(d.press)
    root.classList.remove('drag')
    try {
      if (d.captureEl?.hasPointerCapture?.(e.pointerId)) d.captureEl.releasePointerCapture(e.pointerId)
    } catch {
      // ignore release failure
    }
    if (e.type !== 'pointerup') {
      if (k.mode === 'drag') {
        k.mode = 'air'
        k.vx = k.vy = 0
      }
      return
    }
    touched()
    if (d.held || d.rubbing) return
    if (d.moved) {
      const side = e.clientX < Math.min(40, SIZE * 0.46) || k.x < 0
        ? -1
        : e.clientX > host.innerWidth - Math.min(40, SIZE * 0.46) || k.x > maxX()
          ? 1
          : 0
      if (side) {
        dock(side)
        return
      }
      k.mode = 'air'
      k.noPerch = false
      k.fromDrag = true
      k.leaping = false
      k.vx = clamp(d.vx, -1600, 1600)
      k.vy = clamp(-d.vy, -1200, 1600)
      if (reduced || now() - d.lt > 90) {
        k.vx = 0
        k.vy = 0
      }
      const t = now()
      k.throws = k.throws.filter(x => t - x < 20000)
      if (Math.hypot(k.vx, k.vy) > 500) k.throws.push(t)
    } else if (parked) {
      undock()
    } else if (k.menu) {
      closeMenu()
    } else {
      poke(e, d.isTouch)
    }
  }

  function zone(e) {
    const r = root.getBoundingClientRect()
    let ux = ((e.clientX - r.left) / SIZE) * 100
    const uy = ((e.clientY - r.top) / SIZE) * 100
    if (k.dir < 0) ux = 100 - ux
    if (uy < 30) return 'stick'
    if (uy > 50 && uy < 67 && (Math.abs(ux - 38.75) < 7.5 || Math.abs(ux - 61.25) < 7.5)) return 'eye'
    if (uy > 62 && uy < 76 && (ux < 35 || ux > 65)) return 'cheek'
    if (uy > 85) return 'foot'
    return 'body'
  }

  function poke(e, isTouch = false) {
    const t = now()
    const z = e?.clientX !== undefined ? zone(e) : 'body'

    // 移动端/触屏双击与拍板连击手势（补全桌面键盘与滚轮彩蛋）
    if (e?.clientX !== undefined) {
      const prevTap = k.lastTap
      const isDoubleTap = prevTap && (t - prevTap.t < 300) && Math.hypot(e.clientX - prevTap.x, e.clientY - prevTap.y) < 28
      k.lastTap = { t, x: e.clientX, y: e.clientY, zone: z }

      if (z === 'stick') {
        k.stickTaps = k.stickTaps.filter(x => t - x < 2400)
        k.stickTaps.push(t)
        if (k.director && k.stickTaps.length === 3 && isTouch) {
          k.stickTaps = []
          k.pokes = []
          stage?.haptic?.('light')
          showtime()
          return
        }
        if (k.stickTaps.length >= 4) {
          k.stickTaps = []
          k.pokes = []
          stage?.haptic?.('light')
          director()
          return
        }
      } else {
        k.stickTaps = []
      }

      if (isDoubleTap && z === 'foot' && triggerRoll(k.dir)) {
        k.pokes = []
        stage?.haptic?.('light')
        return
      }
      if (isTouch && isDoubleTap && z === 'body' && triggerSpin()) {
        k.pokes = []
        stage?.haptic?.('light')
        return
      }
    }

    k.pokes = k.pokes.filter(x => t - x < 4000)
    k.pokes.push(t)
    const n = k.pokes.length
    if (t < k.sulkUntil) {
      sayOnce('sulkpoke', 2500, pick(['哼。', '不理你。', '……（背对着你）']), 1500)
      return
    }
    if (n >= 5) {
      k.pokes = []
      k.act = null
      k.sulkUntil = t + 9000
      face('back', 9000)
      kick(1)
      say('哼！不跟你玩了。', 2200)
      return
    }
    if (n >= 3) {
      face('angry', 1300)
      kick(1.6)
      say(pick(POKE_MORE_LINES), 1700)
      return
    }
    if (z === 'eye') {
      face('squeeze', 1200)
      kick(0.8)
      sweat()
      say(pick(['呜，眼睛！', '戳到眼睛了啦……']), 1500)
      return
    }
    if (z === 'cheek') {
      face('happy', 1400)
      k.shyUntil = t + 1600
      kick(0.6)
      say(pick(['脸要被戳扁了～', '唔……软软的吧？']), 1500)
      return
    }
    if (z === 'foot' && k.mode === 'idle' && !reduced) {
      k.act = null
      k.target = null
      k.mode = 'air'
      k.vx = 0
      k.vy = 340
      face('happy', 900)
      say(pick(['痒！', '别挠脚心！']), 1200)
      return
    }
    clap()
    kick(1.2)
    say(pick(k.director ? DIRECTOR_LINES : POKE_LINES), 1500)
  }

  function onDbl(e) {
    if (!e.target?.closest?.('.mcgk') || e.target.closest('.mcgk-menu,.mcgk-bubble,.mcgk-chat')) return
    e.preventDefault()
    triggerSpin()
  }

  function onContext(e) {
    if (!e.target?.closest?.('.mcgk')) return
    e.preventDefault()
    if (k.mode === 'idle' || k.mode === 'sleep') openMenu()
  }

  function touched() {
    k.lastTouch = now()
    k.lastBeg = now()
  }

  function wake(loud) {
    if (k.mode === 'sleep') {
      k.mode = 'idle'
      face('wow', 700)
      kick(1.4)
      emit('dust', cx() + SIZE * 0.08, midY() + SIZE * 0.1, { vy: -20, life: 320, size: 9 })
      if (loud) say('唔……我没睡！在记场次呢。', 2200)
      k.nextAct = now() + 6000
    }
    k.lastInput = now()
  }

  function doze() {
    const sleep = () => {
      if (k.mode === 'idle' && !k.drag && !k.menu) {
        k.mode = 'sleep'
        k.target = null
        face('sleep')
        k.sleepTalk = now() + rand(15000, 30000)
      }
    }
    if (reduced) {
      sleep()
      return
    }
    face('sleepy', 2100)
    mouth('yawn', 1500)
    say('哈——欠……', 1500, 0)
    act('yawn', 1900, { end: sleep })
  }

  // ---- 页面互动（优先匹配 V3 封面工坊 `.mcg-*` 语义结构，兼顾宿主通用控件）
  function labelOf(el) {
    const direct = el.getAttribute?.('data-mcg-label') || el.getAttribute?.('aria-label') || ''
    if (direct) return direct
    const box = el.closest('.mcg-field,.mcg-switch,.mcg-check,.mcg-row,.v-input,.v-field,.v-switch,.v-checkbox')
    return textOf(box?.querySelector('.mcg-field-label,.mcg-label,label,.v-label')) || ''
  }

  function onClick(e) {
    const t = now()
    const el = e.target
    if (!el?.closest || el.closest('.mcgk')) return
    k.clicks = k.clicks.filter(x => t - x < 1500)
    k.clicks.push(t)
    if (k.clicks.length >= 7 && sayOnce('mash', 15000, '你在打地鼠吗？我眼睛都花了。', 2200, 2)) {
      face('dizzy', 1500)
      return
    }
    const asleep = k.mode === 'sleep'
    wake()

    const card = el.closest('.mcg-style-card, .mcg-style')
    if (card) {
      const name = textOf(card.querySelector('.mcg-style-title, .mcg-style-name')) || textOf(card)
      const hit = Object.keys(STYLE_LINES).find(n => name.includes(n))
      if (hit && once(`pick:${hit}`, 1200)) {
        clap()
        face('happy', 1200)
        kick(-1)
        look(card, 2500)
        say(pick(PICK_LINES).replace('{s}', hit), 2600, 2)
      }
      return
    }

    const cell = el.closest('.mcg-frame[data-lib]')
    if (cell) {
      look(cell, 2200)
      say(pick([`去给《${cell.dataset.lib}》换身衣服。`, `《${cell.dataset.lib}》想换哪款？我帮你参谋。`]), 2400, 1)
      return
    }

    const tab = el.closest('.v-tab,[role=tab],.mcg-tab')
    if (tab) {
      const name = textOf(tab).replace(/\s*\d+$/, '')
      if (name) {
        sayOnce(
          `tab${name}`,
          20000,
          /风格|样式/.test(name)
            ? '要换衣服了吗？我帮你参谋。'
            : /字体|文字|标题/.test(name)
              ? '标题字体很重要，大一点更有气势。'
              : /媒体库|服务器/.test(name)
                ? '媒体库名单在这里，我都背下来了。'
                : /历史/.test(name)
                  ? '以前拍的每一条，我都留着。'
                  : /维护/.test(name)
                    ? '道具间到了，小心别碰倒东西。'
                    : /预览/.test(name)
                      ? '预览！我最爱看了。'
                      : /高级|其他|更多/.test(name)
                        ? '高级设置……我假装看得懂。'
                        : `去「${name}」看看。`,
          2400,
          1,
        )
      }
      return
    }

    const btn = el.closest('button,.v-btn,[role=button]')
    if (btn) {
      const label = textOf(btn) || btn.getAttribute('title') || btn.getAttribute('aria-label') || ''
      if (/保存|确定|应用/.test(label)) {
        face('happy', 1400)
        kick(-0.8)
        act('nod', 700)
        say(pick(['保存好啦～下次就按这个拍。', '收到！已经记在黑板上了。']), 2400, 2)
      } else if (/删除|重置|清空|清除|清理/.test(label)) {
        face('sad', 1800)
        act('shake', 800)
        say('等等，真的要删吗……我会心疼的。', 2400, 2)
      } else if (/取消|关闭/.test(label)) {
        face('love', 1200)
        say(pick(['这就走啦？我会想你的。', '下次早点回来哦。']), 2200, 1)
      } else if (/预览/.test(label)) {
        face('wow', 1000)
        say('预览来了，搬好小板凳。', 2200, 1)
      } else if (/停止/.test(label)) {
        face('wow', 1000)
        say('Cut！先停一下。', 1800, 2)
      } else if (/生成|更新/.test(label)) {
        if (!k.state.running) {
          clap()
          say(asleep ? '啊！开工了？！我没睡，真的。' : '准备——', asleep ? 2200 : 1000, asleep ? 2 : 1)
        }
      } else if (/填入|示例|推荐/.test(label)) {
        say('偷懒小技巧，我喜欢。', 2000, 1)
      }
      return
    }

    const item = el.closest('.v-list-item')
    if (item && el.closest('.v-overlay,.v-menu')) {
      const v = textOf(item)
      if (v && v.length < 24) say(pick([`选「${v}」，好！`, `「${v}」记下了。`]), 2000, 1)
    }
  }

  function onChange(e) {
    const el = e.target
    if (!el || el.type !== 'checkbox') return
    const label = labelOf(el)
    const on = el.checked
    if (/轮换/.test(label)) return void say(on ? '每次换一身新衣服，我喜欢！' : '那就一直穿这身吧。', 2400, 2)
    if (/启用|开启插件/.test(label)) return void (on ? (clap(), say('开工开工！', 2000, 2)) : (face('wow', 1200), say('要放假了吗？', 2000, 2)))
    if (/动图|动态|GIF/i.test(label)) return void say(on ? '动起来才好看！' : '静态也很有味道。', 2200, 2)
    if (/通知|消息/.test(label)) return void say(on ? '做好了我会喊你的。' : '那我悄悄干活。', 2200, 1)
    say(on ? `「${label || '这个'}」打开了！` : `「${label || '这个'}」关掉啦。`, 2000, 1)
  }

  let typingTimer = 0
  function onInput(e) {
    const el = e.target
    if (!el || !/INPUT|TEXTAREA/.test(el.tagName) || el.type === 'checkbox' || el.type === 'radio' || el.type === 'password') return
    wake()
    k.lookAt = el
    host.clearTimeout(typingTimer)
    typingTimer = host.setTimeout(() => {
      if (!k.alive) return
      if (k.lookAt === el) k.lookAt = null
      const v = String(el.value || '').trim()
      const label = labelOf(el)
      if (!v) return
      if (/标题|名称|名字/.test(label)) say(pick([`「${v.slice(0, 12)}」，好名字！`, '这个标题写在黑板上一定很帅。']), 2400, 1)
      else if (/cron|定时|周期/i.test(label)) say('定时的事交给我，到点我就喊 Action。', 2400, 1)
      else if (/^\d+(\.\d+)?$/.test(v)) say(pick([`${v}？嗯……我记下了。`, `${v}，就这个数！`]), 2000, 1)
      else if (v.length > 30) say('打字好快！我都抄不过来。', 2000, 1)
    }, 1300)
  }

  function onFocus(e) {
    const el = e.target
    if (!el?.getBoundingClientRect || el.closest?.('.mcgk') || k.drag || k.menu || k.away || k.perched || companionMode || (k.mode !== 'idle' && k.mode !== 'sleep')) return
    if (!(/TEXTAREA|SELECT/.test(el.tagName) || el.isContentEditable || (el.tagName === 'INPUT' && !/checkbox|radio|button|submit|range|file|hidden/.test(el.type)))) return
    const r = (el.closest('.mcg-field,.v-field,.v-input') || el).getBoundingClientRect()
    if (r.bottom < host.innerHeight - GROUND - SIZE - 4 || r.right < k.x - 8 || r.left > k.x + SIZE + 8) return
    const right = r.right + 16
    const left = r.left - SIZE - 16
    const options = [right <= maxX() ? right : null, left >= 0 ? left : null].filter(v => v !== null)
    if (!options.length) return
    wake()
    k.act = null
    go(options.sort((a, b) => Math.abs(a - k.x) - Math.abs(b - k.x))[0])
    say('我让让，不挡着你打字。', 1600, 1)
  }

  function onScroll(e) {
    const t = now()
    if (e.target?.closest?.('.mcgk') && !e.target.closest('.mcgk-menu')) {
      triggerRoll(Math.sign(e.deltaY) || 1)
      return
    }
    if (t - k.scrollAt > 1000) k.scroll = 0
    k.scroll += Math.abs(e.deltaY || 0)
    k.scrollAt = t
    k.lastInput = t
    if (k.scroll > 4000 && sayOnce('scroll', 20000, '慢点慢点，我要晕了～', 2000, 1)) face('dizzy', 1600)
  }

  function onCopy() {
    sayOnce('copy', 30000, '抄作业被我看到了～', 2000, 1)
  }

  let hiddenAt = 0
  function onVisible() {
    if (doc.hidden) {
      hiddenAt = now()
      onStagePageHide()
      return
    }
    restoreAnchor()
    poll()
    if (hiddenAt && now() - hiddenAt > 30000 && !k.away) {
      wake()
      face('love', 2000)
      kick(-1.2)
      if (k.mouse) hopTo(k.mouse.x)
      if (k.mode === 'idle' && !k.act) act('wave', 1400)
      say(pick(['你终于回来啦！我等了好久。', '去哪儿了？我一个人记了好多场次。']), 2800, 2)
    }
    hiddenAt = 0
  }

  function onKey(e) {
    if (e.key === 'Escape' && k.menu) {
      closeMenu()
      return
    }
    const el = e.target
    if (/INPUT|TEXTAREA|SELECT/.test(el?.tagName || '') || el?.isContentEditable) return
    k.lastInput = now()
    const key = (e.key || '').toLowerCase()
    k.konami = key === KONAMI[k.konami] ? k.konami + 1 : key === KONAMI[0] ? 1 : 0
    if (k.konami === KONAMI.length) {
      k.konami = 0
      k.keys = ''
      director()
      return
    }
    if (key.length !== 1) return
    k.keys = (k.keys + key).slice(-8)
    if (k.keys.endsWith('kada')) {
      k.keys = ''
      wake()
      clap()
      face('happy', 1200)
      if (k.mode === 'idle') {
        k.act = null
        k.target = null
        k.mode = 'air'
        k.vx = 0
        k.vy = 520
      }
      say('叫我？我在这儿！', 2000, 2)
    } else if (k.keys.endsWith('action')) {
      k.keys = ''
      showtime()
    } else if (k.keys.endsWith('cut')) {
      k.keys = ''
      if (k.showUntil) endShow()
      else {
        clap()
        face('wow', 800)
        say('Cut！……等等，还没开拍呢。', 2200, 2)
      }
    }
  }

  function onKeyUp(e) {
    if (e.key === 'PrintScreen' && !k.away) {
      wake()
      face('wink', 2400)
      if (k.mode === 'idle') act('wave', 1500)
      say('茄子！把我拍好看点。', 2400, 2)
      found('photo')
    }
  }

  function onOver(e) {
    if (k.mode === 'sleep') return
    const card = e.target?.closest?.('.mcg-style-card, .mcg-style')
    if (card && now() - (k.seen.hover2 ?? -1e9) > 7000) {
      const name = textOf(card.querySelector('.mcg-style-title, .mcg-style-name')) || textOf(card)
      const hit = Object.keys(STYLE_LINES).find(n => name.includes(n))
      if (hit && say(STYLE_LINES[hit], 3000, 1)) {
        k.seen.hover2 = now()
        look(card, 3000)
      }
      return
    }
    const cell = e.target?.closest?.('.mcg-frame[data-lib]')
    if (cell && !k.state.running && sayOnce(
      `cell${cell.dataset.lib}`,
      90000,
      pick([`《${cell.dataset.lib}》现在的封面。点一下可以给它换风格。`, `这格是《${cell.dataset.lib}》。`]),
      2800,
      1,
    )) {
      look(cell, 2800)
    }
  }

  function onNet(e) {
    if (k.away) return
    wake()
    if (e.type === 'offline') {
      face('sad', 2600)
      say('好像断网了……我去踩踩网线。', 3000, 2)
    } else {
      face('happy', 1600)
      say('网回来了！', 2000, 2)
    }
  }

  function onResize() {
    if (!parked) k.x = clamp(k.x, 0, maxX())
    else reportAnchor(true)
  }

  // ---- 自主行为
  function think(t) {
    k.nextAct = t + rand(5000, 10000)
    if (new Date().getHours() < 5 && t - k.started > 12e5 && sayOnce('late', 1e12, '很晚了，拍完这条就睡吧，进度我替你盯着。', 4200, 1)) return
    if (t - k.started > 54e5 && sayOnce('rest', 1e12, '你盯着屏幕一个半小时了，看看远处歇一会儿。', 4200, 1)) return
    if (!k.state.running && t - k.lastInput > 60000) {
      doze()
      return
    }
    if (reduced) return
    const r = Math.random()
    if (k.perched) {
      if (!k.state.running && t > k.perchUntil) {
        hopDown()
        return
      }
      const pr = perch()
      if (!pr) return
      if (k.state.running) {
        const cur = doc.querySelector('.mcg-frame[data-now]')
        if (cur) {
          look(cur, 3000)
          if (r < 0.3) say(pick(['这格正在拍，别眨眼。', '嘘——正式开拍。']), 2000, 0)
        }
        return
      }
      const cells = [...doc.querySelectorAll('.mcg-reel .mcg-frame[data-lib]')].filter(f => f.getBoundingClientRect().right < pr.right - 40)
      if (r < 0.34 && cells.length) {
        const f = pick(cells)
        look(f, 3000)
        say(pick(REEL_LINES).replace('{l}', f.dataset.lib), 2800, 0)
      } else if (r < 0.58 && !prefs.stay) {
        walk(clamp(k.x + rand(-130, 130), pr.min + 6, pr.max - 6))
      } else if (r < 0.78) {
        act('wiggle', 460)
      } else {
        act('hum', 2600, { beat: -1 })
        say('（晃着腿哼歌）', 2200, 0)
      }
      return
    }

    if (hour >= 23 && t - k.started > 18e5 && t - k.lastInput > 15e5 && !k.state.running && once('meteor', 9e5)) {
      meteor()
      return
    }
    if (!nativeStage && !prefs.quiet && !prefs.stay && t - k.lastBeg > 240000 && t - k.lastInput < 10000 && k.mouse) {
      k.lastBeg = t
      hopTo(k.mouse.x)
      face('love', 2400)
      say(pick(['理理我嘛～', '我也想帮忙！', '看看我，看看我～']), 2600, 1)
      later(() => {
        if (k.mode === 'idle' && !k.act && !k.perched) {
          k.target = null
          k.mode = 'air'
          k.vx = 0
          k.vy = 420
        }
      }, 1200)
      return
    }

    if (!nativeStage && !prefs.stay && page() && perch() && t - k.lastPerch > (k.state.running ? 5000 : 45000) && (k.state.running || r < 0.24)) {
      leapUp()
      return
    }
    if (r < (nativeStage ? 0.22 : 0.36) && !prefs.stay) {
      const span = nativeStage ? Math.min(84, host.innerWidth * 0.16) : Math.min(320, host.innerWidth * 0.3)
      walk(clamp(k.x + rand(-span, span), 8, maxX() - 8))
      k.willTrip = Math.random() < 0.05
    } else if (r < 0.5) {
      k.lookAt = { x: cx() + (Math.random() < 0.5 ? -1 : 1) * 300, y: host.innerHeight - 200, until: t + 1500 }
    } else if (r < 0.58) {
      clap()
    } else if (r < 0.68) {
      act('wiggle', 460)
    } else if (r < 0.76) {
      act('tap', 1300)
    } else if (r < 0.83) {
      act('stretch', 1500)
      say('嗯——（伸个懒腰）', 1500, 0)
    } else if (r < 0.86) {
      act('hum', 2600, { beat: -1 })
      say('（哼着片头曲）', 2200, 0)
    } else {
      say(pick(k.director ? DIRECTOR_LINES : IDLE_LINES), 2800, 0)
    }
  }

  // ---- 帧循环
  let last = now()
  function tick(t) {
    if (!k.alive) return
    if (stageHidden()) {
      last = t
      k.slow = host.setTimeout(() => { k.raf = host.requestAnimationFrame(tick) }, 200)
      return
    }
    if (parked && !k.drag) {
      const sway = reduced ? 0 : Math.sin(t / 630) * 2.5
      k.x = dockOffsetX(parked)
      k.y = dockY()
      root.style.transform = `translate(${(k.x - parked * sway).toFixed(1)}px,${(-k.y).toFixed(1)}px)`
      root.__place = ''
      put(P.sprite, 'transform', `rotate(${-parked * (8 + sway)} 50 58) scale(${k.dir} 1) translate(${k.dir < 0 ? -100 : 0} 0)`)
      put(P.eyes, 'transform', '')
      put(P.face, 'transform', `translate(${parked * 2} 0)`)
      put(P.stick, 'transform', `rotate(${-10 - sway} 20 29)`)
      put(root, 'data-eyes', reduced || Math.sin(t / 730) > 0.3 ? 'wink' : 'open')
      put(root, 'data-mouth', 'cat')
      reportAnchor()
      last = t
      k.slow = host.setTimeout(() => { k.raf = host.requestAnimationFrame(tick) }, nativeStage ? 110 : 80)
      return
    }

    const dt = Math.min(0.04, (t - last) / 1000 || 0.016)
    last = t

    if (companionMode) {
      const seat = companionSeat(agentState)
      if (seat) {
        k.x = seat.x
        k.y = k.base = seat.y
        k.mode = 'idle'
        k.target = null
        k.perched = false
      }
    }

    if (k.perched && (k.mode === 'air' || k.mode === 'spin' || k.mode === 'drag')) k.perched = false
    if (k.perched) {
      const pr = perch()
      if (pr) {
        k.perchLost = 0
        k.base = pr.y
        if (k.x < pr.min - 3 || k.x > pr.max + 3) {
          if (k.act?.name === 'roll') {
            k.spin = 0
            drop()
          } else {
            k.x = clamp(k.x, pr.min, pr.max)
          }
        }
        if (k.target !== null) k.target = clamp(k.target, pr.min, pr.max)
      } else {
        k.perchLost = k.perchLost || t
        if (t - k.perchLost > 450) {
          if (k.mode === 'sleep') k.mode = 'idle'
          k.y = k.base
          drop()
        }
      }
    }

    const base = (k.perched || companionMode) ? k.base : 0
    tryAutoQuote(t)
    if (!companionMode && k.mode === 'idle' && !k.drag && !k.menu && !k.act && k.target === null && !k.perf && t > k.nextAct && t > k.talkUntil && t > k.sulkUntil) think(t)
    if (k.mode === 'sleep' && t > k.sleepTalk) {
      k.sleepTalk = t + rand(20000, 42000)
      say(pick(SLEEP_TALK), 2600, 0)
    }
    if (!nativeStage && !companionMode && k.mode === 'idle' && k.mouse && !k.drag && !k.menu && !k.act && t > k.sulkUntil && t - k.cursorStill > 2200 && t - k.lastNuzzle > 20000) {
      if (Math.hypot(k.mouse.x - cx(), k.mouse.y - midY()) < 130) {
        k.lastNuzzle = t
        touched()
        face('love', 2200)
        k.sway = t
        say(pick(['蹭蹭～', '（贴着你的光标不走了）', '暖暖的。']), 2000, 1)
      }
    }

    let legL = 0
    let legR = 0
    let rotL = 0
    let rotR = 0
    let armL = 0
    let armR = 0
    let outL = 0
    let outR = 0
    let bob = 0
    let addY = 0
    let addTilt = 0
    let grow = 0
    let stickPose = null
    let lookBias = 0
    let sitting = false

    if (k.mode === 'air' || k.mode === 'spin') {
      const py = k.y
      k.vy -= G * dt
      k.x += k.vx * dt
      k.y += k.vy * dt
      if (k.x <= 0 || k.x >= maxX()) {
        k.x = clamp(k.x, 0, maxX())
        k.vx *= -0.5
      }
      if (k.mode === 'spin') k.spin = Math.min(360, k.spin + dt * 760)
      const pr = k.vy < 0 && !k.noPerch ? perch() : null
      if (pr && k.x >= pr.min && k.x <= pr.max && py >= pr.y && k.y <= pr.y) {
        kick(Math.min(2, Math.abs(k.vy) / 340))
        dust(2)
        k.y = k.base = pr.y
        k.perched = true
        k.perchLost = 0
        k.perchUntil = t + rand(25000, 60000)
        k.lastPerch = t
        k.sitAt = t + 450
        k.mode = 'idle'
        k.vx = 0
        k.vy = 0
        k.spin = 0
        k.target = null
        k.nextAct = t + 3500
        if (k.fromDrag) {
          say('这个位置不错，所有封面都看得见。', 2400, 2)
          found('perch')
        } else if (k.leaping) {
          say(pick(['上来啦～', '这里视野最好。', '片场全景，尽收眼底。']), 2000, 1)
        }
        k.fromDrag = false
        k.leaping = false
      } else if (k.y <= 0) {
        k.y = 0
        if (k.vy < -420 && k.mode === 'air') {
          k.vy = -k.vy * 0.3
          k.vx *= 0.55
          kick(Math.min(3, -k.vy / 260))
          dust(2)
          if (k.throws.length >= 1 && once('highfly', 60000)) {
            found('jump')
            face('star', 2200)
            say('飞起来了……这就是梦想的高度吧！', 2600, 2)
          }
        } else {
          kick(k.mode === 'spin' ? 1.2 : Math.min(2.2, Math.abs(k.vy) / 300))
          const wasAir = k.mode === 'air' && Math.abs(k.vy) > 200
          k.mode = 'idle'
          k.vx = 0
          k.vy = 0
          k.spin = 0
          k.target = null
          k.nextAct = t + 5000
          k.noPerch = false
          k.fromDrag = false
          k.leaping = false
          const cb = k.onLand
          k.onLand = null
          if (cb) cb()
          else if (wasAir) {
            if (k.throws.length >= 3) {
              k.throws = []
              face('dizzy', 2600)
              say('世界在转……你是不是故意的！', 2600)
            } else {
              say(pick(['安全着陆。', '咔——好险。', '拍板没摔坏吧……']), 1700)
            }
          }
        }
      }
      legL = legR = 2
      armL = armR = k.mode === 'spin' ? 30 : k.vy > 0 ? -60 : 18
    } else if (k.mode === 'drag') {
      legL = 2.5 + Math.sin(t / 110) * 1.5
      legR = 2.5 - Math.sin(t / 110) * 1.5
      armL = armR = 22 + Math.sin(t / 90) * 10
    } else if (k.mode === 'enter' || (k.mode === 'idle' && k.target !== null)) {
      const diff = k.target - k.x
      if (Math.abs(diff) < 3) {
        k.mode = 'idle'
        k.target = null
        k.y = base
        kick(0.6)
        const cb = k.onArrive
        k.onArrive = null
        cb?.()
      } else if (k.willTrip && k.mode === 'idle' && !k.perched && Math.abs(diff) < 60) {
        k.willTrip = false
        k.y = 0
        act('trip', 2300, {
          dir: k.dir,
          end() {
            face('happy', 1600)
            k.shyUntil = now() + 2600
            say(pick(['……没人看见吧？', '咳，地上有胶带。', '这条不算，重来。']), 2200, 1)
          },
        })
      } else {
        k.dir = Math.sign(diff)
        k.x += k.dir * Math.min(Math.abs(diff), dt * (k.mode === 'idle' ? 90 : 150))
        const before = k.hop
        k.hop = (k.hop + dt / 0.36) % 1
        if (k.hop < before) kick(0.55)
        k.y = base + Math.sin(Math.PI * k.hop) * 8
        legL = -Math.sin(k.hop * Math.PI * 2) * 2.2
        legR = -legL
        armL = armR = Math.sin(k.hop * Math.PI * 2) * 14
        addTilt = k.dir * 3
      }
    } else if (k.mode === 'idle') {
      k.y = base
      bob = Math.sin(t / 650) * 0.012
      sitting = companionMode || (k.perched && t > k.sitAt)
    }
    if (k.mode === 'sleep') {
      k.y = base
      bob = Math.sin(t / 1100) * 0.025
      sitting = companionMode || k.perched
    }

    let a = k.act
    if (a && (k.mode !== 'idle' || k.target !== null)) {
      k.act = null
      a = null
      if (k.spin && k.mode === 'idle') k.spin = 0
    }
    if (a) {
      const p = (t - a.t0) / a.dur
      const s = Math.sin(Math.min(1, p) * Math.PI)
      const e = t - a.t0
      if (p >= 1) {
        k.act = null
        a.end?.()
      } else {
        switch (a.name) {
          case 'wave': armR = -98 + Math.sin(e / 85) * 24; outR = 3.5; sitting = false; break
          case 'yawn': armL = armR = -104 * s; outL = outR = 3 * s; grow = 0.07 * s; stickPose = -16 * s; break
          case 'stretch': armL = armR = -110 * s; outL = outR = 3 * s; grow = 0.09 * s; sitting = false; break
          case 'dance': {
            const b = e / 270
            const w = Math.sin(b * Math.PI)
            addY = Math.abs(w) * 9
            addTilt = Math.sin((b * Math.PI) / 2) * 9
            armL = -72 - 40 * w
            armR = -72 + 40 * w
            outL = outR = 3
            legL = -Math.max(0, w) * 2.4
            legR = -Math.max(0, -w) * 2.4
            sitting = false
            if (Math.floor(b) !== a.beat) {
              a.beat = Math.floor(b)
              emit('note', cx() + rand(-SIZE * 0.5, SIZE * 0.5), topY() + rand(-4, 12), {
                vx: rand(-20, 20), vy: rand(-70, -44), life: 1200, wob: 6, size: rand(13, 17),
              })
              kick(0.5)
              if (a.beat % 4 === 3) clap()
            }
            break
          }
          case 'hum': {
            addTilt = Math.sin(e / 300) * 5
            const b = Math.floor(e / 650)
            if (b !== a.beat) {
              a.beat = b
              emit('note', cx() + k.dir * SIZE * 0.3, topY() + 6, {
                vx: k.dir * 14, vy: -50, life: 1300, wob: 6, size: 14,
              })
            }
            break
          }
          case 'cheer': addY = Math.abs(Math.sin(p * Math.PI * 2)) * 20; armL = armR = -112; outL = outR = 3.5; sitting = false; break
          case 'nod': grow = -0.08 * Math.abs(Math.sin(p * Math.PI * 2)); break
          case 'shake': lookBias = Math.sin(p * Math.PI * 6) * 3.2; break
          case 'bow': addTilt = k.dir * 24 * s; armL = armR = 16; sitting = false; break
          case 'trip': {
            const lie = p < 0.1 ? p / 0.1 : p < 0.62 ? 1 : p < 0.8 ? 1 - (p - 0.62) / 0.18 : 0
            addTilt = a.dir * 88 * lie
            if (lie === 1) {
              legL = Math.sin(t / 70) * 2
              legR = -legL
            }
            if (!a.hit && p >= 0.1) { a.hit = 1; kick(1.2); dust(4); face('squeeze', 1400) }
            if (!a.up && p >= 0.62) { a.up = 1; sweat() }
            break
          }
          case 'roll':
            k.spin = 360 * Math.min(1, p) * a.dir
            k.x += a.dir * 175 * dt
            if (!k.perched) k.x = clamp(k.x, 0, maxX())
            addY = s * 8
            sitting = false
            break
          case 'munch': stickPose = -11 * Math.abs(Math.sin(p * Math.PI * 5)); break
          case 'wiggle': stickPose = -10 * Math.abs(Math.sin(p * Math.PI * 2)); break
          case 'tap': legL = -2.6 * Math.max(0, Math.sin(p * Math.PI * 8)); break
          case 'peek': addTilt = 11 * Math.min(1, p * 4); break
          case 'crouch': grow = -0.16 * p; sitting = false; break
          default: break
        }
      }
    }

    const gs = k.gesture && t < k.gesture.until ? k.gesture.name : ''
    if (gs && k.mode === 'idle') {
      const w = Math.sin(t / 220)
      if (gs === 'chest') { armL = armR = 58 + 4 * w; outL = outR = 1.2; grow = 0.02; sitting = false }
      else if (gs === 'one') { armR = -128 + 3 * w; outR = 3.2; armL = 22; sitting = false }
      else if (gs === 'point') { armR = -96 + 6 * w; outR = 3.6; lookBias += 1.6; sitting = false }
      else if (gs === 'chop') { armR = -26 + Math.sin(t / 150) * 12; outR = 2.6; armL = 14; sitting = false }
      else if (gs === 'hold') { armL = armR = -64; outL = outR = 4.4; sitting = false }
      else if (gs === 'sky') { armR = -146 + 4 * w; outR = 3.4; armL = -30 + 6 * w; outL = 2.6; sitting = false }
      else if (gs === 'kneel') { grow = -0.05; addTilt = k.dir * 7; armL = armR = -20; stickPose = -24; sitting = false }
    }

    if (sitting) {
      addY -= SIZE * 0.07
      rotL = 8 + Math.sin(t / 430) * 15
      rotR = -8 + Math.sin(t / 430 + 2.2) * 15
      if (k.mode === 'sleep') { rotL = 6; rotR = -6 }
    }

    const ca = (t - k.catchAt) / 760
    if (ca >= 0 && ca < 1) {
      stickPose = -32 * Math.min(1, ca * 3)
      if (ca > 0.72) addY += Math.sin(((ca - 0.72) / 0.28) * Math.PI) * 9
      armL = armR = -40
    }

    let tiltGoal = k.mode === 'drag' && k.drag
      ? clamp(k.drag.vx * 0.025, -28, 28)
      : k.mode === 'air'
        ? clamp(k.vx * 0.02, -20, 20)
        : 0
    if (t - k.sway < 1600) tiltGoal += Math.sin((t - k.sway) / 130) * 9
    if (k.eyes === 'dizzy') tiltGoal += Math.sin(t / 160) * 7
    tiltGoal += addTilt
    k.tilt += (tiltGoal - k.tilt) * Math.min(1, dt * (a?.name === 'trip' ? 16 : 10))

    k.squashV += (-k.squash * 260 - k.squashV * 14) * dt
    k.squash += k.squashV * dt * 0.06
    k.squash = clamp(k.squash, -0.18, 0.22)
    if (k.fat > 0) k.fat = Math.max(0, k.fat - dt * 0.0055)

    const c = t - k.clapAt
    let stick = 0
    let spark = false
    if (c < 130) stick = -34 * Math.sin((c / 130) * (Math.PI / 2))
    else if (c < 240) stick = -34
    else if (c < 300) stick = -34 * (1 - (c - 240) / 60)
    else if (c < 480) {
      spark = true
      if (!k.clapSpark) {
        k.clapSpark = true
        kick(1.3)
      }
    }
    if (c >= 480) k.clapSpark = false

    stepPerf(t)
    const shown = t < k.talkUntil
    const talking = shown && t < k.typeEnd + 240
    if (c >= 300) {
      if (stickPose !== null) stick = stickPose
      else if (talking && !reduced && k.eyes !== 'back') stick = -3 - 7 * Math.abs(Math.sin(t * 0.0165))
      else if (k.mode === 'sleep') stick = -9
    }

    if (shown && k.typed < k.said.length) {
      const n = Math.min(k.said.length, Math.max(1, Math.floor((t - k.typeAt) / CHAR_MS) + 1))
      if (n !== k.typed) {
        k.typed = n
        bubbleShown.textContent = k.said.slice(0, n).join('')
        bubbleGhost.textContent = k.said.slice(n).join('')
      }
    }
    if (!k.perf && !shown && bubble.classList.contains('on')) {
      bubble.classList.remove('on')
      bubbleAct = null
      flag('qt', false)
      bubbleQ.textContent = ''
    }

    if (k.eyesUntil && t > k.eyesUntil) {
      k.eyesUntil = 0
      k.eyes = k.mode === 'sleep' ? 'sleep' : 'open'
    }
    let blink = 1
    if (!reduced && k.eyes === 'open') {
      if (t > k.blinkAt + 150) k.blinkAt = t + rand(2200, 5600)
      if (t > k.blinkAt) blink = 1 - Math.sin(((t - k.blinkAt) / 150) * Math.PI) * 0.9
    }

    let gx = 0
    let gy = 0
    let target = null
    if (k.lookAt) {
      if (k.lookAt.until && t > k.lookAt.until) k.lookAt = null
      else if (k.lookAt.getBoundingClientRect) {
        if (!k.lookAt.isConnected) k.lookAt = null
        else {
          const r = k.lookAt.getBoundingClientRect()
          target = { x: r.left + r.width / 2, y: r.top + r.height / 2 }
        }
      } else {
        target = k.lookAt
      }
    }
    if (!target && k.mouse && t - k.lastInput < 8000) target = k.mouse
    if (target && k.mode !== 'sleep') {
      gx = clamp((target.x - cx()) / 140, -1, 1) * 2.8
      gy = clamp((target.y - midY()) / 140, -1, 1) * 2
    }
    k.lookX += (gx - k.lookX) * Math.min(1, dt * 9)
    k.lookY += (gy - k.lookY) * Math.min(1, dt * 9)

    let lips = t < k.mouthUntil && k.mouth ? k.mouth : MOUTH_OF[k.eyes] || 'smile'
    if (a?.name === 'munch') lips = Math.sin(t / 60) > 0 ? 'flat' : 'cat'
    else if (talking && k.eyes !== 'back' && !(t < k.mouthUntil) && Math.sin(t * 0.0165) > 0) lips = 'open'

    const busy = !!k.state.running
    if (busy) {
      const total = k.state.total
      const from = k.dir > 0 ? 27 : 73
      if (total) put(P.bar, 'd', `M${from} 81.5h${(k.dir * 46 * clamp(k.state.done / total, 0.03, 1)).toFixed(1)}`)
      else put(P.bar, 'd', `M${(27 + (Math.sin(t / 420) + 1) * 16).toFixed(1)} 81.5h14`)
      if (shown && bmemo.prog !== false && bubble.classList.contains('prog')) {
        const w = `${(total ? clamp(k.state.done / total, 0, 1) * 100 : 0).toFixed(0)}%`
        if (bubbleBar.__w !== w) {
          bubbleBar.__w = w
          bubbleBar.style.width = w
        }
      }
    }

    const sy = 1 - k.squash + bob + grow
    const sx = (1 + k.squash * 0.55 - bob * 0.5 - grow * 0.5) * (1 + k.fat)
    const place = `translate(${k.x.toFixed(1)}px,${(-k.y - addY).toFixed(1)}px)`
    if (root.__place !== place) {
      root.__place = place
      root.style.transform = place
    }
    put(P.sprite, 'transform', `rotate(${k.spin.toFixed(1)} 50 60) translate(50 96) rotate(${k.tilt.toFixed(1)}) scale(${(sx * k.dir).toFixed(3)} ${sy.toFixed(3)}) translate(-50 -96)`)
    put(P.stick, 'transform', `rotate(${stick.toFixed(1)} 20 29)`)
    put(P.face, 'transform', `translate(${((k.lookX + lookBias) * k.dir).toFixed(2)} ${k.lookY.toFixed(2)})`)
    put(P.eyes, 'transform', `translate(0 58.5) scale(1 ${blink.toFixed(3)}) translate(0 -58.5)`)
    put(P.legL, 'transform', `translate(0 ${legL.toFixed(2)}) rotate(${rotL.toFixed(1)} 40 83)`)
    put(P.legR, 'transform', `translate(0 ${legR.toFixed(2)}) rotate(${rotR.toFixed(1)} 60 83)`)
    put(P.armL, 'transform', `translate(${(-outL).toFixed(1)} 0) rotate(${(-armL).toFixed(1)} 17 65)`)
    put(P.armR, 'transform', `translate(${outR.toFixed(1)} 0) rotate(${armR.toFixed(1)} 83 65)`)
    const lift = clamp(1 - (k.y - base + addY) / 220, 0.35, 1)
    put(P.shadow, 'transform', `translate(50 96.5) scale(${lift.toFixed(3)} 1) translate(-50 -96.5)`)
    put(P.shadow, 'opacity', (0.25 * lift).toFixed(3))
    if (k.eyes === 'sleep') {
      put(P.z, 'transform', `translate(${(Math.sin(t / 700) * 2).toFixed(1)} ${(-((t / 60) % 14)).toFixed(1)})`)
      put(P.snot, 'transform', `translate(56.6 68.4) scale(${(0.5 + 0.5 * (Math.sin(t / 950) * 0.5 + 0.5)).toFixed(2)}) translate(-56.6 -68.4)`)
    }
    put(root, 'data-eyes', k.eyes)
    put(root, 'data-mouth', lips)
    flag('spark', spark)
    flag('busy', busy)
    flag('shy', t < k.shyUntil)
    flag('sit', sitting || k.perched)

    if (k.showUntil) {
      dim.style.setProperty('--sx', `${cx().toFixed(0)}px`)
      dim.style.setProperty('--sy', `${midY().toFixed(0)}px`)
    }

    if (shown || k.menu) {
      const center = cx()
      const fit = w => clamp(center - w / 2, 8, Math.max(8, host.innerWidth - w - 8))
      if (shown) {
        const lifted = k.menu && !k.menuBelow
        const cramped = !lifted && host.innerHeight - GROUND - k.y - SIZE < k.bubbleH + 14
        const where = !cramped || k.menu
          ? ''
          : k.x + SIZE * 0.94 + k.bubbleW + 12 < host.innerWidth
            ? 'sr'
            : k.x + SIZE * 0.06 - k.bubbleW - 12 > 0
              ? 'sl'
              : 'below'
        if (where === 'sr') bubble.style.left = `${(SIZE * 0.94 + 5).toFixed(1)}px`
        else if (where === 'sl') bubble.style.left = `${(SIZE * 0.06 - 5 - k.bubbleW).toFixed(1)}px`
        else {
          const left = fit(k.bubbleW)
          bubble.style.left = `${(left - k.x).toFixed(1)}px`
          bubble.style.setProperty('--tail', `${clamp(center - left, 14, k.bubbleW - 14).toFixed(1)}px`)
        }
        bflag('side', where === 'sr' || where === 'sl')
        bflag('sl', where === 'sl')
        bflag('below', where === 'below' || (cramped && k.menu && !k.menuBelow))
        bflag('lift', lifted)
      }
      if (k.menu) placeMenu()
    }

    if (parts.length) stepFx(dt)
    reportAnchor()

    // 动态降帧省电：静止待机态自动降频（App ~15fps / Web ~20fps），有动作/物理/粒子/说话立即恢复 60fps
    const calmIdle = k.mode === 'idle'
      && !k.drag
      && !k.act
      && k.target === null
      && !parts.length
      && !shown
      && !k.perf
      && !k.state.running
      && !k.showUntil
      && !k.menu
      && Math.abs(k.squash) < 0.004
      && Math.abs(k.squashV) < 0.05
      && Math.abs(k.tilt) < 0.15
      && Math.abs(k.spin) < 0.1
      && (t - k.clapAt > 600)
      && (t - k.catchAt > 900)

    if (k.away) k.slow = host.setTimeout(() => { k.raf = host.requestAnimationFrame(tick) }, 800)
    else if (k.mode === 'sleep' && !k.drag && !parts.length) k.slow = host.setTimeout(() => { k.raf = host.requestAnimationFrame(tick) }, 64)
    else if (calmIdle) k.slow = host.setTimeout(() => { k.raf = host.requestAnimationFrame(tick) }, nativeStage ? 64 : 48)
    else k.raf = host.requestAnimationFrame(tick)
  }

  function companionSeat(state) {
    if (nativeStage || !state?.panelOpen || !state?.panelRect || parked) return null
    const r = state.panelRect
    if (!r || r.width < SIZE * 1.4 || r.y < SIZE * 0.72) return null
    const x = clamp(r.x + r.width - SIZE * 1.12, Math.max(8, r.x + 6), Math.max(8, host.innerWidth - SIZE - 8))
    const y = Math.max(0, host.innerHeight - GROUND - r.y - SIZE * 0.04)
    return { x, y }
  }

  function keyboardOpen(state = agentState) {
    return nativeStage && Number(state?.viewport?.keyboardInset || 0) > 40
  }

  function stageHidden() {
    if (doc.hidden || agentState?.pageVisible === false) return true
    if (keyboardOpen()) return true
    if (agentState?.panelOpen && !companionMode) return true
    return false
  }

  function reportAnchor(force = false) {
    const stamp = now()
    if (!force && stamp - anchorAt < 65) return
    anchorAt = stamp
    let rect = null
    if (!k.away && !stageHidden()) {
      // App 端严格最小化拦截区：停靠仅露 dockHit，气泡永不加入拦截区，绝不干扰底层 MP 按钮点击
      const targets = k.menu
        ? [menu]
        : parked
          ? (nativeStage ? [dockHit] : [dockHit, chat])
          : [...dragHandles, chat]
      if (!nativeStage && !k.menu && !parked && bubbleAct && bubble.classList.contains('on')) targets.push(bubbleBtn)
      const boxes = targets
        .map(target => target.getBoundingClientRect())
        .filter(box => box.width > 0 && box.height > 0 && box.right > 0 && box.bottom > 0 && box.left < host.innerWidth && box.top < host.innerHeight)
      if (boxes.length) {
        const left = Math.max(0, Math.floor(Math.min(...boxes.map(box => box.left))))
        const top = Math.max(0, Math.floor(Math.min(...boxes.map(box => box.top))))
        const right = Math.min(host.innerWidth, Math.ceil(Math.max(...boxes.map(box => box.right))))
        const bottom = Math.min(host.innerHeight, Math.ceil(Math.max(...boxes.map(box => box.bottom))))
        rect = { x: left, y: top, width: right - left, height: bottom - top }
      }
    }
    const signature = JSON.stringify(rect)
    if (force || lastAnchor !== signature) {
      lastAnchor = signature
      stage.anchor(rect)
    }
  }

  let anchorRestoreTimer = 0
  function restoreAnchor() {
    host.clearTimeout(anchorRestoreTimer)
    reportAnchor(true)
    if (!nativeStage || stageHidden()) return
    anchorRestoreTimer = host.setTimeout(() => {
      if (k.alive && !stageHidden()) reportAnchor(true)
    }, 300)
  }

  // ---- 宿主 Agent 状态与完整生命周期联动（含 Web 陪聊模式 & App 键盘避让）
  k.setAgentState = state => {
    const previous = agentState
    const wasCompanion = companionMode
    agentState = state
    reduced = reducedPreference.matches || state.reducedMotion === true || state.motionAllowed === false

    const seat = state.pageVisible === false ? null : companionSeat(state)
    companionMode = Boolean(seat)

    if (state.panelOpen || state.pageVisible === false || state.thinking || state.phase === 'thinking') {
      stopAutoQuote()
    }

    const shouldHide = state.pageVisible === false || keyboardOpen(state) || (state.panelOpen && !companionMode)
    if (shouldHide) {
      cancelDrag()
      closeMenu()
      root.style.visibility = 'hidden'
      fx.style.visibility = 'hidden'
      dim.style.visibility = 'hidden'
    } else {
      root.style.visibility = ''
      fx.style.visibility = ''
      dim.style.visibility = ''
      if (companionMode && seat) {
        cancelDrag()
        closeMenu()
        k.x = seat.x
        k.y = k.base = seat.y
        k.mode = 'idle'
        k.target = null
        k.perched = false
        if (!wasCompanion) {
          wake()
          face('happy', 1200)
        }
      } else if (wasCompanion) {
        // 面板收起：从陪聊顶边轻快跳回地面
        k.base = 0
        if (k.y > 4 && !parked && !reduced) {
          k.mode = 'air'
          k.vy = 200
          k.vx = 0
        } else {
          k.y = 0
        }
      }
      if ((previous?.panelOpen || previous?.pageVisible === false) && !k.away) wake()
      if (previous?.pageVisible === false || (previous?.panelOpen && !state.panelOpen)) {
        refreshState(true)
      }
    }

    const phase = state.phase || (state.thinking ? 'thinking' : 'idle')
    const prevPhase = previous?.phase || (previous?.thinking ? 'thinking' : 'idle')
    const canReactPhase = !k.drag && !k.menu && (!state.panelOpen || companionMode) && !shouldHide
    if (phase !== prevPhase && canReactPhase) {
      if (phase === 'thinking') {
        wake()
        face('open', 1800)
        act('tap', 1300)
      } else if (phase === 'tool') {
        wake()
        clap()
        face('star', 1600)
      } else if (phase === 'awaiting') {
        wake()
        face('wow', 1800)
        act('wave', 1400)
        sayOnce('agent_await', 8000, '等你确认一下哦～', 2600, 2)
      } else if (phase === 'error') {
        wake()
        face('sad', 2200)
        sweat()
      }
    }

    surroundings()
    const visibilityChanged = previous?.panelOpen !== state.panelOpen
      || previous?.pageVisible !== state.pageVisible
      || keyboardOpen(previous) !== keyboardOpen(state)
    if (visibilityChanged) restoreAnchor()
    else reportAnchor()
  }

  k.onAgentEvent = (eventName, event) => {
    if (!k.alive) return
    if (eventName === 'tool.end' || eventName === 'done') {
      refreshState()
    }
    if (agentState?.panelOpen && !companionMode) return
    if (eventName === 'tool.start') {
      wake()
      face('star', 1400)
      const toolName = String(event?.data?.tool || event?.tool || '')
      if (toolName.includes('mcg_')) {
        clap()
        sayOnce('agent_mcg_tool', 6000, '助手正在帮我调封面！', 2400, 2)
      }
    } else if (eventName === 'tool.end') {
      kick(-0.8)
    } else if (eventName === 'awaiting') {
      wake()
      face('wow', 1800)
      act('wave', 1400)
      sayOnce('agent_await', 8000, '智能助手在等你确认操作哦～', 2800, 2)
    } else if (eventName === 'done') {
      face('happy', 1600)
      clap()
    } else if (eventName === 'error') {
      face('sad', 2200)
      sweat()
    }
  }

  k.refreshState = () => refreshState(false)

  k.onPluginEvent = (eventName, payload) => {
    if (!k.alive || !payload || typeof payload !== 'object') return
    if (eventName === 'mcg.task.update') {
      apply(payload)
      return
    }
    if (eventName === 'mcg.style.pick') {
      const styleName = String(payload.styleName || '')
      const hit = Object.keys(STYLE_LINES).find(n => styleName.includes(n))
      if (hit && once(`pick:${hit}`, 1200)) {
        wake()
        clap()
        face('happy', 1200)
        kick(-1)
        say(pick(PICK_LINES).replace('{s}', hit), 2600, 2)
      }
      return
    }
    if (eventName === 'mcg.style.hover') {
      const styleName = String(payload.styleName || '')
      const hit = Object.keys(STYLE_LINES).find(n => styleName.includes(n))
      if (hit && now() - (k.seen.hover2 ?? -1e9) > 7000 && say(STYLE_LINES[hit], 3000, 1)) {
        k.seen.hover2 = now()
      }
      return
    }
    if (eventName === 'mcg.config.saved') {
      wake()
      face('happy', 1400)
      kick(-0.8)
      act('nod', 700)
      say(pick(['保存好啦～下次就按这个拍。', '收到！已经记在黑板上了。']), 2400, 2)
      return
    }
    if (eventName === 'mcg.library.select') {
      const lib = String(payload.libraryName || '')
      if (lib) say(pick([`去给《${lib}》换身衣服。`, `《${lib}》想换哪款？我帮你参谋。`]), 2400, 1)
      return
    }
    if (eventName === 'mcg.cover.applied') {
      const lib = String(payload.library || '')
      wake()
      clap()
      face('star', 1800)
      confetti(8)
      say(lib ? `《${lib}》已经换回这张经典封面啦！` : '历史封面已经重新应用啦！', 2800, 2)
    }
  }

  function onStagePageHide() {
    cancelDrag()
    closeMenu()
    stopAutoQuote()
    host.clearTimeout(anchorRestoreTimer)
    stage.anchor(null)
    lastAnchor = ''
  }

  function onStagePageShow() {
    restoreAnchor()
    refreshState()
  }

  // App 原生透明悬浮层仅注册必要的指针与生命周期监听，不监听无意义的桌面 DOM 全局捕获事件
  const coreListeners = [
    [doc, 'pointermove', onMove, { passive: true, capture: true }],
    [doc, 'touchmove', onTouchMove, { passive: false, capture: true }],
    [doc, 'pointerup', onUp, true],
    [doc, 'pointercancel', onUp, true],
    [doc, 'pointerdown', onOutside, true],
    [doc, 'visibilitychange', onVisible, false],
    [host, 'resize', onResize, { passive: true }],
    [host, 'blur', cancelDrag, false],
    [host, 'pagehide', onStagePageHide, false],
    [host, 'pageshow', onStagePageShow, false],
    [host, 'online', onNet, false],
    [host, 'offline', onNet, false],
  ]
  const desktopListeners = [
    [doc, 'dblclick', onDbl, false],
    [doc, 'contextmenu', onContext, false],
    [doc, 'mouseover', onOver, { passive: true }],
    [doc, 'click', onClick, { capture: true, passive: true }],
    [doc, 'change', onChange, { capture: true, passive: true }],
    [doc, 'input', onInput, { capture: true, passive: true }],
    [doc, 'focusin', onFocus, { passive: true }],
    [doc, 'wheel', onScroll, { capture: true, passive: true }],
    [doc, 'copy', onCopy, { passive: true }],
    [doc, 'keydown', onKey, { passive: true }],
    [doc, 'keyup', onKeyUp, { passive: true }],
  ]
  const listeners = nativeStage ? coreListeners : [...coreListeners, ...desktopListeners]

  k.destroy = () => {
    if (!k.alive) return
    k.alive = false
    host.cancelAnimationFrame(k.raf)
    host.clearTimeout(k.slow)
    host.clearTimeout(pollTimer)
    host.clearTimeout(cloudSaveTimer)
    host.clearTimeout(menuAutoCloseTimer)
    for (const id of timers) host.clearTimeout(id)
    timers.clear()
    host.clearTimeout(typingTimer)
    host.clearTimeout(k.drag?.press)
    host.clearTimeout(anchorRestoreTimer)
    cancelDrag()
    stage.anchor(null)
    root.remove()
    fx.remove()
    dim.remove()
    styleEl.remove()
    root.removeEventListener('pointerdown', onDown)
    for (const [target, type, fn, opt] of listeners) target.removeEventListener(type, fn, opt)
  }

  k.dev = {
    say, clap, face, poke, dock, undock, apply, openMenu, closeMenu, setSize,
    prefs, layout, mem, act, feed, dance, leapUp, hopDown, perch, showtime, director,
    found, love, level, emit, confetti, doze, think, recite, haltPerf, doPetting,
  }

  root.addEventListener('pointerdown', onDown)
  menu.addEventListener('click', onMenu)
  bubbleBtn.addEventListener('click', e => {
    e.stopPropagation()
    const run = bubbleAct?.run
    hush()
    touched()
    run?.()
  })
  bubble.addEventListener('click', e => {
    if (nativeStage || !bubble.classList.contains('warm') || !k.alive) return
    e.stopPropagation()
    // Web 端单击朗诵气泡可快进到下一句或提前收起
    if (k.perf) {
      if (k.perf.pending.length) {
        k.perf.due = now()
        k.talkUntil = now()
      } else {
        haltPerf()
        hush()
      }
    }
  })
  for (const [target, type, fn, opt] of listeners) target.addEventListener(type, fn, opt)

  dress()
  if (newDay && !firstMeet) love(2)
  else saveMem()
  if (newDay && mem.days >= 7 && !mem.eggs.streak) {
    later(() => {
      found('streak')
      void recite('promise')
    }, 5200)
  }

  let seen = false
  try {
    seen = host.sessionStorage.getItem('mcgk-hi') === '1'
    host.sessionStorage.setItem('mcgk-hi', '1')
  } catch {
    // ignore sessionStorage error
  }
  if (!seen && !layout.dock) {
    if (!reduced && !nativeStage) {
      const tx = k.x
      k.x = 0
      k.mode = 'enter'
      walk(tx, () => { if (!k.act) act('wave', 1400) })
    }
    later(() => {
      clap()
      later(() => say(GREET, 3200, 3), 330)
    }, 700)
    if (dayLine && mem.note !== dayKey) {
      later(() => {
        if (say(dayLine, 5200, 3)) {
          mem.note = dayKey
          saveMem()
          if (dayAcc === 'party') confetti(14)
        }
      }, 5200)
    }
  }
  if (!prefs.hinted && !layout.dock) {
    later(() => {
      const hintText = nativeStage
        ? '长按我打开小菜单：能拍封面、换风格、喂爆米花，原地轻揉还能摸摸头哦。'
        : '右键或长按我有个小菜单：能拍封面、换风格、喂爆米花，也能喊助手帮你挑封面。'
      if (say(hintText, 4800, 3)) {
        prefs.hinted = 1
        savePrefs()
      }
    }, seen ? 5000 : 11500)
  }

  root.style.transform = `translate(${k.x}px,0px)`
  surroundings()
  if (layout.dock) dock(layout.dock, true)
  restoreAnchor()
  void hydrateFromCloudStorage()
  k.raf = host.requestAnimationFrame(tick)
  later(sync, 400)
  later(poll, 1800)
  return k
}
