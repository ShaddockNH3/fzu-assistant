from __future__ import annotations

import re

import jieba

from app.domain.entities import RetrievalHit

_STOP_TOKENS = {
    "的", "了", "吗", "呢", "是", "在", "和", "与", "我", "你", "他", "她",
    "这", "那", "什么", "怎么", "如何", "请问", "可以", "能", "有", "连",
    "一下", "福州", "大学", "福大", "福州大学", "学生", "同学",
}


def _tokens(text: str) -> set[str]:
    raw = re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+", text.lower())
    out: set[str] = set()
    for seg in raw:
        if re.match(r"^[a-z0-9]+$", seg):
            out.add(seg)
        else:
            for tok in jieba.lcut(seg):
                tok = tok.strip()
                if len(tok) >= 1 and tok not in _STOP_TOKENS:
                    out.add(tok)
    return out


class HybridLexicalReranker:
    """轻量本地重排器：结合关键词覆盖率、标题/正文精确命中与语义向量分数，严格按降序输出。"""

    def rerank(
        self,
        query: str,
        hits: list[RetrievalHit],
        *,
        top_n: int,
    ) -> list[RetrievalHit]:
        if not hits:
            return []
        q_toks = _tokens(query)
        q_ascii = {t for t in q_toks if re.match(r"^[a-z0-9]{2,}$", t)}
        q_lower = query.lower().strip()

        max_dense = max((h.dense_score for h in hits), default=0.0) or 1.0
        max_bm25 = max((h.bm25_score for h in hits), default=0.0) or 1.0

        for h in hits:
            title_toks = _tokens(f"{h.chunk.title} {' '.join(h.chunk.aliases)}")
            body_toks = _tokens(h.chunk.content_md)
            all_text = f"{h.chunk.title} {' '.join(h.chunk.aliases)} {h.chunk.content_md}".lower()
            if q_toks:
                title_cov = len(q_toks & title_toks) / len(q_toks)
                body_cov = len(q_toks & body_toks) / len(q_toks)
            else:
                title_cov = 0.0
                body_cov = 0.0

            # 对精确缩写/代码词（如 webvpn/gpa/pta/500/999）命中正文给予额外加权
            ascii_bonus = 0.16 * (sum(1 for t in q_ascii if t in all_text) / len(q_ascii)) if q_ascii else 0.0
            phrase_bonus = 0.12 if (len(q_lower) >= 3 and q_lower in all_text) else 0.0
            dense_norm = max(0.0, h.dense_score / max_dense)
            bm25_norm = max(0.0, h.bm25_score / max_bm25)

            score = 0.34 * dense_norm + 0.16 * bm25_norm + 0.22 * title_cov + 0.28 * body_cov + ascii_bonus + phrase_bonus
            h.rerank_score = min(1.0, round(score, 6))

        # 严格降序排序（修复旧版 rerank_model.py 漏掉 reverse=True 的历史 Bug）
        ordered = sorted(hits, key=lambda x: x.rerank_score, reverse=True)
        return ordered[:top_n]
