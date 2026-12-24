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
    expect(css).toContain('.mcgk-stage,.mcgk-stage>svg,.mcgk-stage .k-hit{touch-action:none}')
    expect(css).not.toMatch(/(^|[}\s])\.v-/)
    expect(css).not.toMatch(/(^|[}\s])\.mdi-/)
  })
})

describe('MoviePilot V3 host CSS cascade shield & permanent color immunity', () => {
  const pluginRoot = resolve(import.meta.dirname, '../..')

  function collectSourceFiles(dir: string): string[] {
    const out: string[] = []
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = resolve(dir, entry.name)
      if (entry.isDirectory()) {
        if (entry.name === '__tests__' || entry.name === 'node_modules') continue
        out.push(...collectSourceFiles(full))
      } else if (/\.(vue|ts|js|css)$/.test(entry.name)) {
        out.push(full)
      }
    }
    return out
  }

  it('keeps button color variants on compound selectors in workshop.css', () => {
    const rawCss = readFileSync(resolve(pluginRoot, 'src/styles/workshop.css'), 'utf8')
    // 防止单类名按钮变体在被 MP 宿主前移样式后输给 [type=button]{color:inherit}
    expect(rawCss).toContain('.mcg-action-btn.mcg-action-btn--ink')
    expect(rawCss).toContain('.mcg-action-btn.mcg-action-btn--solid')
    expect(rawCss).toContain('.mcg-action-btn.mcg-action-btn--danger')
    expect(rawCss).toContain('.mcg-shell.mcg-dark .mcg-action-btn.mcg-action-btn--ink')
    expect(rawCss).not.toMatch(/(^|[\n}])\s*\.mcg-action-btn--(ink|solid|danger|line|active)\s*\{/m)
  })

  it('severs all host color variable dependencies so MP updates can never shift plugin UI colors', () => {
    const files = collectSourceFiles(resolve(pluginRoot, 'src'))
    const forbiddenHostColorReads = [
      /var\(\s*--mp-accent\b/,
      /var\(\s*--mp-text-primary\b/,
      /var\(\s*--mp-text-secondary\b/,
      /var\(\s*--mp-divider\b/,
      /var\(\s*--mp-surface-border\b/,
      /var\(\s*--mp-surface-glass\b/,
      /var\(\s*--mp-chip-fill\b/,
      /var\(\s*--mp-surface-elevated\b/,
      /var\(\s*--v-theme-on-surface\b/,
      /var\(\s*--v-theme-surface\b/,
    ]
    for (const file of files) {
      const raw = readFileSync(file, 'utf8')
      // 剔除注释后再检查真实代码，防止历史说明注释误报，同时 100% 拦截任何真实回流引用
      const content = raw.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/.*$/gm, '$1')
      for (const pattern of forbiddenHostColorReads) {
        expect(content, `${file} must not read volatile host color var ${pattern}`).not.toMatch(pattern)
      }
      if (file.endsWith('.vue')) {
        // 禁止在 Vuetify 控件上直写裸 color="primary"，防止被宿主紫色主题劫持
        expect(content, `${file} must not hardcode Vuetify color="primary"`).not.toMatch(/\bcolor="primary"/)
      }
    }
    // 全部顶层容器与弹窗必须挂载 mcg-theme-scope（或 dialogContentClass），保证变量防火墙生效
    const workshopPage = readFileSync(resolve(pluginRoot, 'src/components/WorkshopPage.vue'), 'utf8')
    const workshopConfig = readFileSync(resolve(pluginRoot, 'src/components/WorkshopConfig.vue'), 'utf8')
    const dashboard = readFileSync(resolve(pluginRoot, 'src/components/Dashboard.vue'), 'utf8')
    const fileBrowser = readFileSync(resolve(pluginRoot, 'src/components/ServerFileBrowserModal.vue'), 'utf8')
    expect(workshopPage).toContain('class="mcg-shell mcg-theme-scope"')
    expect(workshopPage).toContain(':content-class="host.dialogContentClass.value"')
    expect(workshopConfig).toContain('class="mcg-shell mcg-theme-scope mcg-form"')
    expect(dashboard).toContain('class="mcg-dash mcg-theme-scope"')
    expect(fileBrowser).toContain(':content-class="host.dialogContentClass.value"')
  })

  it('applies (2, 0, 0) cascade shield and full subtree variable firewall to built workshop CSS', () => {
    const assetsDir = resolve(pluginRoot, 'dist/assets')
    if (!existsSync(assetsDir)) return
    const workshopCssName = readdirSync(assetsDir).find(name => /^workshop-.*\.css$/.test(name))
    expect(workshopCssName).toBeTruthy()
    const builtCss = readFileSync(resolve(assetsDir, workshopCssName!), 'utf8')

    // 关键按钮与交互控件必须携带 (2, 0, 0) 双重宿主护盾，稳压现在及未来任意类/属性乃至单 ID 宿主 reset
    expect(builtCss).toContain('.mcg-action-btn:not(#mcg-host-shield):not(#mcg-host-shield-2).mcg-action-btn--ink{background:#1f2a30;border-color:#1f2a30;color:#faf9f6}')
    expect(builtCss).toContain('.mcg-action-btn:not(#mcg-host-shield):not(#mcg-host-shield-2).mcg-action-btn--solid{background:var(--mcg-mint);color:var(--mcg-mint-ink)}')
    expect(builtCss).toContain('.mcg-action-btn:not(#mcg-host-shield):not(#mcg-host-shield-2).mcg-action-btn--danger{')
    expect(builtCss).toContain('.mcg-nav-tab:not(#mcg-host-shield):not(#mcg-host-shield-2){')
    expect(builtCss).toContain('.mcg-target:not(#mcg-host-shield):not(#mcg-host-shield-2).mcg-target--on{')
    // 全子树变量防火墙必须覆盖所有后代元素并携带 (2, 0, 0) 护盾，压过每个子项上的 .v-theme--plain / .v-theme--glass
    expect(builtCss).toContain('.mcg-theme-scope:not(#mcg-host-shield):not(#mcg-host-shield-2) *')
    expect(builtCss).toMatch(/--v-theme-primary:\s*42,\s*143,\s*107/)
    expect(builtCss).toMatch(/--v-theme-primary:\s*111,\s*224,\s*176/)
    expect(builtCss).not.toMatch(/var\(\s*--mp-accent\b/)
    expect(builtCss).not.toMatch(/var\(\s*--v-theme-on-surface\b/)
    expect(builtCss).toContain('.mcg-select-menu:not(#mcg-host-shield):not(#mcg-host-shield-2) *')
    expect(builtCss).toContain('.mcg-select-list:not(#mcg-host-shield):not(#mcg-host-shield-2) *')
    expect(builtCss).toContain('.mcg-fail-summary:not(#mcg-host-shield):not(#mcg-host-shield-2){')
    expect(builtCss).toContain('.mcg-lib-note--error:not(#mcg-host-shield):not(#mcg-host-shield-2){')
    expect(builtCss).toContain('.mcg-fb-card:not(#mcg-host-shield):not(#mcg-host-shield-2){')
    expect(builtCss).toContain('.mcg-fb-row:not(#mcg-host-shield):not(#mcg-host-shield-2).mcg-fb-row--file.mcg-fb-row--selected{')
    expect(builtCss).toContain('.mcg-wave-dot:not(#mcg-host-shield):not(#mcg-host-shield-2){')
    expect(builtCss).toContain('.mcg-fixed-footer:not(#mcg-host-shield):not(#mcg-host-shield-2){')
    expect(builtCss).toContain('.mcg-form-scroll:not(#mcg-host-shield):not(#mcg-host-shield-2){')
    expect(builtCss).toContain('.app-responsive-input--field .app-responsive-input__control')
    expect(builtCss).toContain('.mcg-select-count:not(#mcg-host-shield):not(#mcg-host-shield-2)')
    expect(builtCss).toContain('.app-responsive-input--field .app-responsive-input__native>div>div>div:not([data-no-activator]):has(>[role=button],>button)')
    // 多端多选下拉框必须统一采用单行「已选 N 项」计数展示，禁止回退到 Web 端多行 chips 撑高；
    // 轮换风格必须拆分为独立 Cron 且受「定时轮换风格」开关控制，并采用有序 RotateStyleEditor
    const workshopConfig = readFileSync(resolve(pluginRoot, 'src/components/WorkshopConfig.vue'), 'utf8')
    const detailLibraries = readFileSync(resolve(pluginRoot, 'src/components/DetailLibraries.vue'), 'utf8')
    expect(workshopConfig).not.toContain('appSelectionSlot')
    expect(workshopConfig).not.toContain(':chips=')
    expect(workshopConfig).not.toContain('closable-chips')
    expect(workshopConfig).toContain('class="mcg-select-count"')
    expect(workshopConfig).toContain('定时更新现有封面（5 位 Cron）')
    expect(workshopConfig).toContain('定时轮换风格（5 位 Cron）')
    expect(workshopConfig).toContain("label: '每半小时', value: '*/30 * * * *'")
    expect(workshopConfig).toContain("label: '每1小时', value: '0 * * * *'")
    expect(workshopConfig).toContain("label: '每天03:00', value: '0 3 * * *'")
    expect(workshopConfig).toContain('<RotateStyleEditor')
    expect(workshopConfig).not.toContain('draft.rotate_style || draft.rotate_styles.length')
    expect(workshopConfig).not.toContain('保存后立即更新一次')
    expect(workshopConfig).not.toContain('等待媒体服务器扫描完成')
    expect(workshopConfig).toContain('v-if="draft.transfer_monitor"')
    expect(workshopConfig).toContain('入库更新延迟（默认 60 秒）')
    expect(workshopConfig).not.toContain('ConfigStyle.vue')
    expect(workshopConfig).not.toContain("key: 'style'")
    expect(workshopConfig).toContain('has_builtin_template')
    const configStorage = readFileSync(resolve(pluginRoot, 'src/components/ConfigStorage.vue'), 'utf8')
    const configTitle = readFileSync(resolve(pluginRoot, 'src/components/ConfigTitle.vue'), 'utf8')
    expect(configStorage).not.toContain('自定义图片目录')
    expect(configStorage).not.toContain('covers_input')
    expect(configTitle).toContain('按内置模板一键生成')
    expect(configTitle).toContain('unmatchedLibraries')
    expect(configTitle).not.toContain('按媒体库补全模板')
    expect(configTitle).not.toContain('快速添加媒体库')
    expect(builtCss).toContain('.mcg-unmatched-libs:not(#mcg-host-shield):not(#mcg-host-shield-2)')
    expect(builtCss).toContain('.mcg-target:not(#mcg-host-shield):not(#mcg-host-shield-2).mcg-unmatched-chip')
    expect(detailLibraries).toContain('v-if="state.rotate_style"')
    expect(detailLibraries).toContain('<RotateStyleEditor')
    expect(detailLibraries).not.toContain('addRotateStyle')
    expect(builtCss).toContain('.mcg-rot-box:not(#mcg-host-shield):not(#mcg-host-shield-2)')
    expect(builtCss).toContain('.mcg-rot-menu:not(#mcg-host-shield):not(#mcg-host-shield-2)')
    // 弹窗安全防线：目录浏览正文必须允许收缩（min-block-size:0），禁止回退为 200px 导致移动 Web 底栏裁切
    expect(builtCss).not.toContain('.mcg-fb-body:not(#mcg-host-shield):not(#mcg-host-shield-2){flex:1 1 auto;min-block-size:200px')
    expect(builtCss).toContain('.mcg-fb-body:not(#mcg-host-shield):not(#mcg-host-shield-2){flex:1 1 auto;min-block-size:0')
    expect(builtCss).toContain('.mcg-dialog:not(#mcg-host-shield):not(#mcg-host-shield-2){color:var(--mcg-ink);max-block-size:calc(100dvh - 32px)}')
    expect(builtCss).toContain('.mcg-lightbox-img:not(#mcg-host-shield):not(#mcg-host-shield-2){width:100%;max-block-size:min(44dvh,420px)')
    // 不得提升通配布局规则 `.mcg-shell *` 的权重，且不得泄漏宿主 .v- / .mdi- 选择器
    expect(builtCss).not.toContain('.mcg-shell:not(#mcg-host-shield):not(#mcg-host-shield-2) *')
    expect(builtCss).not.toContain('.mcg-shell:not(#mcg-host-shield) *')
    expect(builtCss).not.toMatch(/(^|[}\s])\.v-/)
    expect(builtCss).not.toMatch(/(^|[}\s])\.mdi-/)
  })
})
