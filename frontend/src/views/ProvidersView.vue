<script setup lang="ts">
import { ref, onMounted, computed } from 'vue'
import { Eye, EyeOff, Zap, CheckCircle2, XCircle, Cloud, Cpu } from 'lucide-vue-next'
import CustomSelect from '../components/CustomSelect.vue'
import type { ProviderInfo, SlotBinding } from '../types'

const providers = ref<ProviderInfo[]>([])
const slots = ref<Record<string, SlotBinding>>({})
const selectedId = ref('')
const draftBaseUrl = ref('')
const draftApiKey = ref('')
const draftModel = ref('')
const showKey = ref(false)
const testing = ref(false)
const testResult = ref<{ ok: boolean; latency_ms: number; error: string | null } | null>(null)
const saveNotice = ref('')

const selected = computed(() => providers.value.find((p) => p.id === selectedId.value) || null)

const modelOptions = computed(() => {
  return (selected.value?.models || []).map((m) => ({ value: m, label: m }))
})

const slotLabels: Record<string, string> = {
  chat: '主对话',
  fast_router: '意图 / 安全快筛',
  wash_enrich: '离线元数据增强',
  embedding: '向量模型',
  rerank: '重排器',
  vlm_ocr: '视觉 OCR',
}

async function load() {
  const res = await fetch('/api/providers')
  if (!res.ok) return
  const data = await res.json()
  providers.value = data.providers || []
  slots.value = data.slots || {}
  if (!selectedId.value && providers.value.length > 0) {
    pick(providers.value[0].id)
  }
}

function pick(id: string) {
  selectedId.value = id
  const p = providers.value.find((x) => x.id === id)
  if (!p) return
  draftBaseUrl.value = p.base_url
  draftApiKey.value = ''
  draftModel.value = p.models[0] || ''
  testResult.value = null
  saveNotice.value = ''
}

async function runProbe() {
  if (!draftBaseUrl.value || !draftModel.value) return
  testing.value = true
  testResult.value = null
  try {
    const res = await fetch('/api/providers/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base_url: draftBaseUrl.value,
        api_key: draftApiKey.value,
        model: draftModel.value,
        timeout_s: 15,
      }),
    })
    testResult.value = await res.json()
  } finally {
    testing.value = false
  }
}

async function bindSlot(slotName: string) {
  if (!selected.value || !draftModel.value) return
  saveNotice.value = ''
  const res = await fetch('/api/providers/slots', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      slot: slotName,
      provider: selected.value.id,
      model: draftModel.value,
    }),
  })
  if (res.ok) {
    const data = await res.json()
    slots.value = data.slots
    saveNotice.value = `已将「${slotLabels[slotName] || slotName}」切换为 ${selected.value.label} / ${draftModel.value}`
  }
}

onMounted(load)
</script>

<template>
  <div class="grid grid-cols-1 md:grid-cols-[260px_minmax(0,1fr)] gap-4 items-start">
    <!-- 左侧服务商列表 -->
    <aside class="card-surface p-2.5 space-y-1">
      <button
        v-for="p in providers"
        :key="p.id"
        type="button"
        class="w-full flex items-center justify-between gap-2 px-3 py-2.5 rounded-xl text-left cursor-pointer transition-colors"
        :style="p.id === selectedId ? { backgroundColor: 'var(--primary-soft)', color: 'var(--primary-text)' } : {}"
        @click="pick(p.id)"
      >
        <div class="flex items-center gap-2 min-w-0">
          <Cloud v-if="p.mode === 'cloud'" class="w-4 h-4 shrink-0 opacity-75" />
          <Cpu v-else class="w-4 h-4 shrink-0 opacity-75" />
          <span class="text-sm font-medium truncate">{{ p.label }}</span>
        </div>
        <span
          class="w-2 h-2 rounded-full shrink-0"
          :style="{ backgroundColor: p.has_key ? '#16a34a' : '#d1d5db' }"
        />
      </button>
    </aside>

    <!-- 右侧详情 -->
    <section v-if="selected" class="card-surface p-5 space-y-5">
      <div class="flex flex-wrap items-center justify-between gap-2 border-b divider-hairline pb-3.5">
        <div>
          <h2 class="text-base font-semibold">{{ selected.label }}</h2>
          <p v-if="selected.note" class="text-xs mt-0.5" style="color: var(--muted-text)">{{ selected.note }}</p>
        </div>
        <span class="text-xs px-2.5 py-1 rounded-full surface-subtle">
          {{ selected.mode === 'cloud' ? '联网 API' : '本地推理' }}
        </span>
      </div>

      <div class="space-y-4">
        <div>
          <label class="block text-xs font-medium mb-1.5" style="color: var(--muted-text)">接口地址</label>
          <input v-model="draftBaseUrl" type="text" class="input-field" />
        </div>

        <div v-if="selected.api_key_env">
          <label class="block text-xs font-medium mb-1.5" style="color: var(--muted-text)">
            临时 API Key（留空回落环境变量 {{ selected.api_key_env }}）
          </label>
          <div class="flex items-center gap-2">
            <input v-model="draftApiKey" :type="showKey ? 'text' : 'password'" class="input-field flex-1" placeholder="输入未保存的 Key 可直接测试连通性" />
            <button type="button" class="btn-ghost p-2 cursor-pointer" @click="showKey = !showKey">
              <EyeOff v-if="showKey" class="w-4 h-4" />
              <Eye v-else class="w-4 h-4" />
            </button>
          </div>
        </div>

        <div>
          <label class="block text-xs font-medium mb-1.5" style="color: var(--muted-text)">测试 / 绑定模型</label>
          <div class="grid grid-cols-1 sm:grid-cols-[minmax(0,1fr)_auto] gap-2">
            <CustomSelect v-model="draftModel" :options="modelOptions" placeholder="选择模型" />
            <button type="button" class="btn-primary inline-flex items-center justify-center gap-1.5 px-4 py-2 text-sm font-medium cursor-pointer" :disabled="testing" @click="runProbe">
              <Zap class="w-4 h-4" />
              {{ testing ? '测试中...' : '测试延迟' }}
            </button>
          </div>
        </div>

        <div
          v-if="testResult"
          class="p-3 rounded-xl text-xs flex items-start gap-2"
          :style="
            testResult.ok
              ? { backgroundColor: 'var(--ok-bg)', color: 'var(--ok-text)' }
              : { backgroundColor: 'var(--err-bg)', color: 'var(--err-text)' }
          "
        >
          <CheckCircle2 v-if="testResult.ok" class="w-4 h-4 shrink-0 mt-0.5" />
          <XCircle v-else class="w-4 h-4 shrink-0 mt-0.5" />
          <div class="min-w-0 break-all">
            <div class="font-medium">{{ testResult.ok ? `连通正常（${testResult.latency_ms} ms）` : `测试失败（${testResult.latency_ms} ms）` }}</div>
            <div v-if="testResult.error" class="mt-0.5 opacity-90">{{ testResult.error }}</div>
          </div>
        </div>
      </div>

      <div class="pt-4 border-t divider-hairline">
        <div class="text-xs font-medium mb-2.5" style="color: var(--muted-text)">当前任务槽位绑定</div>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <div v-for="(binding, sName) in slots" :key="sName" class="p-3 rounded-xl surface-subtle flex items-center justify-between gap-2">
            <div class="min-w-0">
              <div class="text-xs font-semibold">{{ slotLabels[sName] || sName }}</div>
              <div class="text-xs truncate mt-0.5" style="color: var(--muted-text)">{{ binding.provider }} · {{ binding.model }}</div>
            </div>
            <button
              v-if="sName === 'chat' || sName === 'fast_router' || sName === 'wash_enrich'"
              type="button"
              class="btn-ghost px-2.5 py-1 text-xs shrink-0 cursor-pointer"
              @click="bindSlot(String(sName))"
            >
              设为当前
            </button>
          </div>
        </div>
        <p v-if="saveNotice" class="text-xs mt-2.5" style="color: var(--primary-text)">{{ saveNotice }}</p>
      </div>
    </section>
  </div>
</template>
