import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import { isPluginHostSDK, PLUGIN_HOST_SDK_VERSION } from '../sdk/moviepilot/v1'
import { extractEnvelopeMessage, unwrapEnvelope, versionedStaticUrl } from '../utils/host'
import {
  EGG_HINTS,
  EGGS,
  levelForAffection,
  mergeCloudStorageState,
  ROUTES,
  STYLE_LINES,
} from '../pet/kadaConstants'
import { buildKadaSvg, buildStylesheet } from '../pet/kadaAssets'

describe('MoviePilot Frontend SDK v1 contract', () => {
  it('recognizes valid SDK v1 and rejects legacy/invalid objects', () => {
    const valid = {
      apiVersion: PLUGIN_HOST_SDK_VERSION,
      hostVersion: '3.2.15',
      capabilities: ['api', 'files.select'],
      context: { pluginId: 'MediaCoverGenerator', surface: 'page' },
      api: { get: vi.fn() },
      supports: vi.fn(() => true),
    }
    expect(isPluginHostSDK(valid)).toBe(true)
    expect(isPluginHostSDK({ apiVersion: 2 })).toBe(false)
    expect(isPluginHostSDK(null)).toBe(false)
  })

  it('unwraps standard V3 response envelopes safely', () => {
    expect(unwrapEnvelope({ success: true, data: { enabled: true }, message: 'ok' })).toEqual({ enabled: true })
    expect(extractEnvelopeMessage({ success: true, message: ' 已保存 ' })).toBe('已保存')
    expect(() => unwrapEnvelope({ success: false, message: '权限不足' })).toThrow('权限不足')
  })

  it('formats immutable versioned static asset URLs', () => {
    expect(versionedStaticUrl('/api/v1/plugin/file/mediacovergenerator/examples', 'style_1.webp', '2.8.0'))
      .toBe('/api/v1/plugin/file/mediacovergenerator/examples/style_1.webp?v=2.8.0')
  })
})

describe('Kada modularized constants, cross-device storage, and SVG assets', () => {
  it('covers all 16 styles, 15 egg hints, removes workflow route, and computes affection levels', () => {
    expect(Object.keys(STYLE_LINES).length).toBe(16)
    expect(EGG_HINTS.length).toBe(EGGS.length)
    for (const hint of EGG_HINTS) {
      expect(hint.desktop.length).toBeGreaterThan(0)
      expect(hint.mobile.length).toBeGreaterThan(0)
    }
    expect(ROUTES.some(([re]) => re.test('/workflow'))).toBe(false)
    expect(levelForAffection(0)).toEqual({ level: 0, title: '新搭档' })
    expect(levelForAffection(150)).toEqual({ level: 4, title: '最佳拍档' })
  })

  it('merges cloud storage while isolating desktop and mobile layout profiles', () => {
    const remoteV2 = {
      v: 2,
      prefs: { quiet: true, stay: false, hinted: 1, director: true },
      profiles: {
        desktop: { size: 'l', pos: 0.25, dock: -1 },
        mobile: { size: 's', pos: 0.88, dock: 1 },
      },
      mem: { first: 1000, day: '2026-12-02', days: 8, love: 42, gain: 3, eggs: { full: 1 }, note: '' },
    }
    const localPrefs = { quiet: false, stay: false, hinted: 0, director: false }
    const localMem = { first: 2000, day: '2026-12-02', days: 1, love: 5, gain: 1, eggs: { cite: 1 }, note: '' }

    const mobileMerged = mergeCloudStorageState(
      remoteV2,
      'mobile',
      localPrefs,
      { size: 's', pos: 0.8, dock: 0 },
      localMem,
    )
    expect(mobileMerged.layout).toEqual({ size: 's', pos: 0.88, dock: 1 })
    expect(mobileMerged.otherProfile).toEqual({ size: 'l', pos: 0.25, dock: -1 })
    expect(mobileMerged.prefs.director).toBe(true)
    expect(mobileMerged.mem.love).toBe(42)
    expect(mobileMerged.mem.eggs).toEqual({ cite: 1, full: 1 })

    // Legacy v1 payload must not clobber mobile small layout with desktop large size
    const remoteV1 = {
      v: 1,
      prefs: { quiet: false, stay: true, size: 'l', pos: 0.2, hinted: 1 },
      mem: { love: 20, eggs: { shake: 1 } },
    }
    const mobileFromV1 = mergeCloudStorageState(
      remoteV1,
      'mobile',
      localPrefs,
      { size: 's', pos: 0.8, dock: 0 },
      localMem,
    )
    expect(mobileFromV1.layout.size).toBe('s')
    expect(mobileFromV1.prefs.stay).toBe(true)
    expect(mobileFromV1.mem.love).toBe(20)
  })

  it('builds isolated Shadow DOM SVG & stylesheet with App non-interference rules and zero Vuetify leaks', () => {
    const svg = buildKadaSvg()
    const css = buildStylesheet()
    expect(svg).toContain('<svg viewBox="0 0 100 100"')
    expect(css).toContain('.mcgk{')
    expect(css).toContain('.mcgk-stage.native-stage .mcgk-bubble')
    expect(css).toContain('pointer-events:none!important')
    expect(css).not.toMatch(/(^|[}\s])\.v-/)
    expect(css).not.toMatch(/(^|[}\s])\.mdi-/)
  })
})

describe('MoviePilot V3 host CSS cascade shield', () => {
  const pluginRoot = resolve(import.meta.dirname, '../..')

  it('keeps button color variants on compound selectors in workshop.css', () => {
    const rawCss = readFileSync(resolve(pluginRoot, 'src/styles/workshop.css'), 'utf8')
    // 防止单类名按钮变体在被 MP 宿主前移样式后输给 [type=button]{color:inherit}
    expect(rawCss).toContain('.mcg-action-btn.mcg-action-btn--ink')
    expect(rawCss).toContain('.mcg-action-btn.mcg-action-btn--solid')
    expect(rawCss).toContain('.mcg-action-btn.mcg-action-btn--danger')
    expect(rawCss).toContain('.mcg-shell.mcg-dark .mcg-action-btn.mcg-action-btn--ink')
    expect(rawCss).not.toMatch(/(^|[\n}])\s*\.mcg-action-btn--(ink|solid|danger|line|active)\s*\{/m)
  })

  it('applies :not(#mcg-host-shield) to built workshop CSS without boosting universal selectors', () => {
    const assetsDir = resolve(pluginRoot, 'dist/assets')
    if (!existsSync(assetsDir)) return
    const workshopCssName = readdirSync(assetsDir).find(name => /^workshop-.*\.css$/.test(name))
    expect(workshopCssName).toBeTruthy()
    const builtCss = readFileSync(resolve(assetsDir, workshopCssName!), 'utf8')

    // 关键按钮与交互控件必须携带 (1, 0, 0) 宿主护盾，确保压过 MP style-*.css 的 [type=button]{color:inherit}
    expect(builtCss).toContain('.mcg-action-btn:not(#mcg-host-shield).mcg-action-btn--ink{background:#1f2a30;border-color:#1f2a30;color:#faf9f6}')
    expect(builtCss).toContain('.mcg-action-btn:not(#mcg-host-shield).mcg-action-btn--solid{background:var(--mcg-mint);color:var(--mcg-mint-ink)}')
    expect(builtCss).toContain('.mcg-action-btn:not(#mcg-host-shield).mcg-action-btn--danger{')
    expect(builtCss).toContain('.mcg-nav-tab:not(#mcg-host-shield){')
    expect(builtCss).toContain('.mcg-target:not(#mcg-host-shield).mcg-target--on{')
    expect(builtCss).toContain('.mcg-select-menu:not(#mcg-host-shield) *')
    expect(builtCss).toContain('.mcg-select-list:not(#mcg-host-shield) *')
    expect(builtCss).toContain('.mcg-fail-summary:not(#mcg-host-shield){')
    expect(builtCss).toContain('.mcg-lib-note--error:not(#mcg-host-shield){')
    // 不得提升通配规则 `.mcg-shell *` 的权重，且不得泄漏宿主 .v- / .mdi- 选择器
    expect(builtCss).not.toContain('.mcg-shell:not(#mcg-host-shield) *')
    expect(builtCss).not.toMatch(/(^|[}\s])\.v-/)
    expect(builtCss).not.toMatch(/(^|[}\s])\.mdi-/)
  })
})
