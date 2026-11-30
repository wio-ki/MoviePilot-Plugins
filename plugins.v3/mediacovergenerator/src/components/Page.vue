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
  show_switch: { type: Boolean, default: true },
})

defineEmits(['action', 'close', 'switch', 'layout', 'minimize'])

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
    :show-switch="show_switch"
    show-close
    @action="$emit('action', $event)"
    @close="$emit('close')"
    @switch="$emit('switch')"
    @layout="$emit('layout', $event)"
    @minimize="$emit('minimize', $event)"
  />
</template>
