from __future__ import annotations

import uuid
from typing import Any

from app.application.ports.protocols import (
    DocumentRepoPort,
    DocumentSourcePort,
    EmbeddingPort,
    LexicalIndexPort,
    VectorStorePort,
)
from app.application.services.chunking import chunk_raw_document
from app.domain.entities import DocumentChunk, IngestTask, now_iso


class IngestPipeline:
    """离线增量治理流水线：ingest → clean(0 Token) → chunk → hash diff → dual index(Qdrant + BM25)。"""

    def __init__(
        self,
        *,
        sources: dict[str, DocumentSourcePort],
        repo: DocumentRepoPort,
        embedding: EmbeddingPort,
        vector_store: VectorStorePort,
        lexical_index: LexicalIndexPort,
        retrieval_cfg: dict[str, Any],
    ) -> None:
        self.sources = sources
        self.repo = repo
        self.embedding = embedding
        self.vector_store = vector_store
        self.lexical_index = lexical_index
        self.chunking_cfg = retrieval_cfg.get("chunking", {})

    def run(
        self,
        source_names: list[str] | None = None,
        *,
        force_reindex: bool = False,
        batch_size: int = 32,
    ) -> IngestTask:
        targets = source_names or list(self.sources.keys())
        task = IngestTask(
            task_id=f"ing_{uuid.uuid4().hex[:12]}",
            source=",".join(targets),
            stage="starting",
            status="running",
            started_at=now_iso(),
        )
        self.repo.save_task(task)

        try:
            any_changed = force_reindex
            for name in targets:
                loader = self.sources.get(name)
                if loader is None:
                    task.errors.append(f"未知数据源: {name}")
                    continue

                task.stage = f"ingest:{name}"
                self.repo.save_task(task)
                raw_docs = loader.load()
                task.total_docs += len(raw_docs)

                all_chunks: list[DocumentChunk] = []
                for raw in raw_docs:
                    try:
                        produced = chunk_raw_document(raw, self.chunking_cfg)
                        all_chunks.extend(produced)
                    except Exception as exc:
                        task.errors.append(f"chunk_error[{raw.title[:24]}]: {exc}")

                # 统计被删除线隔离的过期片段
                task.deprecated_filtered += sum(1 for c in all_chunks if c.expiry_status == "deprecated")

                # 同一批内按 doc_id 去重（保留最新）
                deduped: dict[str, DocumentChunk] = {c.doc_id: c for c in all_chunks}
                active_chunks = list(deduped.values())
                existing_hashes = {} if force_reindex else self.repo.get_hashes_by_source(name)

                to_index: list[DocumentChunk] = []
                for ch in active_chunks:
                    if existing_hashes.get(ch.doc_id) == ch.content_hash:
                        task.skipped_unchanged += 1
                    else:
                        to_index.append(ch)
                        # 低置信度或存在明显冲突的条目写入 needs_review
                        if ch.confidence < 0.7:
                            ch.review_status = "needs_review"
                            task.needs_review += 1

                # 删除上游已移除的旧切片
                removed_ids = self.repo.delete_missing_for_source(name, set(deduped.keys()))
                if removed_ids:
                    self.vector_store.delete_by_ids(removed_ids)
                    if hasattr(self.lexical_index, "delete_by_ids"):
                        self.lexical_index.delete_by_ids(removed_ids)
                    any_changed = True

                if to_index:
                    any_changed = True
                    task.stage = f"index:{name}"
                    self.repo.save_task(task)
                    for start in range(0, len(to_index), batch_size):
                        batch = to_index[start : start + batch_size]
                        texts = [c.searchable_text() for c in batch]
                        vectors = self.embedding.embed_texts(texts)
                        self.vector_store.upsert(batch, vectors)
                        self.repo.upsert_chunks(batch)
                        if hasattr(self.lexical_index, "upsert"):
                            self.lexical_index.upsert(batch)
                        task.chunks_indexed += len(batch)
                    task.new_or_updated += len(to_index)

            if (any_changed and not hasattr(self.lexical_index, "upsert")) or force_reindex or self.lexical_index.count() == 0:
                task.stage = "bm25_rebuild"
                self.repo.save_task(task)
                self.lexical_index.rebuild(self.repo.list_active_chunks())

            task.stage = "done"
            task.status = "completed"
            task.finished_at = now_iso()
            self.repo.save_task(task)
            return task
        except Exception as exc:
            task.status = "failed"
            task.errors.append(str(exc))
            task.finished_at = now_iso()
            self.repo.save_task(task)
            raise
