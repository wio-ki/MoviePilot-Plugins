/**
 * 咔嗒（Kada）常量表、配色、好感等级、彩蛋线索、分端存储合并器、路由台词与粒子 SVG 图标定义。
 */

export const VERSION = 21
export const INK = '#2c3141'
export const MINT = '#58dda3'
export const CHALK = '#f2f2f5'
export const PINK = '#ff7aa2'
export const GOLD = '#f5b942'
export const SIZES = { s: 68, m: 88, l: 112 } as const
export type KadaSizeKey = keyof typeof SIZES
export type KadaProfileKey = 'desktop' | 'mobile'
export const G = 1900
export const CHAR_MS = 28
export const QUOTE_SWITCH_SPEED = 1.4
export const IDLE_POLL_MS = 35000
export const RUNNING_POLL_MS = 2500

export const LEVELS = [0, 10, 30, 70, 140] as const
export const TITLES = ['新搭档', '熟面孔', '老搭档', '金牌搭档', '最佳拍档'] as const
export const EGGS = [
  'orbit', 'shake', 'full', 'action', 'konami',
  'perch', 'roll', 'photo', 'lullaby', 'cite',
  'name', 'fly', 'moon', 'streak', 'jump',
] as const
export type KadaEggKey = (typeof EGGS)[number]

export interface EggHintEntry {
  key: KadaEggKey
  name: string
  desktop: string
  mobile: string
}

export const EGG_HINTS: ReadonlyArray<EggHintEntry> = [
  { key: 'lullaby', name: '哄睡成功', desktop: '慢慢抚摸它好几次', mobile: '在它身上原地轻揉或点「摸摸头」4 次' },
  { key: 'full', name: '吃撑了', desktop: '短时间内连续喂 4 颗爆米花', mobile: '短时间内连续喂 4 颗爆米花' },
  { key: 'shake', name: '抖掉粉笔灰', desktop: '拎起来快速左右摇晃', mobile: '拖住它快速左右摇晃' },
  { key: 'jump', name: '梦想的高度', desktop: '拎起来向上抛一次', mobile: '拖住它轻轻向上一抛' },
  { key: 'konami', name: '导演模式', desktop: '键盘输入上上下下左右左右BA', mobile: '连续快速轻点顶部拍板 4 次' },
  { key: 'action', name: '聚光灯秀', desktop: '键盘直接敲 action', mobile: '导演模式下再连点拍板 3 次' },
  { key: 'roll', name: '骨碌打滚', desktop: '把鼠标放身上滚一下滚轮', mobile: '快速双击它的小脚丫' },
  { key: 'orbit', name: '眼睛转晕', desktop: '绕着它快速画圈', mobile: '在它身上原地快速来回画圈搓动' },
  { key: 'perch', name: '片场看台', desktop: '把它拖到工坊页头封面栏上', mobile: 'Web 端工坊页头解锁，跨端同步计数' },
  { key: 'photo', name: '茄子留影', desktop: '按下 PrintScreen 键留影', mobile: 'Web 端截屏键解锁，跨端同步计数' },
  { key: 'cite', name: '星游记台词', desktop: '让它念一句台词', mobile: '点菜单里的「念一句」' },
  { key: 'name', name: '名字的意义', desktop: '多听它念几次台词碰缘分', mobile: '多点几次「念一句」碰缘分' },
  { key: 'fly', name: '飞向虹海', desktop: '多听它念几次台词碰缘分', mobile: '多点几次「念一句」碰缘分' },
  { key: 'moon', name: '深夜流星', desktop: '23 点后挂机陪伴满半小时', mobile: '23 点后留在页面静静陪它一会' },
  { key: 'streak', name: '七日之约', desktop: '累计相伴满 7 天', mobile: '累计相伴满 7 天' },
]

export const EYES = [
  'open', 'happy', 'sleep', 'wow', 'angry', 'dizzy',
  'love', 'back', 'star', 'wink', 'squeeze', 'sleepy', 'sad',
] as const
export const MOUTHS = ['smile', 'open', 'frown', 'cat', 'yawn', 'flat', 'wavy'] as const
export const MOUTH_OF: Record<string, string> = {
  love: 'cat',
  wink: 'cat',
  star: 'open',
  wow: 'open',
  angry: 'frown',
  sad: 'frown',
  dizzy: 'wavy',
  squeeze: 'wavy',
  sleep: 'flat',
  sleepy: 'flat',
  back: 'flat',
}

export const STYLE_LINES: Record<string, string> = {
  序幕: '序幕：一排画幅慢慢展开，很有开场感。',
  巨幕: '巨幕配宋体片名，很电影院。',
  404: '404！其实什么都没丢，图都在。',
  预告: '预告这款的斜刻度我一格一格数过。',
  环幕: '站在环幕中间，会有点晕。',
  景深: '景深：前面那张飞过来的时候记得眨眼。',
  详情: '详情页风格，像在挑今晚看什么。',
  扇面: '扇面转一格，咔哒一下。',
  百叶: '百叶：片名在左，海报在右，叶片一翻就换片。',
  对开: '对开：海报往下切，颜色往上涨，每张都换一种颜色。',
  月洞: '月洞：一扇顶天的拱龛，画就装在龛里，换片时旧画顺着龛口滑上去。',
  展墙: '展墙：一根横杆上挂着一排画，慢慢往左走，片名竖着写在旁边的说明板上。',
  焦距: '焦距：半按快门绿框锁定，咔擦一声暗钛双帘闪拍切画！',
  叠影: '叠影：美术馆典藏卡堆，前卡飞旋抽回牌底，后卡迎光弹性扶正。',
  胶卷: '胶卷：35mm 镂空齿孔电影胶片，过片那一下太影院了。',
  窥视: '窥视：别一直盯着中间那只眼睛看……它一眨眼，画就换了。',
}

export const PICK_LINES = ['就决定是「{s}」了？好眼光！', '「{s}」！我也最喜欢这款。', '换成「{s}」，我去通知灯光组。']
export const PET_LINES = ['嘿嘿……再擦擦，黑板要干净。', '别擦掉我的场次号啦。', '舒服，拍板都软了。', '再摸一下……就一下。', '（眯起眼睛）']
export const POKE_LINES = ['咔！', '第一场，第一条！', '在呢在呢。', '要拍什么？', 'NG！……开玩笑的。']
export const POKE_MORE_LINES = ['别戳啦～会戳出洞的。', '再戳我就生气了哦！', '你是不是很闲？']
export const IDLE_LINES = ['今天想做哪个库的封面？', '好封面都是一条过的。', '（在黑板上记场次）', 'Take 2 往往比 Take 1 好。', '封面是片库的脸，得拍好看。', '（数了数封面，一张不少）']
export const DIRECTOR_LINES = ['各部门注意——', '这条保一条。', '灯光再暖一点。', '演员就位，安静！', '我说 Action 才能动。']
export const REEL_LINES = ['《{l}》这条我记得，一条就过。', '坐这儿看《{l}》的封面，刚刚好。', '《{l}》的片名排得真稳。', '（低头数封面：{l}……在的）']
export const SLEEP_TALK = ['……再来一条……', '……Cut……呼……', '……爆米花……别抢……', '……这条保一条……']

export const ROUTES: ReadonlyArray<[RegExp, string]> = [
  [/plugin-app\/mediacovergenerator/i, '回到咱们的动态封面工坊啦，开拍吗？'],
  [/dashboard|^\/?#?\/?$/, '回到首页啦，今天也很热闹。'],
  [/subscribe|rss/, '又在追新剧了？带我一个。'],
  [/calendar/, '看看这周有什么新片。'],
  [/rank|discover|recommend|explore/, '推荐里有好看的吗？我帮你挑。'],
  [/resource|search|torrent/, '搜到好资源记得分我一份。'],
  [/download/, '下载中……我帮你盯着进度条。'],
  [/history|transfer/, '翻旧账呢？'],
  [/plugin/, '插件市场，好多新朋友。'],
  [/setting|system/, '设置页要小心哦，别手滑。'],
  [/site/, '站点今天签到了吗？'],
  [/user|profile/, '这是你的主页？好整齐。'],
  [/media|library/, '片库好大，每个都想做成封面。'],
]

export const KONAMI = [
  'arrowup', 'arrowup', 'arrowdown', 'arrowdown',
  'arrowleft', 'arrowright', 'arrowleft', 'arrowright', 'b', 'a',
] as const

export const FXS: Record<string, string> = {
  heart: '<svg viewBox="0 0 16 16"><path d="M8 14C1.5 9.6 1.6 3.4 5 3.4c1.4 0 2.5.9 3 2.1.5-1.2 1.6-2.1 3-2.1 3.4 0 3.5 6.2-3 10.6z" fill="#ff7aa2"/></svg>',
  note: '<svg viewBox="0 0 16 16"><path d="M6 12.2V3.3l7-1.6v8.6" fill="none" stroke="#3fcf93" stroke-width="1.7" stroke-linejoin="round"/><ellipse cx="4.3" cy="12.3" rx="2.3" ry="1.8" fill="#3fcf93"/><ellipse cx="11.3" cy="10.4" rx="2.3" ry="1.8" fill="#3fcf93"/></svg>',
  spark: '<svg viewBox="0 0 16 16"><path d="M8 1q.9 5.3 7 7q-6.1 1.7-7 7q-.9-5.3-7-7q6.1-1.7 7-7z" fill="#f5b942"/></svg>',
  sweat: '<svg viewBox="0 0 16 16"><path d="M8 2q5 6.6 0 11q-5-4.4 0-11z" fill="#7cc8ff"/></svg>',
  dust: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.5" fill="#a3aabd" fill-opacity=".55"/></svg>',
  corn: '<svg viewBox="0 0 16 16"><path d="M5 9.8a3 3 0 1 1 1.2-5.5a3.2 3.2 0 0 1 5.4 1.3a2.9 2.9 0 1 1-.6 5.4q-3 1.7-6-1.2z" fill="#fff3cf" stroke="#dcb45e" stroke-width="1"/></svg>',
  conf: '<svg viewBox="0 0 8 8"><rect y="2" width="8" height="4" rx="1" fill="COLOR"/></svg>',
  glow: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" fill="#fff3cf" fill-opacity=".85"/><circle cx="8" cy="8" r="2.6" fill="#fff"/></svg>',
  chain: '<svg viewBox="0 0 16 16"><path d="M6.4 9.6l3.2-3.2M5 11a2.8 2.8 0 0 1 0-4l1.6-1.6M11 5a2.8 2.8 0 0 1 0 4l-1.6 1.6" fill="none" stroke="#f5b942" stroke-width="1.5" stroke-linecap="round"/></svg>',
  ring: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.6" fill="none" stroke="#ffd98a" stroke-width="1.6"/></svg>',
}

export interface KadaProfileLayout {
  size: KadaSizeKey
  pos: number
  dock: -1 | 0 | 1
}

export interface KadaSharedPrefs {
  quiet: boolean
  stay: boolean
  hinted: number
  director: boolean
}

export interface KadaMemory {
  first: number
  day: string
  days: number
  love: number
  gain: number
  eggs: Record<string, number>
  note: string
}

export interface KadaStoragePayloadV2 {
  v: 2
  prefs: KadaSharedPrefs
  profiles: Partial<Record<KadaProfileKey, KadaProfileLayout>>
  mem: KadaMemory
}

export function normalizeDock(value: unknown): -1 | 0 | 1 {
  if (value === -1 || value === 'left') return -1
  if (value === 1 || value === 'right') return 1
  return 0
}

export function normalizeProfileLayout(
  raw: Record<string, unknown> | null | undefined,
  fallback: KadaProfileLayout,
): KadaProfileLayout {
  const size = raw && typeof raw.size === 'string' && raw.size in SIZES
    ? (raw.size as KadaSizeKey)
    : fallback.size
  const posNum = raw && typeof raw.pos === 'number' && Number.isFinite(raw.pos)
    ? Math.max(0, Math.min(1, raw.pos))
    : fallback.pos
  const dock = raw && 'dock' in raw ? normalizeDock(raw.dock) : fallback.dock
  return { size, pos: posNum, dock }
}

/**
 * 合并云端 v1/v2 存储到当前端：
 * - 人格记忆（好感、天数、彩蛋）与静音/待命/导演模式跨端共享；
 * - 屏幕布局（个头、横坐标、靠边停靠状态）按 desktop / mobile 严格分端隔离。
 */
export function mergeCloudStorageState(
  remote: Record<string, any> | null | undefined,
  profileKey: KadaProfileKey,
  localPrefs: KadaSharedPrefs,
  localLayout: KadaProfileLayout,
  localMem: KadaMemory,
): {
  prefs: KadaSharedPrefs
  layout: KadaProfileLayout
  otherProfile?: KadaProfileLayout
  mem: KadaMemory
} {
  const nextPrefs: KadaSharedPrefs = { ...localPrefs }
  let nextLayout: KadaProfileLayout = { ...localLayout }
  const nextMem: KadaMemory = { ...localMem, eggs: { ...localMem.eggs } }
  let otherProfile: KadaProfileLayout | undefined

  if (!remote || typeof remote !== 'object') {
    return { prefs: nextPrefs, layout: nextLayout, mem: nextMem }
  }

  const rp = remote.prefs || {}
  if (typeof rp.quiet === 'boolean') nextPrefs.quiet = rp.quiet
  if (typeof rp.stay === 'boolean') nextPrefs.stay = rp.stay
  if (typeof rp.director === 'boolean') nextPrefs.director = rp.director
  if (rp.hinted) nextPrefs.hinted = 1

  const otherKey: KadaProfileKey = profileKey === 'mobile' ? 'desktop' : 'mobile'
  if (remote.profiles && typeof remote.profiles === 'object') {
    const ownRemote = remote.profiles[profileKey]
    if (ownRemote && typeof ownRemote === 'object') {
      nextLayout = normalizeProfileLayout(ownRemote, localLayout)
    }
    const peerRemote = remote.profiles[otherKey]
    if (peerRemote && typeof peerRemote === 'object') {
      otherProfile = normalizeProfileLayout(peerRemote, {
        size: otherKey === 'mobile' ? 's' : 'm',
        pos: 0.8,
        dock: 0,
      })
    }
  } else if (profileKey === 'desktop' && rp) {
    // 兼容旧版 v1 数据：仅将其默认 size/pos 迁入 desktop，避免覆盖移动端小尺寸布局
    nextLayout = normalizeProfileLayout(rp, localLayout)
  }

  const rm = remote.mem || {}
  if (+rm.first && (!nextMem.first || +rm.first < nextMem.first)) nextMem.first = +rm.first
  nextMem.days = Math.max(nextMem.days, +rm.days || 0)
  nextMem.love = Math.max(nextMem.love, +rm.love || 0)
  if (rm.day === nextMem.day) nextMem.gain = Math.max(nextMem.gain, +rm.gain || 0)
  if (rm.eggs && typeof rm.eggs === 'object') {
    Object.assign(nextMem.eggs, rm.eggs)
  }
  if (rm.note && !nextMem.note) nextMem.note = String(rm.note)

  return { prefs: nextPrefs, layout: nextLayout, otherProfile, mem: nextMem }
}

export function levelForAffection(affection: number): { level: number; title: string } {
  const safe = Math.max(0, Number(affection) || 0)
  let level = 0
  for (let i = LEVELS.length - 1; i >= 0; i--) {
    if (safe >= LEVELS[i]) {
      level = i
      break
    }
  }
  return { level, title: TITLES[level] }
}
