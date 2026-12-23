<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, computed } from 'vue'
import { ChevronDown, Check } from 'lucide-vue-next'

const props = defineProps<{
  modelValue: string
  options: Array<{ value: string; label: string; meta?: string }>
  placeholder?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: string): void
}>()

const open = ref(false)
const triggerRef = ref<HTMLElement | null>(null)
const menuRef = ref<HTMLElement | null>(null)
const pos = ref({ top: 0, left: 0, width: 180 })

const selectedLabel = computed(() => {
  return props.options.find((o) => o.value === props.modelValue)?.label || props.placeholder || '请选择'
})

function toggle() {
  if (!open.value && triggerRef.value) {
    const r = triggerRef.value.getBoundingClientRect()
    const menuW = Math.max(r.width, 180)
    const left = Math.min(r.left, window.innerWidth - menuW - 12)
    pos.value = { top: r.bottom + 6, left: Math.max(12, left), width: menuW }
  }
  open.value = !open.value
}

function select(val: string) {
  emit('update:modelValue', val)
  open.value = false
}

function onClickOutside(ev: MouseEvent) {
  const t = ev.target as Node
  if (open.value && !triggerRef.value?.contains(t) && !menuRef.value?.contains(t)) {
    open.value = false
  }
}

function onKey(ev: KeyboardEvent) {
  if (ev.key === 'Escape' && open.value) open.value = false
}

onMounted(() => {
  window.addEventListener('mousedown', onClickOutside)
  window.addEventListener('keydown', onKey)
})
onBeforeUnmount(() => {
  window.removeEventListener('mousedown', onClickOutside)
  window.removeEventListener('keydown', onKey)
})
</script>

<template>
  <button
    ref="triggerRef"
    type="button"
    class="input-field flex items-center justify-between gap-2 text-left cursor-pointer"
    @click="toggle"
  >
    <span class="truncate">{{ selectedLabel }}</span>
    <ChevronDown class="w-4 h-4 shrink-0 opacity-60 transition-transform" :class="{ 'rotate-180': open }" />
  </button>

  <Teleport to="body">
    <div
      v-if="open"
      ref="menuRef"
      class="fixed z-50 popover-surface rounded-xl p-1.5 max-h-64 overflow-y-auto"
      :style="{ top: pos.top + 'px', left: pos.left + 'px', width: pos.width + 'px' }"
    >
      <button
        v-for="opt in options"
        :key="opt.value"
        type="button"
        class="w-full flex items-center justify-between gap-2 px-3 py-2 rounded-lg text-sm text-left cursor-pointer transition-colors"
        :style="
          opt.value === modelValue
            ? { backgroundColor: 'var(--primary-soft)', color: 'var(--primary-text)' }
            : {}
        "
        @click="select(opt.value)"
      >
        <div class="min-w-0">
          <div class="truncate font-medium">{{ opt.label }}</div>
          <div v-if="opt.meta" class="text-xs opacity-65 truncate">{{ opt.meta }}</div>
        </div>
        <Check v-if="opt.value === modelValue" class="w-4 h-4 shrink-0" />
      </button>
    </div>
  </Teleport>
</template>
