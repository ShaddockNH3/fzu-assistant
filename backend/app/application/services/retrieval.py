from __future__ import annotations

import math
import re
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


def _is_affiliated_college(chunk: DocumentChunk, keywords: list[str]) -> bool:
    hay = f"{chunk.title} {chunk.url} {chunk.department or ''} {chunk.section_path}".lower()
    return any(k.lower() in hay for k in keywords if k)


def apply_authority_and_recency(
    hits: list[RetrievalHit],
    cfg: dict[str, Any],
    *,
    today: date | None = None,
    prefer_years: list[str] | None = None,
    prefer_recent: bool = False,
    query: str = "",
) -> list[RetrievalHit]:
    if not hits:
        return []
    auth_map: dict[str, float] = cfg.get("authority_weights", {})
    half_life_map: dict[str, int] = cfg.get("half_life_days", {})
    recent_sources = set(cfg.get("recent_sources", ["fzu_notify"]))
    w_rrf = float(cfg.get("rrf_weight", 0.68))
    w_auth = float(cfg.get("authority_bonus_weight", 0.22))
    w_rec = float(cfg.get("recency_bonus_weight", 0.10))
    prefer_year_bonus = float(cfg.get("prefer_year_bonus", 0.14))
    recent_boost_bonus = float(cfg.get("recent_boost_bonus", 0.12))
    affiliated_kws = list(cfg.get("affiliated_college_keywords", ["至诚学院", "fdzcxy.edu.cn"]))
    affiliated_penalty = float(cfg.get("affiliated_college_penalty", 0.45))
    query_mentions_affiliated = any(k.lower().replace("学院", "") in query.lower() for k in affiliated_kws if k)
    year_set = {str(y) for y in (prefer_years or []) if y}

    max_rrf = max(h.rrf_score for h in hits) or 1.0
    for hit in hits:
        rrf_norm = hit.rrf_score / max_rrf
        auth = float(auth_map.get(hit.chunk.source, hit.chunk.authority_level))
        rec = compute_recency_factor(hit.chunk.publish_date, hit.chunk.source, half_life_map, today=today)
        year_bonus = 0.0
        pub_year = hit.chunk.publish_date[:4] if (hit.chunk.publish_date and len(hit.chunk.publish_date) >= 4) else None
        if year_set and pub_year in year_set:
            year_bonus += prefer_year_bonus
        if prefer_recent and hit.chunk.source in recent_sources:
            year_bonus += recent_boost_bonus * rec
        hit.authority_bonus = auth * w_auth
        hit.recency_bonus = rec * w_rec + year_bonus
        score = rrf_norm * w_rrf + hit.authority_bonus + hit.recency_bonus
        # 用户未问至诚学院等独立学院时，对独立学院来源显式降权，防止校本部答案被污染
        if query and not query_mentions_affiliated and _is_affiliated_college(hit.chunk, affiliated_kws):
            score *= affiliated_penalty
        hit.final_score = score

    return sorted(hits, key=lambda h: h.final_score, reverse=True)


_TEMPLATE_YEAR_RE = re.compile(r"20\d{2}(?:\s*[-–~～至]\s*20\d{2})?\s*(?:学年|年度|级|届|年|春|秋)?")
_TEMPLATE_TERM_RE = re.compile(r"第[一二]学期")
_TEMPLATE_PUNCT_RE = re.compile(r"[\s《》【】（）()、，。：:;；“”\"'·—\-]+")


def normalize_notice_template(title: str) -> str:
    """剥离年度、届次与学期词，归并“同名不同年份”的年度通知模板。"""
    t = _TEMPLATE_YEAR_RE.sub("", title)
    t = _TEMPLATE_TERM_RE.sub("", t)
    t = _TEMPLATE_PUNCT_RE.sub("", t).lower()
    return t


def collapse_yearly_duplicates(
    hits: list[RetrievalHit],
    *,
    keep_per_template: int = 2,
    collapsible_sources: tuple[str, ...] = ("fzu_notify", "legacy_archive"),
) -> list[RetrievalHit]:
    """非跨年对比场景下，对同一标题模板的历年通知仅保留发布日期最新的 keep_per_template 份。"""
    if not hits or keep_per_template <= 0:
        return hits
    groups: dict[str, list[RetrievalHit]] = {}
    passthrough: list[RetrievalHit] = []
    for h in hits:
        if h.chunk.source not in collapsible_sources or not h.chunk.publish_date:
            passthrough.append(h)
            continue
        tpl = normalize_notice_template(h.chunk.title)
        if len(tpl) < 6:
            passthrough.append(h)
            continue
        groups.setdefault(tpl, []).append(h)

    kept_ids: set[str] = {h.chunk.doc_id for h in passthrough}
    for items in groups.values():
        if len(items) <= keep_per_template:
            kept_ids.update(x.chunk.doc_id for x in items)
            continue
        # 按发布日期降序保留最新，同日按得分降序
        newest = sorted(items, key=lambda x: (x.chunk.publish_date or "", x.final_score), reverse=True)
        kept_ids.update(x.chunk.doc_id for x in newest[:keep_per_template])

    return [h for h in hits if h.chunk.doc_id in kept_ids]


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
        prefer_years: list[str] | None = None,
        prefer_recent: bool = False,
        is_comparative: bool = False,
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
        extra_k = int(self.cfg.get("prefer_year_extra_k", max(final_k, 18)))
        rerank_blend = float(self.cfg.get("rerank_blend_weight", 0.52))
        collapse_keep = int(self.cfg.get("yearly_collapse_keep", 2))
        recent_sources = list(self.cfg.get("recent_sources", ["fzu_notify"]))
        eff_prefer_years = list(dict.fromkeys(str(y) for y in (prefer_years or []) if y))[:2]

        def _merge_scored(
            base: list[tuple[DocumentChunk, float]],
            extra: list[tuple[DocumentChunk, float]],
        ) -> list[tuple[DocumentChunk, float]]:
            if not extra:
                return base
            best: dict[str, tuple[DocumentChunk, float]] = {}
            for chunk, score in base + extra:
                key = chunk.doc_id or f"{normalize_url(chunk.url)}|{chunk.content_md[:80]}"
                prev = best.get(key)
                if prev is None or float(score) > prev[1]:
                    best[key] = (chunk, float(score))
            return sorted(best.values(), key=lambda x: x[1], reverse=True)

        errors: list[str] = []
        dense_res: list[tuple[DocumentChunk, float]] = []
        bm25_res: list[tuple[DocumentChunk, float]] = []
        qvec: list[float] | None = None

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

        # 软年份补召回：在保留全库/常青源的基础上，额外拉取指定年份或当年最新通知，避免被海量旧通知淹没
        boosted_extra_count = 0
        if not publish_year and eff_prefer_years:
            cur_year = str(date.today().year)
            for yr in eff_prefer_years:
                target_sources = sources if sources else (recent_sources if (prefer_recent and yr == cur_year) else None)
                if qvec is not None:
                    try:
                        extra_dense = self.vector_store.search(
                            qvec,
                            top_k=extra_k,
                            exclude_deprecated=True,
                            sources=target_sources,
                            audience=audience,
                            publish_year=yr,
                        )
                        boosted_extra_count += len(extra_dense)
                        dense_res = _merge_scored(dense_res, extra_dense)
                    except Exception as exc:
                        errors.append(f"dense_year_error:{exc}")
                if mode != "vec_only":
                    try:
                        extra_bm25 = self.lexical_index.search(
                            query,
                            top_k=extra_k,
                            exclude_deprecated=True,
                            sources=target_sources,
                            audience=audience,
                            publish_year=yr,
                        )
                        boosted_extra_count += len(extra_bm25)
                        bm25_res = _merge_scored(bm25_res, extra_bm25)
                    except Exception as exc:
                        errors.append(f"bm25_year_error:{exc}")

        collapsed_removed = 0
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
            hits = apply_authority_and_recency(
                hits,
                self.cfg,
                prefer_years=eff_prefer_years,
                prefer_recent=prefer_recent,
                query=query,
            )[:final_k]
        else:
            hits = reciprocal_rank_fusion(dense_res, bm25_res, rrf_k=rrf_k)
            hits = apply_authority_and_recency(
                hits,
                self.cfg,
                prefer_years=eff_prefer_years,
                prefer_recent=prefer_recent,
                query=query,
            )
            reranked = self.reranker.rerank(query, hits[: max(final_k * 4, 32)], top_n=max(final_k * 3, 24))
            affiliated_kws = list(self.cfg.get("affiliated_college_keywords", ["至诚学院", "fdzcxy.edu.cn"]))
            affiliated_penalty = float(self.cfg.get("affiliated_college_penalty", 0.45))
            query_mentions_affiliated = any(k.lower().replace("学院", "") in query.lower() for k in affiliated_kws if k)
            # 融合最终得分，保证权威度、时效、软年份偏好与独立学院降权在精排后仍生效
            for h in reranked:
                score = rerank_blend * h.rerank_score + (1.0 - rerank_blend) * h.final_score
                if not query_mentions_affiliated and _is_affiliated_college(h.chunk, affiliated_kws):
                    score *= affiliated_penalty
                h.final_score = score
            reranked = sorted(reranked, key=lambda h: h.final_score, reverse=True)
            collapsed_before = len(reranked)
            # 非跨年对比场景下折叠同名不同年份的重复通知，避免旧通知挤满上下文干扰生成
            if not is_comparative and collapse_keep > 0:
                reranked = collapse_yearly_duplicates(reranked, keep_per_template=collapse_keep)
            collapsed_removed = collapsed_before - len(reranked)
            hits = apply_cliff_cutoff(reranked, top_k=final_k, cliff_ratio=cliff_ratio, per_url_cap=per_url_cap)

            # 当年最新通知保底置换：避免时效查询中当年新通知在召回池里却被旧通知挤出 Top-K
            cur_year = str(date.today().year)
            if prefer_recent and cur_year in eff_prefer_years and hits:
                top_cutoff = hits[0].final_score * cliff_ratio
                kept_ids = {h.chunk.doc_id for h in hits}
                cur_in_hits = sum(
                    1
                    for h in hits
                    if (h.chunk.publish_date or "").startswith(cur_year) and h.chunk.source in recent_sources
                )
                if cur_in_hits == 0:
                    cur_candidates = [
                        h
                        for h in reranked
                        if h.chunk.doc_id not in kept_ids
                        and (h.chunk.publish_date or "").startswith(cur_year)
                        and h.chunk.source in recent_sources
                        and h.final_score >= top_cutoff
                    ]
                    cur_candidates.sort(key=lambda h: (h.final_score, h.chunk.publish_date or ""), reverse=True)
                    inject = cur_candidates[: min(2, max(1, final_k // 3))]
                    if inject:
                        replace_from = max(0, len(hits) - len(inject))
                        hits = hits[:replace_from] + inject
                        hits.sort(key=lambda h: h.final_score, reverse=True)

        meta: dict[str, object] = {
            "mode": mode,
            "dense_count": len(dense_res),
            "bm25_count": len(bm25_res),
            "prefer_years": eff_prefer_years,
            "prefer_recent": prefer_recent,
            "is_comparative": is_comparative,
            "boosted_extra_count": boosted_extra_count,
            "collapsed_removed": collapsed_removed,
            "returned": len(hits),
            "top_score": round(hits[0].final_score, 4) if hits else 0.0,
            "errors": errors,
        }
        return hits, meta


def _extract_citation_attachments(chunk: DocumentChunk) -> list[dict[str, str]]:
    raw = chunk.extra.get("attachments") if isinstance(chunk.extra, dict) else None
    items: list[dict[str, str]] = []
    if isinstance(raw, list):
        for a in raw[:8]:
            if isinstance(a, dict) and a.get("url"):
                entry = {"name": str(a.get("name", "") or "附件"), "url": str(a["url"])}
                if a.get("ext"):
                    entry["ext"] = str(a["ext"])
                items.append(entry)
    elif isinstance(chunk.extra, dict) and chunk.extra.get("attachment_url"):
        entry = {
            "name": str(chunk.extra.get("attachment_name", "") or "附件"),
            "url": str(chunk.extra["attachment_url"]),
        }
        if chunk.extra.get("ext"):
            entry["ext"] = str(chunk.extra["ext"])
        items.append(entry)
    return items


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
            attachments=_extract_citation_attachments(h.chunk),
        )
        for idx, h in enumerate(hits, start=1)
    ]
