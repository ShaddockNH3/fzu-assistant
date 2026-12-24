from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

ExpiryStatus = Literal["active", "deprecated", "likely_expired", "superseded"]
ReviewStatus = Literal["auto_approved", "needs_review", "approved", "rejected"]
Channel = Literal["web", "qqbot", "api"]
Intent = Literal[
    "chitchat",
    "transfer_policy",
    "notice",
    "guide",
    "wiki",
    "experience",
    "out_of_scope",
]


@dataclass(slots=True)
class DocumentChunk:
    """统一知识库切片实体（纯领域模型，不依赖任何框架或 ORM）。"""

    doc_id: str
    source: str
    authority_level: float
    title: str
    section_path: str
    url: str
    content_md: str
    content_hash: str
    publish_date: str | None = None
    department: str | None = None
    category: str = "general"
    campus: list[str] = field(default_factory=list)
    audience: list[str] = field(default_factory=list)
    deprecated_notes: list[str] = field(default_factory=list)
    cross_refs: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    expiry_status: ExpiryStatus = "active"
    review_status: ReviewStatus = "auto_approved"
    content_type: str = "markdown"
    confidence: float = 1.0
    extra: dict[str, object] = field(default_factory=dict)

    def searchable_text(self) -> str:
        """拼接标题、路径、别名与正文，提升向量与 BM25 召回率。"""
        parts = [self.title]
        if self.section_path and self.section_path not in self.title:
            parts.append(self.section_path)
        if self.aliases:
            parts.append("别名: " + " ".join(self.aliases))
        parts.append(self.content_md)
        return "\n".join(p for p in parts if p)


@dataclass(slots=True)
class RawDocument:
    """上游数据源产出的原始文档。"""

    source: str
    title: str
    url: str
    content: str
    authority_level: float
    content_type: str = "markdown"
    publish_date: str | None = None
    department: str | None = None
    category: str = "general"
    section_prefix: str = ""
    attachments: list[dict[str, str]] = field(default_factory=list)
    extra: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class RetrievalHit:
    """单次检索与重排后的命中记录。"""

    chunk: DocumentChunk
    dense_score: float = 0.0
    bm25_score: float = 0.0
    rrf_score: float = 0.0
    authority_bonus: float = 0.0
    recency_bonus: float = 0.0
    rerank_score: float = 0.0
    final_score: float = 0.0


@dataclass(slots=True)
class Citation:
    """面向前端与 QQBot 的结构化引用卡片。"""

    id: int
    doc_id: str
    title: str
    section_path: str
    url: str
    source: str
    publish_date: str | None
    authority_level: float
    score: float
    snippet: str
    attachments: list[dict[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class GuardrailOutcome:
    """输入/输出护栏判定结果。"""

    action: Literal["allow", "block", "warn", "refuse"]
    layer: Literal["rule", "whitelist", "llm", "citation", "output_leak"]
    reason: str
    whitelist_hit: bool = False
    unsupported_claims: list[str] = field(default_factory=list)
    latency_ms: float = 0.0


@dataclass(slots=True)
class TraceStep:
    """单节点执行轨迹，供 SSE 实时推送与可观测日志记录。"""

    node: str
    status: Literal["done", "skipped", "error", "fallback"]
    elapsed_ms: float
    detail: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class IngestTask:
    """离线数据治理任务状态。"""

    task_id: str
    source: str
    stage: str
    status: Literal["pending", "running", "completed", "failed"]
    started_at: str
    finished_at: str | None = None
    total_docs: int = 0
    new_or_updated: int = 0
    skipped_unchanged: int = 0
    deprecated_filtered: int = 0
    chunks_indexed: int = 0
    needs_review: int = 0
    errors: list[str] = field(default_factory=list)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
