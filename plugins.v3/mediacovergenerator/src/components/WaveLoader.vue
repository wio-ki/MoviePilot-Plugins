<script setup>
defineProps({
  label: { type: String, default: '正在加载…' },
})
</script>

<template>
  <div class="mcg-switch-stage" role="status" :aria-label="label">
    <div class="mcg-wave-loader" aria-hidden="true">
      <span class="mcg-wave-dot" />
      <span class="mcg-wave-dot" />
      <span class="mcg-wave-dot" />
      <span class="mcg-wave-dot" />
    </div>
  </div>
</template>
