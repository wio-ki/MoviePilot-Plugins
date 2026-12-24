<script setup>
const props = defineProps({
  draft: { type: Object, required: true },
  meta: { type: Object, required: true },
  host: { type: Object, required: true },
})

async function pickInputDir() {
  const path = await props.host.selectHostDirectory({
    title: '选择自定义图片目录',
    scope: 'storage',
    initialPath: String(props.draft.covers_input || '').trim() || props.meta?.custom_dir_root || undefined,
  })
  if (path) props.draft.covers_input = path
}

async function pickOutputDir() {
  const path = await props.host.selectHostDirectory({
    title: '选择历史封面保存目录',
    scope: 'storage',
    initialPath: String(props.draft.covers_output || '').trim() || props.meta?.output_dir_root || undefined,
  })
  if (path) props.draft.covers_output = path
}
</script>

<template>
  <section role="tabpanel">
    <div class="mcg-section">
      <div class="mcg-section-head">
        <div class="mcg-section-title">自定义图片</div>
        <div class="mcg-section-note">不想用媒体库图片时可指定自己的素材目录（与媒体库同名的子目录）；也可在「媒体库」页直接上传单库素材</div>
      </div>
      <VRow>
        <VCol cols="12">
          <div class="mcg-inline-field mcg-inline-field--single">
            <VTextField
              v-model="draft.covers_input"
              label="自定义图片目录"
              hint="如 /mnt/custom/电影/a.jpg 则填 /mnt/custom，插件不会改动该目录"
              persistent-hint
              prepend-inner-icon="mdi-folder-image"
              clearable
              density="comfortable"
              variant="outlined"
              :color="host.accentColor"
            />
            <button
              v-if="host.canBrowseServer.value"
              type="button"
              class="mcg-action-btn mcg-action-btn--line"
              @click="pickInputDir"
            >
              <VIcon icon="mdi-folder-search-outline" size="16" aria-hidden="true" />
              <span>浏览目录</span>
            </button>
          </div>
        </VCol>
      </VRow>
    </div>

    <div class="mcg-section">
      <div class="mcg-section-head">
        <div class="mcg-section-title">历史封面</div>
        <div class="mcg-section-note">生成结果的本地备份，可在详情页查看、一键重新应用、下载、保存到相册或删除</div>
      </div>
      <VRow>
        <VCol cols="12">
          <VSwitch v-model="draft.save_recent_covers" label="保存生成的封面" color="var(--mcg-switch, #5E6D55)" hide-details />
        </VCol>
        <VCol cols="6" sm="4">
          <VTextField v-model="draft.covers_history_limit_per_library" label="每个媒体库保留" hint="1 到 100 张，默认 10" persistent-hint type="number" min="1" max="100" density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="6" sm="4">
          <VTextField v-model="draft.covers_page_history_limit" label="详情页最多显示" hint="1 到 500 张，默认 50" persistent-hint type="number" min="1" max="500" density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="12" sm="4">
          <VTextField v-model="draft.max_cache_mb" label="磁盘缓存配额（MB）" hint="超出按 LRU 清理旧历史，0 为不限" persistent-hint type="number" min="0" max="4096" prepend-inner-icon="mdi-harddisk" density="comfortable" variant="outlined" :color="host.accentColor" />
        </VCol>
        <VCol cols="12">
          <div class="mcg-inline-field mcg-inline-field--single">
            <VTextField
              v-model="draft.covers_output"
              label="保存目录"
              hint="留空保存到插件数据目录；清理缓存时只删除插件生成的文件"
              persistent-hint
              prepend-inner-icon="mdi-folder-download"
              clearable
              density="comfortable"
              variant="outlined"
              :color="host.accentColor"
            />
            <button
              v-if="host.canBrowseServer.value"
              type="button"
              class="mcg-action-btn mcg-action-btn--line"
              @click="pickOutputDir"
            >
              <VIcon icon="mdi-folder-search-outline" size="16" aria-hidden="true" />
              <span>浏览目录</span>
            </button>
          </div>
        </VCol>
        <VCol cols="12">
          <VSwitch
            v-model="draft.zspace_scheduled_local"
            label="极空间暂停上传时，定时生成本地动图"
            hint="默认跳过这些库；开启后定时任务会把动图写入保存目录"
            persistent-hint
            color="var(--mcg-switch, #5E6D55)"
          />
        </VCol>
      </VRow>
    </div>
  </section>
</template>
