<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  modelValue: { type: Array, default: () => [] },
  styles: { type: Array, default: () => [] },
  currentStyleIndex: { type: Number, default: 1 },
  host: { type: Object, required: true },
  title: { type: String, default: '轮换风格顺序' },
  emptyNote: { type: String, default: '未添加时默认按 01–16 依次循环；点「添加风格」按任意顺序自定义轮换链路' },
  compact: { type: Boolean, default: false },
})

const emit = defineEmits(['update:modelValue'])

const menuOpen = ref(false)

const catalog = computed(() => {
  if (Array.isArray(props.styles) && props.styles.length) {
    return props.styles.map(entry => {
      const idx = Number(entry?.index ?? entry?.value ?? 1)
      const rawName = String(entry?.name || entry?.title || `风格 ${idx}`).replace(/^\d{1,2}\s+/, '').trim()
      return {
        index: idx,
        name: rawName || `风格 ${idx}`,
      }
    })
  }
  return Array.from({ length: 16 }, (_, i) => ({ index: i + 1, name: `风格 ${i + 1}` }))
})

const catalogMap = computed(() => new Map(catalog.value.map(item => [item.index, item.name])))

const baseIndex = computed(() => {
  const num = Number(props.currentStyleIndex)
  return Number.isInteger(num) && num >= 1 && num <= catalog.value.length ? num : 1
})

const list = computed(() => {
  if (!Array.isArray(props.modelValue)) return []
  const seen = new Set()
  const out = []
  for (const raw of props.modelValue) {
    const num = Number(raw)
    if (!Number.isInteger(num) || num < 1 || num > catalog.value.length || seen.has(num)) continue
    seen.add(num)
    out.push(num)
  }
  return out
})

function formatStyle(idx) {
  const num = Number(idx)
  const name = catalogMap.value.get(num) || `风格 ${num}`
  return `${String(num).padStart(2, '0')} ${name}`
}

function stepPosition(idx) {
  const pos = list.value.indexOf(Number(idx))
  return pos >= 0 ? pos + 1 : 0
}

function toggleStyle(idx) {
  const target = Number(idx)
  const cur = [...list.value]
  const existingPos = cur.indexOf(target)
  if (existingPos >= 0) {
    cur.splice(existingPos, 1)
  } else if (cur.length === 0 && baseIndex.value !== target) {
    // 首次从空列表添加风格时，自动以当前基准风格为起点，形成「原有风格 → 新添加风格 → 原有风格」闭环
    cur.push(baseIndex.value, target)
  } else {
    cur.push(target)
  }
  emit('update:modelValue', cur)
  props.host?.haptic?.('light')
}

function moveStep(pos, delta) {
  const nextPos = pos + delta
  const cur = [...list.value]
  if (pos < 0 || pos >= cur.length || nextPos < 0 || nextPos >= cur.length) return
  const [picked] = cur.splice(pos, 1)
  cur.splice(nextPos, 0, picked)
  emit('update:modelValue', cur)
  props.host?.haptic?.('light')
}

function removeStep(idx) {
  emit('update:modelValue', list.value.filter(n => n !== Number(idx)))
  props.host?.haptic?.('light')
}

function clearAll() {
  emit('update:modelValue', [])
  props.host?.haptic?.('light')
}

const statusNote = computed(() => {
  if (!list.value.length) return props.emptyNote
  if (list.value.length === 1) return '当前仅 1 款风格，再点「添加风格」追加下一款即可循环轮换'
  return '按以下顺序定时循环轮换，可点左右箭头调整先后顺序'
})
</script>

<template>
  <div class="mcg-rot-box" :class="{ 'mcg-rot-box--compact': compact }">
    <div class="mcg-rot-head">
      <div class="mcg-rot-head-info">
        <div class="mcg-rot-title-row">
          <span class="mcg-rot-title">{{ title }}</span>
          <span v-if="list.length" class="mcg-rot-count">已排 {{ list.length }} 款</span>
        </div>
        <div class="mcg-rot-note">{{ statusNote }}</div>
      </div>

      <div class="mcg-rot-head-actions">
        <VMenu
          v-model="menuOpen"
          :close-on-content-click="false"
          :content-class="host.selectMenuProps.value.contentClass"
          location="bottom end"
          offset="6"
        >
          <template #activator="{ props: menuProps }">
            <button
              type="button"
              class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
              v-bind="menuProps"
            >
              <VIcon icon="mdi-plus" size="15" aria-hidden="true" />
              <span>添加风格</span>
            </button>
          </template>

          <div class="mcg-rot-menu">
            <div class="mcg-rot-menu-head">
              <span>按点击顺序添加（支持任意顺序）</span>
              <button type="button" class="mcg-rot-menu-done" @click="menuOpen = false">完成</button>
            </div>
            <div class="mcg-rot-menu-list" role="listbox" aria-label="选择轮换风格">
              <button
                v-for="entry in catalog"
                :key="entry.index"
                type="button"
                role="option"
                class="mcg-rot-menu-item"
                :class="{ 'mcg-rot-menu-item--on': stepPosition(entry.index) > 0 }"
                :aria-selected="stepPosition(entry.index) > 0"
                @click="toggleStyle(entry.index)"
              >
                <span class="mcg-rot-badge" :class="{ 'mcg-rot-badge--on': stepPosition(entry.index) > 0 }">
                  {{ stepPosition(entry.index) > 0 ? stepPosition(entry.index) : '+' }}
                </span>
                <span class="mcg-rot-menu-label">{{ formatStyle(entry.index) }}</span>
                <span v-if="stepPosition(entry.index) > 0" class="mcg-rot-menu-tag">第 {{ stepPosition(entry.index) }} 步</span>
                <span v-else-if="entry.index === baseIndex && !list.length" class="mcg-rot-menu-tag">当前</span>
              </button>
            </div>
          </div>
        </VMenu>

        <button
          v-if="list.length"
          type="button"
          class="mcg-action-btn mcg-action-btn--line mcg-action-btn--sm"
          @click="clearAll"
        >
          清空
        </button>
      </div>
    </div>

    <div v-if="list.length" class="mcg-rot-chain" role="list" :aria-label="`${title}轮换顺序`">
      <template v-for="(styleIdx, pos) in list" :key="styleIdx">
        <div class="mcg-rot-step" role="listitem">
          <span class="mcg-rot-pos">{{ pos + 1 }}</span>
          <span class="mcg-rot-name">{{ formatStyle(styleIdx) }}</span>
          <span class="mcg-rot-ctrls">
            <button
              v-if="pos > 0"
              type="button"
              class="mcg-rot-ctrl"
              aria-label="前移一位"
              title="前移一位"
              @click="moveStep(pos, -1)"
            >
              <VIcon icon="mdi-chevron-left" size="14" aria-hidden="true" />
            </button>
            <button
              v-if="pos < list.length - 1"
              type="button"
              class="mcg-rot-ctrl"
              aria-label="后移一位"
              title="后移一位"
              @click="moveStep(pos, 1)"
            >
              <VIcon icon="mdi-chevron-right" size="14" aria-hidden="true" />
            </button>
            <button
              type="button"
              class="mcg-rot-ctrl mcg-rot-ctrl--del"
              aria-label="移出轮换"
              title="移出轮换"
              @click="removeStep(styleIdx)"
            >
              <VIcon icon="mdi-close" size="13" aria-hidden="true" />
            </button>
          </span>
        </div>
        <span v-if="pos < list.length - 1" class="mcg-rot-arrow" aria-hidden="true">→</span>
      </template>

      <span v-if="list.length >= 2" class="mcg-rot-loop" :title="`循环回到 ${formatStyle(list[0])}`">
        <VIcon icon="mdi-autorenew" size="13" aria-hidden="true" />
        <span>{{ formatStyle(list[0]) }}</span>
      </span>
    </div>
  </div>
</template>
