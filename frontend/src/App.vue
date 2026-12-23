<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { Compass, MessageSquareText, BarChart2, SlidersHorizontal, Sun, Moon } from 'lucide-vue-next'
import ChatView from './views/ChatView.vue'
import DataEvalView from './views/DataEvalView.vue'
import ProvidersView from './views/ProvidersView.vue'

type TabKey = 'chat' | 'eval' | 'providers'
type ThemeMode = 'light' | 'dark'

const activeTab = ref<TabKey>('chat')
const theme = ref<ThemeMode>('light')

const tabs: Array<{ key: TabKey; label: string; shortLabel: string }> = [
  { key: 'chat', label: '对话工作台', shortLabel: '对话' },
  { key: 'eval', label: '数据与评测', shortLabel: '评测' },
  { key: 'providers', label: '模型服务商', shortLabel: '模型' },
]

function applyTheme(mode: ThemeMode) {
  theme.value = mode
  if (mode === 'dark') {
    document.documentElement.dataset.theme = 'dark'
  } else {
    delete document.documentElement.dataset.theme
  }
  try {
    localStorage.setItem('fzu_theme', mode)
  } catch {
    // 忽略隐私模式下 localStorage 不可用
  }
}

function toggleTheme() {
  applyTheme(theme.value === 'dark' ? 'light' : 'dark')
}

onMounted(() => {
  try {
    const saved = localStorage.getItem('fzu_theme')
    if (saved === 'dark') applyTheme('dark')
  } catch {
    // ignore
  }
})
</script>

<template>
  <div class="min-h-screen flex flex-col">
    <header
      class="sticky top-0 z-30 border-b divider-hairline"
      style="background-color: var(--header-bg); backdrop-filter: blur(12px)"
    >
      <div class="max-w-7xl mx-auto px-3 sm:px-4 h-14 flex items-center justify-between gap-2">
        <div class="flex items-center gap-2 shrink-0">
          <Compass class="w-5 h-5" style="color: var(--primary-active)" />
          <span class="font-semibold text-base tracking-tight">福大助手</span>
        </div>

        <div class="flex items-center gap-1.5 sm:gap-2 shrink-0">
          <nav class="flex items-center gap-1 shrink-0">
            <button
              v-for="tab in tabs"
              :key="tab.key"
              type="button"
              class="inline-flex items-center gap-1.5 px-2.5 sm:px-3 py-1.5 rounded-lg text-xs sm:text-sm font-medium whitespace-nowrap cursor-pointer transition-colors"
              :style="
                activeTab === tab.key
                  ? { backgroundColor: 'var(--primary-soft)', color: 'var(--primary-text)' }
                  : { color: 'var(--muted-text)' }
              "
              @click="activeTab = tab.key"
            >
              <MessageSquareText v-if="tab.key === 'chat'" class="w-4 h-4" />
              <BarChart2 v-else-if="tab.key === 'eval'" class="w-4 h-4" />
              <SlidersHorizontal v-else class="w-4 h-4" />
              <span class="sm:hidden">{{ tab.shortLabel }}</span>
              <span class="hidden sm:inline">{{ tab.label }}</span>
            </button>
          </nav>

          <button
            type="button"
            class="btn-icon-toggle !w-8 !h-8"
            :aria-label="theme === 'dark' ? '切换为浅色模式' : '切换为深色模式'"
            :title="theme === 'dark' ? '切换为浅色模式' : '切换为深色模式'"
            @click="toggleTheme"
          >
            <Sun v-if="theme === 'dark'" class="w-4 h-4" />
            <Moon v-else class="w-4 h-4" />
          </button>
        </div>
      </div>
    </header>

    <main class="flex-1 max-w-7xl w-full mx-auto px-4 py-4">
      <ChatView v-show="activeTab === 'chat'" />
      <DataEvalView v-if="activeTab === 'eval'" />
      <ProvidersView v-if="activeTab === 'providers'" />
    </main>
  </div>
</template>
