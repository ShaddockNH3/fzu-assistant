from __future__ import annotations

import math
from datetime import date
from typing import Any

from app.application.ports.protocols import (
    EmbeddingPort,
    LexicalIndexPort,
    RerankerPort,
    VectorStorePort,
)
from app.application.services.chunking import normalize_url
from app.domain.entities import Citation, DocumentChunk, RetrievalHit


def _parse_date(val: str | None) -> date | None:
    if not val or len(val) < 10:
        return None
    try:
        return date.fromisoformat(val[:10])
    except ValueError:
        return None


def compute_recency_factor(
    publish_date: str | None,
    source: str,
    half_life_map: dict[str, int],
    *,
    today: date | None = None,
) -> float:
    """时间衰减因子：动态通知强衰减，权威总介绍与 Wiki 百科极弱衰减。"""
    d = _parse_date(publish_date)
    if d is None:
        return 0.6
    ref = today or date.today()
    age_days = max(0, (ref - d).days)
    half_life = max(30, int(half_life_map.get(source, 730)))
    return math.exp(-math.log(2) * age_days / half_life)


def reciprocal_rank_fusion(
    dense_results: list[tuple[DocumentChunk, float]],
    bm25_results: list[tuple[DocumentChunk, float]],
    *,
    rrf_k: int = 60,
) -> list[RetrievalHit]:
    """按 doc_id / 规范化 URL+正文前缀 去重执行 RRF 融合（修复旧版全量序列化去重 Bug）。"""
    merged: dict[str, RetrievalHit] = {}

    def _dedup_key(chunk: DocumentChunk) -> str:
        return chunk.doc_id or f"{normalize_url(chunk.url)}|{chunk.content_md[:80]}"

    for rank, (chunk, score) in enumerate(dense_results, start=1):
        key = _dedup_key(chunk)
        hit = merged.get(key)
        if hit is None:
            hit = RetrievalHit(chunk=chunk)
            merged[key] = hit
        hit.dense_score = max(hit.dense_score, float(score))
        hit.rrf_score += 1.0 / (rrf_k + rank)

    for rank, (chunk, score) in enumerate(bm25_results, start=1):
        key = _dedup_key(chunk)
        hit = merged.get(key)
        if hit is None:
            hit = RetrievalHit(chunk=chunk)
            merged[key] = hit
        hit.bm25_score = max(hit.bm25_score, float(score))
        hit.rrf_score += 1.0 / (rrf_k + rank)

    return sorted(merged.values(), key=lambda h: h.rrf_score, reverse=True)


def apply_authority_and_recency(
    hits: list[RetrievalHit],
    cfg: dict[str, Any],
    *,
    today: date | None = None,
) -> list[RetrievalHit]:
    if not hits:
        return []
    auth_map: dict[str, float] = cfg.get("authority_weights", {})
    half_life_map: dict[str, int] = cfg.get("half_life_days", {})
    w_rrf = float(cfg.get("rrf_weight", 0.68))
    w_auth = float(cfg.get("authority_bonus_weight", 0.22))
    w_rec = float(cfg.get("recency_bonus_weight", 0.10))

    max_rrf = max(h.rrf_score for h in hits) or 1.0
    for hit in hits:
        rrf_norm = hit.rrf_score / max_rrf
        auth = float(auth_map.get(hit.chunk.source, hit.chunk.authority_level))
        rec = compute_recency_factor(hit.chunk.publish_date, hit.chunk.source, half_life_map, today=today)
        hit.authority_bonus = auth * w_auth
        hit.recency_bonus = rec * w_rec
        hit.final_score = rrf_norm * w_rrf + hit.authority_bonus + hit.recency_bonus

    return sorted(hits, key=lambda h: h.final_score, reverse=True)


def apply_cliff_cutoff(
    hits: list[RetrievalHit],
    *,
    top_k: int = 10,
    cliff_ratio: float = 0.42,
    min_keep: int = 1,
    per_url_cap: int | None = None,
) -> list[RetrievalHit]:
    """断崖截断与同 URL 多样性折叠：丢弃尾部噪声并避免单一长文档霸榜。"""
    if not hits:
        return []
    ordered = sorted(hits, key=lambda h: h.final_score, reverse=True)
    top_score = ordered[0].final_score
    cutoff = top_score * cliff_ratio
    url_counts: dict[str, int] = {}
    kept: list[RetrievalHit] = []
    for i, h in enumerate(ordered):
        if i >= min_keep and h.final_score < cutoff:
            continue
        if per_url_cap is not None and per_url_cap > 0:
            ukey = normalize_url(h.chunk.url) if h.chunk.url else h.chunk.doc_id
            if url_counts.get(ukey, 0) >= per_url_cap:
                continue
            url_counts[ukey] = url_counts.get(ukey, 0) + 1
        kept.append(h)
        if len(kept) >= top_k:
            break
    return kept


class HybridRetriever:
    """Qdrant 稠密向量 + BM25 稀疏检索 + RRF + 权威度/时间衰减 + 降序 Rerank + 断崖截断。"""

    def __init__(
        self,
        embedding: EmbeddingPort,
        vector_store: VectorStorePort,
        lexical_index: LexicalIndexPort,
        reranker: RerankerPort,
        cfg: dict[str, Any],
    ) -> None:
        self.embedding = embedding
        self.vector_store = vector_store
        self.lexical_index = lexical_index
        self.reranker = reranker
        self.cfg = cfg

    def retrieve(
        self,
        query: str,
        *,
        sources: list[str] | None = None,
        audience: str | None = None,
        publish_year: str | None = None,
        mode: str = "full",
        top_k: int | None = None,
    ) -> tuple[list[RetrievalHit], dict[str, object]]:
        """支持按 mode 做消融实验：vec_only | hybrid_rrf | authority_decay | full。"""
        dense_k = int(self.cfg.get("dense_top_k", 24))
        bm25_k = int(self.cfg.get("bm25_top_k", 24))
        rrf_k = int(self.cfg.get("rrf_k", 60))
        final_k = top_k or int(self.cfg.get("final_top_k", 10))
        cliff_ratio = float(self.cfg.get("cliff_ratio", 0.42))
        per_url_cap = int(self.cfg.get("max_chunks_per_url", 2))

        errors: list[str] = []
        dense_res: list[tuple[DocumentChunk, float]] = []
        bm25_res: list[tuple[DocumentChunk, float]] = []

        try:
            qvec = self.embedding.embed_query(query)
            dense_res = self.vector_store.search(
                qvec,
                top_k=dense_k,
                exclude_deprecated=True,
                sources=sources,
                audience=audience,
                publish_year=publish_year,
            )
        except Exception as exc:
            errors.append(f"dense_error:{exc}")

        if mode != "vec_only":
            try:
                bm25_res = self.lexical_index.search(
                    query,
                    top_k=bm25_k,
                    exclude_deprecated=True,
                    sources=sources,
                    audience=audience,
                    publish_year=publish_year,
                )
            except Exception as exc:
                errors.append(f"bm25_error:{exc}")

        if mode == "vec_only":
            hits = [
                RetrievalHit(chunk=c, dense_score=s, final_score=s)
                for c, s in sorted(dense_res, key=lambda x: x[1], reverse=True)
            ][:final_k]
        elif mode == "hybrid_rrf":
            hits = reciprocal_rank_fusion(dense_res, bm25_res, rrf_k=rrf_k)
            max_rrf = max((h.rrf_score for h in hits), default=1.0) or 1.0
            for h in hits:
                h.final_score = h.rrf_score / max_rrf
            hits = hits[:final_k]
        elif mode == "authority_decay":
            hits = reciprocal_rank_fusion(dense_res, bm25_res, rrf_k=rrf_k)
            hits = apply_authority_and_recency(hits, self.cfg)[:final_k]
        else:
            hits = reciprocal_rank_fusion(dense_res, bm25_res, rrf_k=rrf_k)
            hits = apply_authority_and_recency(hits, self.cfg)
            reranked = self.reranker.rerank(query, hits[: max(final_k * 3, 24)], top_n=max(final_k * 2, 16))
            # 融合最终得分，保证权威度与时效在精排后仍生效
            for h in reranked:
                h.final_score = 0.62 * h.rerank_score + 0.38 * h.final_score
            hits = apply_cliff_cutoff(reranked, top_k=final_k, cliff_ratio=cliff_ratio, per_url_cap=per_url_cap)

        meta: dict[str, object] = {
            "mode": mode,
            "dense_count": len(dense_res),
            "bm25_count": len(bm25_res),
            "returned": len(hits),
            "top_score": round(hits[0].final_score, 4) if hits else 0.0,
            "errors": errors,
        }
        return hits, meta


def hits_to_citations(hits: list[RetrievalHit]) -> list[Citation]:
    return [
        Citation(
            id=idx,
            doc_id=h.chunk.doc_id,
            title=h.chunk.title,
            section_path=h.chunk.section_path,
            url=h.chunk.url,
            source=h.chunk.source,
            publish_date=h.chunk.publish_date,
            authority_level=h.chunk.authority_level,
            score=round(h.final_score, 4),
            snippet=h.chunk.content_md[:180].replace("\n", " "),
        )
        for idx, h in enumerate(hits, start=1)
    ]
