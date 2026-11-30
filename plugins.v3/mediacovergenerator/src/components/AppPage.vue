<script setup>
import { ref } from 'vue'
import '../styles/workshop.css'
import WorkshopPage from './WorkshopPage.vue'

defineProps({
  api: { type: Object, default: null },
  hostSdk: { type: Object, default: null },
  nativeHost: { type: Object, default: null },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
  navKey: { type: String, default: 'main' },
})

defineEmits(['action', 'close', 'switch', 'minimize'])

const innerRef = ref(null)

defineExpose({
  onBack: () => innerRef.value?.onBack?.() ?? false,
})
</script>

<template>
  <WorkshopPage
    ref="innerRef"
    :api="api"
    :host-sdk="hostSdk"
    :native-host="nativeHost"
    :plugin-id="pluginId"
    :source-plugin-id="sourcePluginId"
    :show-switch="true"
    :show-close="false"
    app-fullscreen
    @action="$emit('action', $event)"
    @close="$emit('close')"
    @switch="$emit('switch')"
    @minimize="$emit('minimize', $event)"
  />
</template>
