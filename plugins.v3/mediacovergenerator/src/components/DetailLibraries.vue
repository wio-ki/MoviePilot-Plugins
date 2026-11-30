<script setup>
defineProps({
  libraries: { type: Array, required: true },
  ownStyleCount: { type: Number, required: true },
  state: { type: Object, required: true },
  formatStyleLabel: { type: Function, required: true },
  busyAction: { type: String, required: true },
  running: { type: Boolean, required: true },
  handleResetAllStyles: { type: Function, required: true },
  handleAssignStyles: { type: Function, required: true },
  handleSelectTarget: { type: Function, required: true },
  handleGenerateLibrary: { type: Function, required: true },
  openLibraryCover: { type: Function, required: true },
  host: { type: Object, required: true },
})
</script>

<template>
  <section role="tabpanel">
    <div v-if="!libraries.length" class="mcg-empty">
      <VIcon icon="mdi-folder-off-outline" size="34" aria-hidden="true" />
      <div>还没有可用的媒体库，请在设置中选择媒体服务器并保存。</div>
    </div>

    <template v-else>
      <div class="mcg-bar">
        <div class="mcg-lead">
          <template v-if="ownStyleCount">
            {{ ownStyleCount }} 个媒体库单独设置了风格，其余跟随默认风格「{{ formatStyleLabel(state.style_index, state.style_variant) }}」。
          </template>
          <template v-else>
            所有媒体库都跟随默认风格「{{ formatStyleLabel(state.style_index, state.style_variant) }}」。
          </template>
          <template v-if="state.rotate_style">
            {{ state.cron ? ' 定时轮换已开启：每次定时更新各换下一款。' : ' 定时轮换已打开，但尚未设置 Cron 表达式。' }}
          </template>
        </div>
        <div class="mcg-banner-actions">
          <button
            v-if="ownStyleCount"
            type="button"
            class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
            :disabled="Boolean(busyAction)"
            @click="handleResetAllStyles"
          >
            <VIcon icon="mdi-restore" size="15" aria-hidden="true" />
            <span>全部恢复默认</span>
          </button>
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
            :disabled="Boolean(busyAction)"
            @click="handleAssignStyles(false)"
          >
            <VIcon icon="mdi-format-list-numbered" size="15" aria-hidden="true" />
            <span>依次分配 01–{{ String(state.style_count || 16).padStart(2, '0') }}</span>
          </button>
          <button
            v-if="!running"
            type="button"
            class="mcg-action-btn mcg-action-btn--sm"
            :disabled="Boolean(busyAction)"
            @click="handleAssignStyles(true)"
          >
            <VIcon icon="mdi-play" size="15" aria-hidden="true" />
            <span>分配并生成</span>
          </button>
        </div>
      </div>

      <div class="mcg-libs">
        <div v-for="lib in libraries" :key="lib.key" class="mcg-lib">
          <button
            v-if="lib.thumb"
            type="button"
            class="mcg-lib-art mcg-lib-art--clickable"
            :title="`预览 ${lib.name} 当前封面`"
            @click="openLibraryCover(lib)"
          >
            <img :src="host.normalizePluginUrl(lib.thumb)" :alt="lib.name" loading="lazy">
          </button>
          <div v-else class="mcg-lib-art" aria-hidden="true">
            <VIcon icon="mdi-image-outline" size="22" />
          </div>

          <div class="mcg-lib-info">
            <div class="mcg-lib-name" :title="lib.name">{{ lib.name }}</div>
            <div class="mcg-lib-note" :title="lib.status?.message || ''">
              <template v-if="lib.status && !lib.status.ok && lib.status.message">
                {{ lib.status.message }}
              </template>
              <template v-else-if="lib.status">
                {{ lib.status.time || '' }} · {{ lib.status.style || '' }}
              </template>
              <template v-else>
                {{ lib.server || '' }} · 尚未生成
              </template>
            </div>
            <div class="mcg-lib-tags">
              <span v-if="lib.own_style" class="mcg-chip mcg-chip--accent">
                {{ formatStyleLabel(lib.own_index, lib.own_variant) }}
              </span>
              <span v-else class="mcg-chip">跟随默认</span>

              <span
                v-if="lib.status"
                class="mcg-chip"
                :class="{
                  'mcg-chip--ok': (lib.status.outcome || (lib.status.ok ? 'uploaded' : 'failed')) === 'uploaded',
                  'mcg-chip--bad': (lib.status.outcome || (lib.status.ok ? 'uploaded' : 'failed')) === 'failed',
                }"
              >
                {{
                  ({ uploaded: '已上传', failed: '失败', local: '已保存到本地', skipped: '已跳过' })[
                    lib.status.outcome || (lib.status.ok ? 'uploaded' : 'failed')
                  ] || lib.status.outcome
                }}
              </span>
              <span v-if="!lib.active" class="mcg-chip">不参与批量更新</span>
            </div>
          </div>

          <div class="mcg-lib-actions">
            <button
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
              :disabled="Boolean(busyAction)"
              @click="handleSelectTarget(lib.encoded_key)"
            >
              换风格
            </button>
            <button
              v-if="!running"
              type="button"
              class="mcg-action-btn mcg-action-btn--sm"
              :disabled="Boolean(busyAction)"
              @click="handleGenerateLibrary(lib, 'update')"
            >
              生成
            </button>
            <template v-if="!running && lib.zspace">
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--sm"
                :disabled="Boolean(busyAction)"
                @click="handleGenerateLibrary(lib, 'local')"
              >
                仅生成 GIF
              </button>
              <button
                type="button"
                class="mcg-action-btn mcg-action-btn--sm"
                :disabled="Boolean(busyAction)"
                @click="handleGenerateLibrary(lib, 'retry')"
              >
                重试上传
              </button>
            </template>
          </div>
        </div>
      </div>
    </template>
  </section>
</template>
