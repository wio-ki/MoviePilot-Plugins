<script setup>
import { ref } from 'vue'
import '../styles/workshop.css'
import WorkshopConfig from './WorkshopConfig.vue'

defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: null },
  hostSdk: { type: Object, default: null },
  nativeHost: { type: Object, default: null },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})

defineEmits(['save', 'close', 'switch', 'layout'])

const innerRef = ref(null)

defineExpose({
  onBack: () => innerRef.value?.onBack?.() ?? false,
})
</script>

<template>
  <WorkshopConfig
    ref="innerRef"
    :initial-config="initialConfig"
    :api="api"
    :host-sdk="hostSdk"
    :native-host="nativeHost"
    :plugin-id="pluginId"
    :source-plugin-id="sourcePluginId"
    @save="$emit('save', $event)"
    @close="$emit('close')"
    @switch="$emit('switch')"
    @layout="$emit('layout', $event)"
  />
</template>
