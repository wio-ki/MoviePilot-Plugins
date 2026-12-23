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
         * MoviePilot V3 宿主样式顺序护盾（一劳永逸防止 MP 主程序更新覆盖插件 UI 颜色）
         *
         * 根因说明：
         * MoviePilot V3 Web 宿主（usePluginStyleLease / mp-host-styles-start）会通过 MutationObserver
         * 强行把所有插件的 <link rel="stylesheet"> 挪到宿主主样式表 style-*.css **之前**，以防插件污染宿主。
         * 宿主 style-*.css 与 `<style id="vuetify-theme-stylesheet">` 靠后加载，包含：
         * 1. Vuetify 全局 reset：`[type=button], [role=button] { color: inherit; cursor: pointer; }`；
         * 2. Vuetify 主题重声明：`.v-theme--plain` / `.v-theme--glass` 在每个子控件上重声明 `--v-theme-primary`（紫色）；
         * 3. 未来 MP 更新可能新增的 `#app ...` / `html[data-theme=...] ...` 高权重宿主规则。
         *
         * 防御策略（五层免疫之一 · 构建期 (2, 0, 0) 特异度护盾）：
         * 在构建期为插件 `/src/` 下全部 CSS 中每条 `.mcg-*` 规则的首个类名注入双重标准 CSS3 伪类
         * `:not(#mcg-host-shield):not(#mcg-host-shield-2)`（不触碰 `@keyframes` 与 `.mcg-shell *` 通配规则），
         * 统一附加 (2, 0, 0) 特异度且完全不使用 `!important`：
         * 1. 稳定压过宿主现在及未来任意类/属性组合乃至单 ID 规则（如 `#app [type=button]`、`html[data-theme=glass] .v-theme--plain`）；
         * 2. 100% 保持插件内部各规则之间的相对权重与覆盖顺序（基础类 < 修饰类 < :hover/:disabled < .mcg-dark < .mcg-select-menu）；
         * 3. 不影响 Vuetify `!important` 工具类（如 mb-0 / mt-5 / px-4）与宿主布局壳层规则；
         * 4. 兼容 teleport 到 `.mcg-shell` 之外的弹窗/下拉（`.mcg-dialog`、`.mcg-select-menu`、`.mcg-dash`）；
         * 5. 配合 workshop.css 内的 `.mcg-theme-scope, .mcg-theme-scope *` 宿主变量防火墙与零 `--mp-*` 色值依赖，
         *    彻底做到「无论 MoviePilot 主程序未来如何更新主题色或重置样式，插件 UI 配色纹丝不动」。
         *
         * 警告：切勿移除此插件或将其替换为 `:where(...)`（`:where` 会把特异度降为 0）。
         */
        {
          postcssPlugin: 'mcg-host-cascade-shield',
          Root(root) {
            const sourcePath = root.source?.input?.file?.replaceAll('\\', '/') || ''
            if (!sourcePath.includes('/src/') || sourcePath.includes('/node_modules/')) return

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
                  // 不提升通配布局规则 `.mcg-shell *` 的权重，避免意外干扰宿主 Vuetify 内部元素；
                  // `.mcg-theme-scope *` 与 `.mcg-select-menu *` 仅覆写 CSS 自定义属性，需要携带护盾以压过 `.v-theme--plain`
                  if (/^\.mcg-shell\s+\*/.test(sel)) return sel
                  if (sel.includes(':not(#mcg-host-shield)')) return sel
                  return sel.replace(/(\.mcg-[a-zA-Z0-9_-]+)/, '$1:not(#mcg-host-shield):not(#mcg-host-shield-2)')
                })
                .join(', ')
            })
          },
        },
      ],
    },
  },
})
