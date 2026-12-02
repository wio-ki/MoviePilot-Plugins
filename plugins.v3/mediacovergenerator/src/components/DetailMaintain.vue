<script setup>
defineProps({
  checks: { type: Array, required: true },
  maintenance: { type: Object, required: true },
  busyAction: { type: String, required: true },
  host: { type: Object, required: true },
  handleCleanCache: { type: Function, required: true },
  handleExportPreset: { type: Function, required: true },
  handleImportPreset: { type: Function, required: true },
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
        <div class="mcg-sub">缓存与容量治理</div>

        <div v-if="maintenance?.cache_breakdown" class="mcg-care">
          <div class="mcg-care-title">
            <span>总存储占用</span>
            <span class="mcg-care-size">
              {{ maintenance.cache_breakdown.total_text }}
              <template v-if="maintenance.cache_breakdown.quota_mb > 0">
                / {{ maintenance.cache_breakdown.quota_mb }} MB
              </template>
            </span>
          </div>
          <div v-if="maintenance.cache_breakdown.quota_mb > 0" class="mcg-quota-bar" aria-label="缓存容量使用率">
            <span :style="{ width: `${Math.min(100, maintenance.cache_breakdown.usage_percent)}%` }" />
          </div>
          <div class="mcg-care-note">
            历史 {{ maintenance.cache_breakdown.output }} · 预览 {{ maintenance.cache_breakdown.preview }} · 素材 {{ maintenance.cache_breakdown.input }} · 字体 {{ maintenance.cache_breakdown.fonts }}
          </div>
        </div>

        <div class="mcg-care">
          <div class="mcg-care-title">
            <span>封面与素材</span>
            <span class="mcg-care-size">{{ maintenance?.cache_images || '0 B' }}</span>
          </div>
          <div class="mcg-care-note">
            删除下载的素材和历史封面。媒体库里已经生效的封面不受影响；自定义保存目录中只会删除插件生成的文件。
          </div>
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--danger mcg-action-btn--sm"
            :disabled="Boolean(busyAction) || !host.isAdmin.value"
            @click="handleCleanCache('images')"
          >
            <VIcon icon="mdi-image-remove-outline" size="15" aria-hidden="true" />
            <span>清理封面与素材</span>
          </button>
        </div>

        <div class="mcg-care">
          <div class="mcg-care-title">
            <span>字体</span>
            <span class="mcg-care-size">{{ maintenance?.cache_fonts || '0 B' }}</span>
          </div>
          <div class="mcg-care-note">
            字体损坏或想重新下载时使用，下次生成时自动重新获取。
          </div>
          <button
            type="button"
            class="mcg-action-btn mcg-action-btn--danger mcg-action-btn--sm"
            :disabled="Boolean(busyAction) || !host.isAdmin.value"
            @click="handleCleanCache('fonts')"
          >
            <VIcon icon="mdi-format-font" size="15" aria-hidden="true" />
            <span>清理字体缓存</span>
          </button>
        </div>

        <div class="mcg-care">
          <div class="mcg-care-title">
            <span>风格方案备份与迁移</span>
            <span class="mcg-care-size">JSON</span>
          </div>
          <div class="mcg-care-note">
            导出当前风格、字体排版、标题配置与单库覆写（自动剥离服务器凭据与本机路径），支持一键导入恢复或分享。
          </div>
          <div class="mcg-care-actions">
            <button
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
              :disabled="Boolean(busyAction)"
              @click="handleExportPreset"
            >
              <VIcon icon="mdi-export" size="15" aria-hidden="true" />
              <span>导出方案</span>
            </button>
            <button
              v-if="host.isAdmin.value"
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
              :disabled="Boolean(busyAction)"
              @click="handleImportPreset"
            >
              <VIcon icon="mdi-import" size="15" aria-hidden="true" />
              <span>导入方案</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
