<script setup>
defineProps({
  draft: { type: Object, required: true },
  host: { type: Object, required: true },
})

const ACCENT = 'var(--mcg-accent, #2A8F6B)'
const ANIM_FORMAT_ITEMS = [
  { title: 'GIF（默认 · 全部客户端最大兼容）', value: 'gif' },
  { title: 'Animated WebP（24 位真彩色 · 体积小 60%+）', value: 'webp' },
]
const ANIM_RES_ITEMS = [
  { title: '480×270（最清晰，部分客户端会变静态）', value: '480x270' },
  { title: '400×225（推荐）', value: '400x225' },
  { title: '320×180（体积最小，兼容最好）', value: '320x180' },
]
const ANIM_COLOR_ITEMS = [
  { title: '256 色（画质最好）', value: 'off' },
  { title: '192 色（推荐）', value: 'medium' },
  { title: '96 色（体积最小）', value: 'strong' },
]
</script>

<template>
  <section role="tabpanel">
    <div class="mcg-banner">
      <div class="mcg-banner-text">
        Hills、yamby、小幻影视都能播放动态封面。选择 Animated WebP 可获得真彩色与极小体积（需客户端支持动态 WebP）；若需兼容全部旧端，保持 GIF 即可。容器无 ffmpeg 时自动退回静态封面。
      </div>
    </div>
    <div class="mcg-section">
      <div class="mcg-section-head">
        <div class="mcg-section-title">动图编码参数</div>
        <div class="mcg-section-note">仅在使用动态封面时生效；WebP 走管道直出，无临时磁盘中转</div>
      </div>
      <VRow>
        <VCol cols="12" md="6">
          <VSelect v-model="draft.animation_format" label="动图格式" :items="ANIM_FORMAT_ITEMS" prepend-inner-icon="mdi-file-video-outline" density="comfortable" variant="outlined" :color="ACCENT" :menu-props="host.selectMenuProps.value" :list-props="host.selectListProps.value" />
        </VCol>
        <VCol cols="12" md="6">
          <VSelect v-model="draft.animation_resolution" label="尺寸" :items="ANIM_RES_ITEMS" prepend-inner-icon="mdi-aspect-ratio" density="comfortable" variant="outlined" :color="ACCENT" :menu-props="host.selectMenuProps.value" :list-props="host.selectListProps.value" />
        </VCol>
        <VCol v-if="draft.animation_format !== 'webp'" cols="12" md="4">
          <VSelect v-model="draft.animation_reduce_colors" label="GIF 颜色数量" :items="ANIM_COLOR_ITEMS" prepend-inner-icon="mdi-palette-outline" density="comfortable" variant="outlined" :color="ACCENT" :menu-props="host.selectMenuProps.value" :list-props="host.selectListProps.value" />
        </VCol>
        <VCol cols="12" :md="draft.animation_format === 'webp' ? 4 : 4">
          <VTextField v-model="draft.animation_image_count" label="轮播图片数量" hint="3 到 12 张，默认 6" persistent-hint type="number" min="3" max="12" prepend-inner-icon="mdi-image-multiple" density="comfortable" variant="outlined" :color="ACCENT" />
        </VCol>
        <VCol cols="6" :md="draft.animation_format === 'webp' ? 4 : 4">
          <VTextField v-model="draft.animation_duration" label="循环时长（秒）" hint="默认 12，范围 1–60" persistent-hint type="number" min="1" max="60" prepend-inner-icon="mdi-clock-outline" density="comfortable" variant="outlined" :color="ACCENT" />
        </VCol>
        <VCol cols="6" :md="draft.animation_format === 'webp' ? 4 : 12">
          <VTextField v-model="draft.animation_fps" label="帧率" hint="默认 15，范围 1–30" persistent-hint type="number" min="1" max="30" prepend-inner-icon="mdi-speedometer" density="comfortable" variant="outlined" :color="ACCENT" />
        </VCol>
      </VRow>
    </div>
  </section>
</template>
