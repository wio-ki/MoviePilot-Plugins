<script setup>
defineProps({
  checks: { type: Array, required: true },
  maintenance: { type: Object, required: true },
  busyAction: { type: String, required: true },
  handleCleanCache: { type: Function, required: true },
})
</script>

<template>
  <section role="tabpanel">
    <div class="mcg-cols">
      <div>
        <div class="mcg-sub">运行检查</div>
        <div v-for="(item, idx) in checks" :key="idx" class="mcg-check">
          <VIcon
            :icon="item.ok ? 'mdi-check-circle-outline' : 'mdi-alert-circle-outline'"
            :color="item.ok ? 'var(--mp-accent, #2FA97C)' : '#D9604A'"
            size="18"
            aria-hidden="true"
          />
          <div>
            <div>{{ item.title }}</div>
            <div v-if="item.note" class="mcg-check-note">{{ item.note }}</div>
          </div>
        </div>
      </div>

      <div>
        <div class="mcg-sub">缓存清理</div>
        <div class="mcg-care">
          <div class="mcg-care-title">
            <span>封面与素材</span>
            <span class="mcg-care-size">{{ maintenance.cache_images }}</span>
          </div>
          <div class="mcg-care-note">
            删除下载的素材和历史封面。媒体库里已经生效的封面不受影响；自定义保存目录中只会删除插件生成的文件。
          </div>
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--danger mcg-action-btn--sm"
            :disabled="Boolean(busyAction)"
            @click="handleCleanCache('images')"
          >
            <VIcon icon="mdi-image-remove-outline" size="15" aria-hidden="true" />
            <span>清理封面与素材</span>
          </button>
        </div>

        <div class="mcg-care">
          <div class="mcg-care-title">
            <span>字体</span>
            <span class="mcg-care-size">{{ maintenance.cache_fonts }}</span>
          </div>
          <div class="mcg-care-note">
            字体损坏或想重新下载时使用，下次生成时自动重新获取。
          </div>
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--danger mcg-action-btn--sm"
            :disabled="Boolean(busyAction)"
            @click="handleCleanCache('fonts')"
          >
            <VIcon icon="mdi-format-font" size="15" aria-hidden="true" />
            <span>清理字体缓存</span>
          </button>
        </div>
      </div>
    </div>
  </section>
</template>
