import federation from '@originjs/vite-plugin-federation'
import vue from '@vitejs/plugin-vue'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [
    vue(),
    {
      name: 'kada-engine',
      resolveId(id) {
        if (id === 'virtual:kada-engine') return '\0virtual:kada-engine'
      },
      async load(id) {
        if (id !== '\0virtual:kada-engine') return
        const page = new URL('./pet.html', import.meta.url)
        this.addWatchFile(fileURLToPath(page))
        const source = await readFile(page, 'utf8')
        const start = source.indexOf('function mcgKada(')
        const end = source.indexOf('\nif(window.parent===window)mcgKada(true);', start)
        if (start < 0 || end < 0) throw new Error('找不到咔嗒的行为引擎')
        return `${source.slice(start, end)}\nexport default mcgKada`
      },
    },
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
      filename: 'remoteEntry.js',
      exposes: {
        './Page': './src/components/Page.vue',
        './Config': './src/components/Config.vue',
        './Dashboard': './src/components/Dashboard.vue',
        './AppPage': './src/components/AppPage.vue',
        './AgentPet': './src/components/AgentPet.vue',
      },
      shared: {
        vue: { requiredVersion: false, import: false, generate: false },
        vuetify: { requiredVersion: false, import: false, generate: false },
        'vuetify/styles': { requiredVersion: false, import: false, generate: false },
      },
      format: 'esm',
    }),
  ],
  build: {
    target: 'esnext',
    minify: true,
    cssCodeSplit: true,
    modulePreload: false,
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
      ],
    },
  },
})
