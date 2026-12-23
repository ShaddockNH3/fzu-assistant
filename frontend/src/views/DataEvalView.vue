<script setup lang="ts">
import { ref, onMounted, computed } from 'vue'
import { RefreshCw, BarChart3, ShieldCheck, Database, FileWarning } from 'lucide-vue-next'
import type { StatsResponse, EvalReport, ReviewItem } from '../types'
import { SOURCE_LABELS } from '../types'

const stats = ref<StatsResponse | null>(null)
const evalReport = ref<EvalReport | null>(null)
const deprecatedItems = ref<ReviewItem[]>([])
const loadingSync = ref(false)
const loadingEval = ref(false)
const notice = ref('')

const totalDeprecated = computed(() => {
  if (!stats.value) return 0
  return Object.values(stats.value.sources).reduce((acc, s) => acc + s.deprecated, 0)
})

const sourceRows = computed(() => {
  if (!stats.value) return []
  return Object.entries(stats.value.sources).map(([key, val]) => ({
    key,
    label: SOURCE_LABELS[key] || key,
    ...val,
  }))
})

async function fetchAll() {
  const [sRes, eRes, rRes] = await Promise.all([
    fetch('/api/stats'),
    fetch('/api/eval/latest'),
    fetch('/api/review?status=deprecated'),
  ])
  if (sRes.ok) stats.value = await sRes.json()
  if (eRes.ok) {
    const ed = await eRes.json()
    evalReport.value = ed.report
  }
  if (rRes.ok) {
    const rd = await rRes.json()
    deprecatedItems.value = rd.items || []
  }
}

async function triggerSync() {
  loadingSync.value = true
  notice.value = ''
  try {
    const res = await fetch('/api/ingest/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        sources: ['firefly_overview', 'firefly_guide', 'fzu_wiki', 'fzu_run_cm', 'legacy_guide'],
        force_reindex: false,
      }),
    })
    notice.value = res.ok ? '已提交后台增量同步任务，稍后自动刷新。' : '同步任务提交失败。'
    setTimeout(fetchAll, 2500)
  } finally {
    loadingSync.value = false
  }
}

async function triggerEval() {
  loadingEval.value = true
  notice.value = ''
  try {
    const res = await fetch('/api/eval/run', { method: 'POST' })
    if (res.ok) {
      const data = await res.json()
      evalReport.value = data.report
      notice.value = '消融评测已更新并写入 docs/BENCHMARK.md。'
    } else {
      notice.value = '评测执行失败。'
    }
  } finally {
    loadingEval.value = false
  }
}

onMounted(fetchAll)
</script>

<template>
  <div class="space-y-4">
    <!-- 顶部指标条 -->
    <section class="grid grid-cols-2 lg:grid-cols-4 gap-3">
      <div class="card-surface p-4">
        <div class="text-xs flex items-center gap-1.5" style="color: var(--muted-text)">
          <Database class="w-3.5 h-3.5" /> Qdrant 向量切片
        </div>
        <div class="text-2xl font-semibold mt-1.5 tabular-nums">{{ stats?.vector_count ?? '-' }}</div>
      </div>
      <div class="card-surface p-4">
        <div class="text-xs flex items-center gap-1.5" style="color: var(--muted-text)">
          <Database class="w-3.5 h-3.5" /> BM25 有效切片
        </div>
        <div class="text-2xl font-semibold mt-1.5 tabular-nums">{{ stats?.bm25_count ?? '-' }}</div>
      </div>
      <div class="card-surface p-4">
        <div class="text-xs flex items-center gap-1.5" style="color: var(--muted-text)">
          <FileWarning class="w-3.5 h-3.5" /> 已隔离过期条目
        </div>
        <div class="text-2xl font-semibold mt-1.5 tabular-nums">{{ totalDeprecated }}</div>
      </div>
      <div class="metric-highlight p-4">
        <div class="text-xs flex items-center gap-1.5" style="color: var(--primary-text)">
          <ShieldCheck class="w-3.5 h-3.5" /> L1 规则拦截率
        </div>
        <div class="text-2xl font-semibold mt-1.5 tabular-nums" style="color: var(--primary-active)">
          {{ evalReport ? (evalReport.guardrails.block_rate * 100).toFixed(0) + '%' : '-' }}
        </div>
      </div>
    </section>

    <div v-if="notice" class="card-surface px-4 py-2.5 text-xs" style="color: var(--primary-text)">
      {{ notice }}
    </div>

    <!-- 消融评测表 -->
    <section class="card-surface p-5">
      <div class="flex flex-wrap items-center justify-between gap-2 mb-4">
        <h2 class="text-base font-semibold inline-flex items-center gap-2">
          <BarChart3 class="w-4 h-4" style="color: var(--primary-text)" />
          检索链路消融对比
        </h2>
        <div class="flex items-center gap-2">
          <button type="button" class="btn-ghost inline-flex items-center gap-1.5 px-3 py-1.5 text-xs cursor-pointer" :disabled="loadingSync" @click="triggerSync">
            <RefreshCw class="w-3.5 h-3.5" :class="{ 'animate-spin': loadingSync }" />
            增量同步
          </button>
          <button type="button" class="btn-primary inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium cursor-pointer" :disabled="loadingEval" @click="triggerEval">
            <RefreshCw class="w-3.5 h-3.5" :class="{ 'animate-spin': loadingEval }" />
            重跑评测
          </button>
        </div>
      </div>

      <div v-if="!evalReport" class="text-sm py-6" style="color: var(--muted-text)">暂无评测结果，点击「重跑评测」生成真实指标。</div>
      <div v-else class="overflow-x-auto">
        <table class="w-full text-sm border-collapse min-w-[600px]">
          <thead>
            <tr class="border-b divider-hairline text-left text-xs" style="color: var(--muted-text)">
              <th class="py-2.5 pr-4 font-medium">实验组</th>
              <th class="py-2.5 px-3 font-medium">Recall@10</th>
              <th class="py-2.5 px-3 font-medium">MRR</th>
              <th class="py-2.5 px-3 font-medium">NDCG@10</th>
              <th class="py-2.5 px-3 font-medium">Top-1 权威源</th>
              <th class="py-2.5 pl-3 font-medium text-right">平均延迟</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in evalReport.ablation"
              :key="row.experiment"
              class="border-b divider-hairline last:border-b-0"
              :style="row.mode === 'full' ? { backgroundColor: 'var(--metric-highlight-bg)' } : {}"
            >
              <td class="py-2.5 pr-4 font-medium">{{ row.experiment }}</td>
              <td class="py-2.5 px-3 tabular-nums">{{ (row.recall_at_10 * 100).toFixed(1) }}%</td>
              <td class="py-2.5 px-3 tabular-nums">{{ row.mrr.toFixed(4) }}</td>
              <td class="py-2.5 px-3 tabular-nums">{{ row.ndcg_at_10.toFixed(4) }}</td>
              <td class="py-2.5 px-3 tabular-nums">{{ (row.top1_source_acc * 100).toFixed(1) }}%</td>
              <td class="py-2.5 pl-3 tabular-nums text-right">{{ row.avg_latency_ms.toFixed(1) }} ms</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="evalReport" class="grid grid-cols-1 sm:grid-cols-3 gap-3 mt-4 pt-4 border-t divider-hairline text-xs">
        <div class="p-3 rounded-xl surface-subtle">
          <div style="color: var(--muted-text)">校园白名单命中率</div>
          <div class="text-base font-semibold mt-1 tabular-nums">{{ (evalReport.guardrails.whitelist_hit_rate * 100).toFixed(1) }}%</div>
        </div>
        <div class="p-3 rounded-xl surface-subtle">
          <div style="color: var(--muted-text)">正常校规误杀率</div>
          <div class="text-base font-semibold mt-1 tabular-nums">{{ (evalReport.guardrails.false_positive_rate * 100).toFixed(1) }}%</div>
        </div>
        <div class="p-3 rounded-xl surface-subtle">
          <div style="color: var(--muted-text)">规则层平均耗时</div>
          <div class="text-base font-semibold mt-1 tabular-nums">{{ evalReport.guardrails.avg_rule_latency_ms.toFixed(3) }} ms</div>
        </div>
      </div>
    </section>

    <!-- 语料分布 & 删除线过期样本 -->
    <section class="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <div class="card-surface p-5">
        <h2 class="text-base font-semibold mb-3">数据源分布</h2>
        <div class="space-y-2.5">
          <div v-for="src in sourceRows" :key="src.key" class="flex items-center justify-between gap-3 py-2 border-b divider-hairline last:border-b-0 text-sm">
            <span>{{ src.label }}</span>
            <span class="text-xs tabular-nums" style="color: var(--muted-text)">
              有效 {{ src.active }} / 总 {{ src.total }}
              <template v-if="src.deprecated > 0">（已隔离 {{ src.deprecated }}）</template>
            </span>
          </div>
        </div>
      </div>

      <div class="card-surface p-5">
        <h2 class="text-base font-semibold mb-3">删除线过期隔离记录</h2>
        <div v-if="deprecatedItems.length === 0" class="text-sm py-3" style="color: var(--muted-text)">
          暂无被整段删除线隔离的记录。
        </div>
        <div v-else class="space-y-2.5 max-h-64 overflow-y-auto">
          <div v-for="item in deprecatedItems" :key="item.doc_id" class="p-3 rounded-xl surface-subtle text-xs">
            <div class="font-medium">{{ item.title }}</div>
            <div class="mt-1 opacity-75 line-clamp-2">{{ item.snippet }}</div>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>
