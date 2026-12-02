<script setup>
defineProps({
  historyItems: { type: Array, required: true },
  state: { type: Object, required: true },
  historyTotal: { type: Number, required: true },
  historyLimit: { type: Number, required: true },
  busyAction: { type: String, required: true },
  sectionLoading: { type: String, required: true },
  host: { type: Object, required: true },
  openLightbox: { type: Function, required: true },
  handleApplyCover: { type: Function, required: true },
  handleDeleteCover: { type: Function, required: true },
  handleHistoryMore: { type: Function, required: true },
})
</script>

<template>
  <section role="tabpanel">
    <div class="mcg-bar">
      <div class="mcg-lead">
        每个媒体库最多保留 {{ state.history_limit }} 张，点击封面可查看大图、一键重新应用到媒体库、{{ host.isAppRuntime.value ? '保存到相册或分享' : '下载原图' }}。
      </div>
    </div>

    <div v-if="!historyItems.length" class="mcg-empty">
      <VIcon icon="mdi-image-multiple-outline" size="34" aria-hidden="true" />
      <div>还没有生成记录，生成一次封面后会出现在这里。</div>
    </div>

    <template v-else>
      <div class="mcg-history">
        <div v-for="item in historyItems" :key="item.name" class="mcg-cover-card">
          <button
            type="button"
            class="mcg-cover-thumb-btn"
            :aria-label="`查看 ${item.title} 封面大图`"
            @click="openLightbox(item)"
          >
            <img :src="host.normalizePluginUrl(item.src)" :alt="item.title" loading="lazy" decoding="async">
            <span v-if="item.is_animated" class="mcg-cover-badge">{{ item.mime_type === 'image/webp' ? 'WEBP' : 'GIF' }}</span>
          </button>
          <div class="mcg-cover-meta">
            <div class="mcg-cover-text">
              <div class="mcg-cover-name" :title="item.title">{{ item.title }}</div>
              <div class="mcg-cover-sub">{{ item.mtime }} · {{ item.size }}</div>
            </div>
            <button
              v-if="item.target_library_key"
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-action-btn--icon"
              aria-label="重新应用到媒体库"
              title="重新应用到媒体库"
              :disabled="Boolean(busyAction)"
              @click="handleApplyCover(item)"
            >
              <VIcon icon="mdi-restore" size="17" :color="host.accentColor" aria-hidden="true" />
            </button>
            <button
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-action-btn--icon"
              aria-label="删除封面"
              title="删除"
              :disabled="Boolean(busyAction)"
              @click="handleDeleteCover(item)"
            >
              <VIcon icon="mdi-delete-outline" size="17" color="#D9604A" aria-hidden="true" />
            </button>
          </div>
        </div>
      </div>

      <div v-if="historyTotal > historyLimit" class="mcg-more">
        <button
          type="button"
          class="mcg-action-btn mcg-action-btn--line"
          :disabled="Boolean(busyAction || sectionLoading)"
          @click="handleHistoryMore"
        >
          显示更多（还有 {{ Math.max(0, historyTotal - historyItems.length) }} 张）
        </button>
      </div>
    </template>
  </section>
</template>
