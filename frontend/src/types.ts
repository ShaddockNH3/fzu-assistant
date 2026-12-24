export interface AttachmentItem {
  name: string
  url: string
  ext?: string
}

export interface Citation {
  id: number
  doc_id: string
  title: string
  section_path: string
  url: string
  source: string
  publish_date: string | null
  authority_level: number
  score: number
  snippet: string
  attachments?: AttachmentItem[]
}

export interface TraceStep {
  node: string
  status: string
  elapsed_ms: number
  detail: Record<string, unknown>
}

export interface GuardrailInfo {
  blocked: boolean
  whitelist_hit: boolean
  reason?: string
  unsupported_claims: string[]
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  channel: 'web' | 'qqbot'
  citations?: Citation[]
  steps?: TraceStep[]
  guardrail?: GuardrailInfo
  latency_ms?: number
  intent?: string
}

export interface SourceStat {
  total: number
  active: number
  deprecated: number
  needs_review: number
}

export interface IngestTask {
  task_id: string
  source: string
  stage: string
  status: string
  started_at: string
  finished_at: string | null
  total_docs: number
  new_or_updated: number
  skipped_unchanged: number
  deprecated_filtered: number
  chunks_indexed: number
  needs_review: number
  errors: string[]
}

export interface StatsResponse {
  vector_count: number
  bm25_count: number
  sources: Record<string, SourceStat>
  recent_tasks: IngestTask[]
  recent_traces: Array<Record<string, unknown>>
}

export interface ReviewItem {
  doc_id: string
  source: string
  title: string
  section_path: string
  url: string
  expiry_status: string
  review_status: string
  confidence: number
  snippet: string
  deprecated_notes: string[]
}

export interface ProviderInfo {
  id: string
  label: string
  mode: 'cloud' | 'local'
  base_url: string
  api_key_env: string
  has_key: boolean
  models: string[]
  note: string
}

export interface SlotBinding {
  provider: string
  model: string
  timeout_s?: number
  dim?: number
  top_n?: number
}

export interface EvalReport {
  generated_at: string
  eval_size: number
  ablation: Array<{
    experiment: string
    mode: string
    recall_at_10: number
    mrr: number
    ndcg_at_10: number
    top1_source_acc: number
    avg_latency_ms: number
  }>
  guardrails: {
    attack_samples: number
    block_rate: number
    whitelist_samples: number
    whitelist_hit_rate: number
    false_positive_rate: number
    avg_rule_latency_ms: number
  }
}

export const SOURCE_LABELS: Record<string, string> = {
  firefly_overview: '转专业总介绍（权威）',
  fzu_notify: '教务/学院通知',
  fzu_notify_attach: '通知附件正文',
  fzu_wiki: 'FZU Wiki 百科',
  legacy_guide: '办事指南',
  legacy_archive: '历史通知归档（2002-2025）',
  firefly_guide: '转专业专题指南',
  fzu_run_cm: '飞跃手册经验贴',
}

export const NODE_LABELS: Record<string, string> = {
  input_guard: '输入护栏',
  load_memory: '加载记忆',
  intent_router: '意图路由',
  direct_reply: '直接回复',
  hybrid_retrieve: '混合检索',
  rewrite_query: '查询改写',
  refuse: '边界拒答',
  generate: '回答生成',
  output_guard: '引用核查',
}
