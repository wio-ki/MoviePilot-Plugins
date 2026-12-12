import { federation } from '@module-federation/vite'
import vue from '@vitejs/plugin-vue'
import { readFile } from 'node:fs/promises'
import { defineConfig } from 'vite'

export default defineConfig({
  base: './',
  plugins: [
    vue(),
    {
      name: 'kada-agent-avatar',
      async generateBundle() {
        this.emitFile({
          type: 'asset',
          fileName: 'assets/kada-avatar.png',
          source: await readFile(new URL('./src/assets/kada-avatar.png', import.meta.url)),
        })
      },
    },
    federation({
      name: 'MediaCoverGenerator',
      filename: 'assets/remoteEntry.js',
      exposes: {
        './Page': './src/components/Page.vue',
        './Config': './src/components/Config.vue',
        './Dashboard': './src/components/Dashboard.vue',
        './AppPage': './src/components/AppPage.vue',
        './AgentPet': './src/components/AgentPet.vue',
      },
      dts: false,
      shared: {
        vue: { requiredVersion: false, generate: false, import: false, singleton: true },
        vuetify: { requiredVersion: false, generate: false, import: false, singleton: true },
        'vuetify/styles': { requiredVersion: false, generate: false, import: false, singleton: true },
      },
    }),
  ],
  build: {
    target: 'esnext',
    minify: true,
    cssCodeSplit: true,
    modulePreload: false,
    emptyOutDir: true,
  },
  css: {
    postcss: {
      plugins: [
        {
          postcssPlugin: 'internal:charset-removal',
          AtRule: {
            charset: atRule => atRule.name === 'charset' && atRule.remove(),
          },
        },
        {
          postcssPlugin: 'vuetify-filter',
          Root(root) {
            const sourcePath = root.source?.input?.file?.replaceAll('\\', '/') || ''
            if (sourcePath.includes('/node_modules/vuetify/') || sourcePath.includes('/node_modules/@mdi/')) {
              root.nodes = []
              return
            }
            root.walkRules(rule => {
              if (rule.selector && (rule.selector.includes('.v-') || rule.selector.includes('.mdi-'))) {
                rule.remove()
              }
            })
          },
        },
        /**
         * MoviePilot V3 宿主样式顺序护盾（一劳永逸修复 Web 端插件样式被宿主 reset 覆盖的问题）
         *
         * 根因说明：
         * MoviePilot V3 Web 宿主（usePluginStyleLease / mp-host-styles-start）会通过 MutationObserver
         * 强行把所有插件的 <link rel="stylesheet"> 挪到宿主主样式表 style-*.css **之前**，以防插件污染宿主。
         * 宿主 style-*.css 靠后加载，其中包含 Vuetify 全局 reset：
         *   `button, [type=button], [type=reset], [type=submit], [role=button] { cursor: pointer; color: inherit; }`
         * 属性选择器 `[type=button]` 特异度为 (0, 1, 0)。插件内任何单类名规则（如 `.mcg-action-btn--ink`、
         * `.mcg-action-btn--solid`、`.mcg-action-btn--danger`、`.mcg-target--on` 等）特异度同样是 (0, 1, 0)，
         * 在排到宿主样式之前后就会输给 `[type=button] { color: inherit }`，导致浅色模式下深底保存按钮退化成黑底黑字、
         * 深色模式下薄荷绿按钮变成亮底白字等问题。
         *
         * 防御策略：
         * 在构建期为 workshop.css 中每条 `.mcg-*` 规则的首个类名注入标准 CSS3 伪类 `:not(#mcg-host-shield)`
         * （不触碰 `@keyframes` 与 `.mcg-shell *` 通配规则），统一附加 (1, 0, 0) 特异度且完全不使用 `!important`：
         * 1. 稳定压过宿主现在及未来任意类/属性组合 reset（如 `html[data-theme=plain] [type=button]` 等）；
         * 2. 100% 保持插件内部各规则之间的相对权重与覆盖顺序（基础类 < 修饰类 < :hover/:disabled < .mcg-dark）；
         * 3. 不影响 Vuetify `!important` 工具类（如 mb-0 / mt-5 / px-4）与宿主 plain/native-chrome `!important` 规则；
         * 4. 兼容 teleport 到 `.mcg-shell` 之外的弹窗/下拉（如 Lightbox、VSelect #no-data、Dashboard 卡片）；
         * 5. 未来新增任何 `.mcg-*` 按钮或控件样式时自动生效，杜绝再次踩坑。
         *
         * 警告：切勿移除此插件或将其替换为 `:where(...)`（`:where` 会把特异度降为 0）。
         */
        {
          postcssPlugin: 'mcg-host-cascade-shield',
          Root(root) {
            const sourcePath = root.source?.input?.file?.replaceAll('\\', '/') || ''
            if (!sourcePath.endsWith('/src/styles/workshop.css')) return

            const splitTopLevelSelectors = selectorList => {
              const parts = []
              let current = ''
              let parenDepth = 0
              let bracketDepth = 0
              for (const ch of selectorList) {
                if (ch === '(') parenDepth += 1
                else if (ch === ')') parenDepth = Math.max(0, parenDepth - 1)
                else if (ch === '[') bracketDepth += 1
                else if (ch === ']') bracketDepth = Math.max(0, bracketDepth - 1)
                if (ch === ',' && parenDepth === 0 && bracketDepth === 0) {
                  parts.push(current.trim())
                  current = ''
                } else {
                  current += ch
                }
              }
              if (current.trim()) parts.push(current.trim())
              return parts
            }

            root.walkRules(rule => {
              if (!rule.selector) return
              if (rule.parent?.type === 'atrule' && /keyframes$/i.test(rule.parent.name)) return

              rule.selector = splitTopLevelSelectors(rule.selector)
                .map(sel => {
                  // 不提升通配选择器 `.mcg-shell *` 的权重，避免意外干扰宿主 Vuetify 内部元素
                  if (/^\.mcg-shell\s+\*/.test(sel)) return sel
                  if (sel.includes(':not(#mcg-host-shield)')) return sel
                  return sel.replace(/(\.mcg-[a-zA-Z0-9_-]+)/, '$1:not(#mcg-host-shield)')
                })
                .join(', ')
            })
          },
        },
      ],
    },
  },
})
