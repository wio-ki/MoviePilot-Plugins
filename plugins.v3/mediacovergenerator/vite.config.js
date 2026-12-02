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
      ],
    },
  },
})
